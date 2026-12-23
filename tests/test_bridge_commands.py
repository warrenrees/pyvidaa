"""Bridge commands, reconnecting and power state."""

import threading
from unittest.mock import MagicMock

import pytest

from hisense2mqtt import bridge as bridge_module
from hisense2mqtt.bridge import VidaaMQTTBridge


@pytest.fixture
def bridge(monkeypatch):
    bridge = VidaaMQTTBridge({
        "mqtt": {"host": "broker.invalid"},
        "options": {"poll_interval": 1},
        "tv": {"host": "10.0.0.50", "uuid": "AA:BB:CC:DD:EE:01"},
    })
    bridge._tv = _tv()
    bridge._broker_client = MagicMock()
    bridge._broker_client.publish.side_effect = lambda topic, value, **kw: (
        bridge.published.append((topic.rsplit("/", 1)[1], value)))
    bridge.published = []
    monkeypatch.setattr(bridge, "_publish_discovery", MagicMock())
    monkeypatch.setattr(bridge_module.time, "sleep", lambda seconds: None)
    return bridge


def _tv(**attrs):
    defaults = dict(is_connected=True, login_rejected=False, cached_muted=None, state={})
    tv = MagicMock(**{**defaults, **attrs})
    tv.get_device_info.return_value = None
    tv.get_apps.return_value = None
    tv.get_volume.return_value = None
    tv.get_power.return_value = None
    return tv


def _poll_once(bridge):
    def stop(seconds):
        bridge.running = False
    bridge.running = True
    bridge_module.time.sleep = stop  # restored by the fixture's monkeypatch
    bridge._poll_state()


@pytest.mark.parametrize("payload, method", [("ON", "power_on"), ("off", "power_off")])
def test_power_never_sends_a_blind_toggle(bridge, payload, method):
    getattr(bridge._tv, method).return_value = True
    bridge._handle_command("power", payload)
    bridge._handle_command("power", payload)

    bridge._tv.power.assert_not_called()
    assert getattr(bridge._tv, method).call_count == 2
    assert bridge.published == [("power", payload.upper())]


def test_unsent_power_is_not_reported_as_done(bridge):
    bridge._tv.power_on.return_value = bridge._tv.power_off.return_value = False
    bridge._handle_command("power", "ON")
    bridge._handle_command("power", "OFF")
    assert bridge.published == []


def test_power_on_wakes_every_known_interface(bridge, monkeypatch):
    wake = MagicMock()
    monkeypatch.setattr(bridge_module, "wake_tv", wake)
    bridge.config["tv"].update(mac="m1", mac_wifi="m1", mac_ethernet="m2")
    bridge._handle_command("power", "ON")
    wake.assert_called_once_with(["m1", "m2"], "10.0.0")


@pytest.mark.parametrize("reported, before, payload, presses, after", [
    (None, False, "ON", 1, "ON"),
    (None, False, "OFF", 0, "OFF"),
    (None, True, "ON", 0, "ON"),
    (None, True, "OFF", 1, "OFF"),
    # What the TV reports wins, for example after its own remote was used.
    (True, False, "ON", 0, "ON"),
    (True, False, "OFF", 1, "OFF"),
    (False, True, "ON", 1, "ON"),
    (True, False, "toggle", 1, "OFF"),
])
def test_mute(bridge, reported, before, payload, presses, after):
    bridge._tv.cached_muted = reported
    bridge._mute = before
    bridge._handle_command("mute", payload)
    assert bridge._tv.mute.call_count == presses
    assert bridge.published == [("mute", after)]


def test_back_key(bridge):
    bridge._handle_command("key", "back")
    bridge._handle_command("key", "volume_up")
    assert [c.args[0] for c in bridge._tv.send_key.call_args_list] == ["KEY_RETURNS", "KEY_VOLUMEUP"]


@pytest.mark.parametrize("statetype, power", [
    ("remote_setting", "ON"), ("app", "ON"), ("fake_sleep_1", "ON"), ("fake_sleep_0", "OFF"),
])
def test_only_standby_counts_as_off(bridge, statetype, power):
    bridge._process_state({"statetype": statetype})
    assert ("power", power) in bridge.published


def _replace_client(bridge, monkeypatch, **attrs):
    connects = attrs.pop("connects", True)
    clients = []

    def setup():
        tv = _tv(**{"is_connected": connects, **attrs})
        tv.connect.return_value = connects
        clients.append(tv)
        bridge._tv = tv

    monkeypatch.setattr(bridge, "_setup_tv_client", setup)
    return clients


def test_polling_reconnects_after_the_session_drops(bridge, monkeypatch):
    bridge._power_state = "ON"
    bridge._tv.is_connected = False
    clients = _replace_client(bridge, monkeypatch)
    _poll_once(bridge)
    assert len(clients) == 1
    assert bridge.published == []  # the TV never went off


def test_a_tv_that_is_off_stays_available(bridge, monkeypatch):
    """Otherwise Home Assistant disables the switch that would turn it on."""
    bridge._power_state = "ON"
    bridge._tv.is_connected = False
    clients = _replace_client(bridge, monkeypatch, connects=False)
    _poll_once(bridge)
    _poll_once(bridge)
    assert len(clients) == 2
    assert bridge.published == [("power", "OFF"), ("app", "Off")]


def test_a_refused_login_is_unavailable_until_it_works(bridge, monkeypatch):
    bridge._tv.is_connected = False
    _replace_client(bridge, monkeypatch, connects=False, login_rejected=True)
    _poll_once(bridge)
    assert bridge.published == [("available", "offline")]

    _replace_client(bridge, monkeypatch)
    _poll_once(bridge)
    assert bridge.published[1:] == [("available", "online")]


def test_poll_and_command_do_not_both_reconnect(bridge, monkeypatch):
    clients = _replace_client(bridge, monkeypatch)
    replace = bridge._setup_tv_client
    bridge._tv.is_connected = False
    ready = threading.Barrier(2)
    pause = threading.Event()

    def slow_setup():
        pause.wait(0.1)
        replace()

    def ensure():
        ready.wait()
        bridge._ensure_tv_connected()

    monkeypatch.setattr(bridge, "_setup_tv_client", slow_setup)
    threads = [threading.Thread(target=ensure) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(clients) == 1


def test_poll_uses_power_and_mute_when_there_are_no_details(bridge):
    bridge._tv.get_power.return_value = True
    bridge._tv.cached_muted = True
    _poll_once(bridge)
    assert bridge.published == [("power", "ON"), ("mute", "ON")]


def test_changed_app_list_is_fetched_by_the_poll_thread(bridge):
    bridge._on_apps_change()
    bridge._tv.get_apps.assert_not_called()
    _poll_once(bridge)
    _poll_once(bridge)
    bridge._tv.get_apps.assert_called_once()


def test_broker_reconnect_republishes_what_is_known(bridge):
    bridge._on_broker_connect(MagicMock(), None, None, 0)
    assert bridge.published == [("available", "online")]
    bridge._power_state = "ON"
    bridge._on_broker_connect(MagicMock(), None, None, 0)
    assert bridge.published[1:] == [("available", "online"), ("power", "ON")]


def test_poll_does_not_undo_a_power_command(bridge):
    """The TV took over a second to report the change; its old state is stale."""
    bridge._tv.power_on.return_value = True
    bridge._tv.state = {"statetype": "fake_sleep_0"}
    bridge._handle_command("power", "ON")
    _poll_once(bridge)
    assert ("power", "OFF") not in bridge.published

    bridge._on_tv_state_change({"statetype": "fake_sleep_0"})  # reported just now
    assert bridge.published[-2:] == [("power", "OFF"), ("app", "Off")]


def test_poll_reports_the_state_again_once_settled(bridge, monkeypatch):
    bridge._tv.power_on.return_value = True
    bridge._tv.state = {"statetype": "fake_sleep_0"}
    bridge._handle_command("power", "ON")
    monkeypatch.setattr(bridge_module, "POWER_SETTLE_SECONDS", 0)
    _poll_once(bridge)
    assert ("power", "OFF") in bridge.published
