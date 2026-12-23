"""Commands run through main(), with a real config file and a fake TV."""

import sys
from unittest.mock import MagicMock

import pytest
import yaml

from pyvidaa import cli
from pyvidaa.config import TokenStorage, loader

LOUNGE, BEDROOM = "10.0.0.5", "10.0.0.6"


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "tvs": {
            LOUNGE: {"host": LOUNGE, "alias": "lounge", "name": "Big TV",
                     "mac": "AA:BB:CC:DD:EE:01", "mac_wifi": "AABBCCDDEE01",
                     "mac_ethernet": "AA:BB:CC:DD:EE:02"},
            BEDROOM: {"host": BEDROOM, "mac": "AA:BB:CC:DD:EE:06"},
        },
        "default_tv": "lounge",
    }))
    for name in loader.ENV_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(loader, "CONFIG_SEARCH_PATHS", [path])
    monkeypatch.setattr(loader, "_cached_config", None)
    monkeypatch.setattr(loader, "_cached_path", None)

    storage = TokenStorage(tmp_path / "tokens.json")
    for host in (LOUNGE, BEDROOM):
        storage.save_token(f"{host}:36669", host, access_token=host, refresh_token="r")
    monkeypatch.setattr(cli, "get_storage", lambda: storage)

    tv = MagicMock(login_rejected=False, host=LOUNGE)
    monkeypatch.setattr(cli, "create_tv_client", lambda *a, **k: tv)
    monkeypatch.setattr(cli, "wake_tv", MagicMock(return_value=True))
    monkeypatch.setattr(cli, "probe_ip", lambda *a, **k: None)
    monkeypatch.setattr(cli, "get_mac_from_ip", lambda ip: None)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["tv", *args])
        code = cli.main()
        captured = capsys.readouterr()
        return code or 0, captured.out, captured.err

    run.tv, run.path, run.storage = tv, path, storage
    return run


@pytest.mark.parametrize("action", ["list", "show"])
def test_config_list_and_show(run, action):
    code, out, _ = run("config", action)
    assert code == 0
    assert LOUNGE in out and BEDROOM in out and "lounge" in out
    if action == "show":
        assert out.count("(default)") == 1
        assert f"{LOUNGE} [lounge] (default) - Big TV" in out


def test_set_default(run):
    assert run("config", "set-default", BEDROOM)[0] == 0
    assert yaml.safe_load(run.path.read_text())["default_tv"] == BEDROOM
    code, out, err = run("config", "set-default", "kitchen")
    assert (code, out) == (1, "") and "not found" in err


def test_set_alias(run):
    assert run("--tv", "lounge", "config", "set-alias", "den")[0] == 0
    saved = yaml.safe_load(run.path.read_text())
    assert list(saved["tvs"]) == [LOUNGE, BEDROOM]
    assert (saved["tvs"][LOUNGE]["alias"], saved["default_tv"]) == ("den", "den")
    code, _, err = run("--tv", "kitchen", "config", "set-alias", "x")
    assert code == 1 and "'kitchen' not found" in err


def test_wake_uses_the_right_tv_and_all_its_addresses(run):
    assert run("wake")[0] == 0
    macs, subnet = cli.wake_tv.call_args.args
    assert {m.replace(":", "") for m in macs} == {"AABBCCDDEE01", "AABBCCDDEE02"}
    assert (len(macs), subnet) == (2, "10.0.0")

    for command in ("wake", "on"):
        assert run("--ip", BEDROOM, command)[0] == 0
        assert cli.wake_tv.call_args.args == (["AA:BB:CC:DD:EE:06"], "10.0.0")


def test_unknown_ip_does_not_wake_the_default_tv(run):
    code, _, err = run("--ip", "10.0.0.99", "wake")
    assert code == 1 and "No MAC address known" in err
    cli.wake_tv.assert_not_called()


def test_auth_uses_the_right_tv(run):
    assert "valid" in run("--ip", BEDROOM, "auth", "status")[1]
    assert "No stored" in run("--ip", "10.0.0.99", "auth", "status")[1]

    assert "cleared" in run("--ip", BEDROOM, "auth", "clear")[1]
    assert run.storage.get_token(host=BEDROOM) is None
    assert run.storage.get_token(host=LOUNGE) is not None

    assert "cleared" in run("auth", "clear")[1]
    assert run.storage.get_token(host=LOUNGE) is None


def test_volume(run):
    assert run("volume", "set")[0] == 1
    assert run("volume", "set", "150")[0] == 1
    run.tv.set_volume.assert_not_called()
    assert run("volume", "set", "20")[0] == 0
    run.tv.set_volume.assert_called_once_with(20)
    assert run("volume", "up")[0] == 0
    run.tv.volume_up.assert_called_once_with()


@pytest.mark.parametrize("sent, code", [(True, 0), (False, 1)])
def test_off(run, sent, code):
    run.tv.power_off.return_value = sent
    result, out, err = run("off")
    assert (result, bool(out), bool(err)) == (code, sent, not sent)


@pytest.mark.parametrize("rejected, message", [(True, "refused the login"), (False, "may be off")])
def test_failed_connection_is_explained(run, rejected, message):
    run.tv.connect.return_value = False
    run.tv.login_rejected = rejected
    code, _, err = run("off")
    assert code == 1 and message in err


def test_key_back(run):
    assert run("key", "back")[0] == 0
    run.tv.send_key.assert_called_once_with("KEY_RETURNS")
    assert run("key", "nonsense")[0] == 1


@pytest.mark.parametrize("grant, topics", [((0,), 1), ((0x80,), 20)])
def test_monitor(run, monkeypatch, grant, topics):
    """A TV that refuses the wildcard gets the known topics one by one."""
    client = run.tv._client

    def subscribe(topic):
        client.on_subscribe(client, None, 7, grant)
        return 0, 7

    def interrupt(seconds):
        raise KeyboardInterrupt

    client.subscribe.side_effect = subscribe
    run.tv.client_id = "me"
    monkeypatch.setattr(cli.time, "sleep", interrupt)

    assert run("monitor")[0] == 0
    assert client.subscribe.call_args_list[0].args == ("/remoteapp/#",)
    assert client.subscribe.call_count >= topics
    run.tv.disconnect.assert_called_once_with()
