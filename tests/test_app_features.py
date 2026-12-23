"""Messages taken from the Vidaa app: keyboard, list changes, icons, casting."""

import json
import ssl
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pyvidaa import topics
from pyvidaa.certs import bundled_ca_path, client_cert_name
from pyvidaa.client import VidaaTV


@pytest.fixture
def tv():
    tv = VidaaTV("tv.invalid", use_ssl=False, enable_persistence=False)
    tv._client = MagicMock()
    tv._on_connect(tv._client, None, None, 0)
    tv.on_state_change = MagicMock()
    return tv


def deliver(tv, topic, payload):
    subscribed = [call.args[0] for call in tv._client.subscribe.call_args_list]
    topic = topics.get_topic(topic, tv.client_id)
    assert topic in subscribed
    tv._on_message(None, None, SimpleNamespace(topic=topic, payload=payload))


def test_keyboard_state_and_text(tv):
    tv.on_keyboard_change = MagicMock()
    assert (tv.keyboard_open, tv.keyboard_text) == (None, "")

    deliver(tv, topics.TOPIC_KEYBOARD, b"1")
    deliver(tv, topics.TOPIC_KEYBOARD_TEXT, b'{"vkbstatus": 1, "inputdata": "he"}')
    deliver(tv, topics.TOPIC_KEYBOARD_TEXT_UI, b'{"vkb_status": 1, "input_data": "hey"}')
    deliver(tv, topics.TOPIC_KEYBOARD_TEXT_UI, b'{"vkb_status": 1, "input_data": "hey"}')
    assert (tv.keyboard_open, tv.keyboard_text) == (True, "hey")
    deliver(tv, topics.TOPIC_KEYBOARD, b"0")

    changes = [call.args for call in tv.on_keyboard_change.call_args_list]
    assert changes == [(True, ""), (True, "he"), (True, "hey"), (False, "")]
    # These are broadcasts, but say nothing about power.
    assert tv.state == {}
    tv.on_state_change.assert_not_called()


@pytest.mark.parametrize("payload", [b"", b"\xff", b"[]", b"3", b'{"vkbstatus": null}'])
def test_odd_keyboard_messages(tv, payload):
    for topic in tv._KEYBOARD_TOPICS:
        deliver(tv, topic, payload)
    assert not tv.keyboard_open


@pytest.mark.parametrize("topic", [topics.TOPIC_SOURCE_INSERT, topics.TOPIC_SOURCE_CHANGE])
def test_changed_inputs_are_asked_for_again(tv, topic):
    tv.on_sources_change = MagicMock()
    tv._source_ids = {"hdmi1": "3"}
    tv._source_ids_last_requested_at = 1.0

    deliver(tv, topic, b"")

    assert (tv._source_ids, tv._source_ids_last_requested_at) == ({}, None)
    tv.on_sources_change.assert_called_once_with()


def test_changed_apps(tv):
    tv.on_apps_change = MagicMock()
    deliver(tv, topics.TOPIC_APPS_CHANGE, b"12")
    tv.on_apps_change.assert_called_once_with()


@pytest.mark.parametrize("answered, expected", [
    ({"netflix", "youtube"}, ["netflix", "youtube"]),
    ({"netflix"}, ["netflix"]),
    (set(), None),
])
def test_app_icons(tv, answered, expected):
    """The TV sends a separate message for each app, seen on a 32A35HUV."""
    def publish(topic, payload=""):
        assert topic == topics.get_topic(topics.TOPIC_GET_APP_ICONS, tv.client_id)
        for app in payload:
            if app["url"] in answered:
                deliver(tv, topics.TOPIC_APP_ICONS_RESPONSE,
                        json.dumps([{"url": app["url"], "icon": "aWNvbg=="}]).encode())
        return True

    tv._publish = publish
    icons = tv.get_app_icons([{"url": "netflix"}, {"url": "youtube"}], timeout=0.1)
    assert (icons and [icon["url"] for icon in icons]) == expected


def test_stop_casting(tv):
    tv._publish = MagicMock(return_value=True)
    assert tv.stop_casting() is True
    tv._publish.assert_called_once_with(
        topics.get_topic(topics.TOPIC_STOP_CASTING, tv.client_id), "")


def test_client_cert_name(tmp_path):
    if hasattr(ssl._ssl, "_test_decode_cert"):
        assert client_cert_name(bundled_ca_path()) == "RemoteCA"
    assert client_cert_name(str(tmp_path / "missing.pem")) is None


@pytest.mark.parametrize("name, warned", [
    ("remoteclientmobile", True), ("VidaaAppAndroidV01", False), (None, False)])
def test_refused_login_names_an_outdated_certificate(tv, monkeypatch, caplog, name, warned):
    """The TV accepts the TLS connection, then refuses the login (#7)."""
    monkeypatch.setattr("pyvidaa.certs.client_cert_name", lambda certfile: name)
    tv._certs = ("vidaa_client.pem", "vidaa_client.key")
    tv._login_rejected = False

    for _ in range(3):  # one per login method tried
        tv._on_connect(tv._client, None, None, 5)

    assert caplog.text.count("remoteclientmobile") == int(warned)


def test_no_certificate_warning_for_other_failures(tv, monkeypatch, caplog):
    monkeypatch.setattr("pyvidaa.certs.client_cert_name", lambda certfile: "remoteclientmobile")
    tv._certs = ("vidaa_client.pem", "vidaa_client.key")
    tv._on_connect(tv._client, None, None, 3)
    tv._certs = None
    tv._on_connect(tv._client, None, None, 5)
    assert "remoteclientmobile" not in caplog.text


def test_a_list_is_sent_as_json(tv):
    """paho refuses a list: "payload must be a string, bytearray, int, float or None"."""
    tv._connected = True
    tv._client = MagicMock()
    tv._client.publish.return_value.rc = 0
    apps = [{"name": "Netflix", "url": "netflix"}]

    assert tv._publish("topic", apps) is True
    assert json.loads(tv._client.publish.call_args.args[1]) == apps


def test_stored_keyboard_messages_are_ignored(tv):
    """The TV's broker replays the last one, however old, to each new connection."""
    tv.on_keyboard_change = MagicMock()
    for topic, payload in ((topics.TOPIC_KEYBOARD, b"1"),
                           (topics.TOPIC_KEYBOARD_TEXT_UI, b'{"vkb_status": 1, "input_data": "old"}')):
        tv._on_message(None, None, SimpleNamespace(topic=topic, payload=payload, retain=True))

    assert (tv.keyboard_open, tv.keyboard_text) == (None, "")
    tv.on_keyboard_change.assert_not_called()
