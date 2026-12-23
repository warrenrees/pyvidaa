"""Tests for the hisense2mqtt bridge config expansion (multi-TV support)."""

from __future__ import annotations

from hisense2mqtt.config import DEFAULT_CONFIG, expand_tv_configs, load_config, needs_uuid
from hisense2mqtt.discovery import (
    generate_all_discoveries,
    remove_all_discoveries,
    retired_discovery_topics,
)
from pyvidaa.config import TokenStorage


def _base():
    return {
        "mqtt": {"host": "broker.local", "port": 1883},
        "options": {"poll_interval": 30},
        "_config_path": "config.yaml",
    }


def test_expands_multiple_tvs():
    config = {
        **_base(),
        "tvs": {
            "10.0.0.10": {
                "host": "10.0.0.10",
                "mac": "AA:BB:CC:DD:EE:01",
                "name": "Living Room",
            },
            "10.0.0.11": {
                "host": "10.0.0.11",
                "uuid": "11:22:33:44:55:66",
                "alias": "bedroom",
            },
        },
        "default_tv": "10.0.0.10",
    }
    scoped = expand_tv_configs(config)
    assert len(scoped) == 2

    by_host = {s["tv"]["host"]: s["tv"] for s in scoped}
    # uuid falls back to mac when not given explicitly
    assert by_host["10.0.0.10"]["uuid"] == "AA:BB:CC:DD:EE:01"
    assert by_host["10.0.0.10"]["name"] == "Living Room"
    # explicit uuid is preferred; alias becomes the name fallback
    assert by_host["10.0.0.11"]["uuid"] == "11:22:33:44:55:66"
    assert by_host["10.0.0.11"]["name"] == "bedroom"

    # Shared sections are carried into each scoped config
    for s in scoped:
        assert s["mqtt"]["host"] == "broker.local"
        assert s["options"]["poll_interval"] == 30


def test_host_falls_back_to_tvs_key():
    config = {**_base(), "tvs": {"10.0.0.20": {"mac": "AA:BB:CC:DD:EE:02"}}}
    scoped = expand_tv_configs(config)
    assert len(scoped) == 1
    assert scoped[0]["tv"]["host"] == "10.0.0.20"


def test_legacy_singular_tv_still_works():
    config = {
        **_base(),
        "tv": {"host": "10.0.0.30", "uuid": "DE:AD:BE:EF:00:01", "name": "Old"},
    }
    scoped = expand_tv_configs(config)
    assert len(scoped) == 1
    assert scoped[0]["tv"]["host"] == "10.0.0.30"
    assert scoped[0]["tv"]["uuid"] == "DE:AD:BE:EF:00:01"


def test_no_tvs_returns_empty():
    assert expand_tv_configs(_base()) == []


def test_every_tv_setting_reaches_the_bridge():
    entry = {"uuid": "u", "auth_mode": "static", "mac_wifi": "w", "mac_ethernet": "e"}
    tv = expand_tv_configs({**_base(), "tvs": {"10.0.0.10": entry}})[0]["tv"]
    assert {key: tv[key] for key in entry} == entry


def _load(monkeypatch, tmp_path, text, **env):
    for name in ("TV_HOST", "TV_PORT", "TV_MAC", "TV_UUID", "TV_NAME", "MQTT_HOST"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return load_config(str(path))


def test_tv_environment_variables_apply_to_a_single_tv(monkeypatch, tmp_path):
    one = "tvs: {tv1: {host: 10.0.0.1, uuid: u}}"
    scoped = expand_tv_configs(_load(monkeypatch, tmp_path, one, TV_HOST="10.0.0.9"))
    assert [(s["tv"]["host"], s["tv"]["uuid"]) for s in scoped] == [("10.0.0.9", "u")]

    two = "tvs: {tv1: {host: 10.0.0.1}, tv2: {host: 10.0.0.2}}"
    scoped = expand_tv_configs(_load(monkeypatch, tmp_path, two, TV_HOST="10.0.0.9"))
    assert [s["tv"]["host"] for s in scoped] == ["10.0.0.1", "10.0.0.2"]


def test_loading_does_not_change_the_defaults(monkeypatch, tmp_path):
    _load(monkeypatch, tmp_path, "{}", TV_HOST="10.0.0.9", MQTT_HOST="elsewhere")
    assert DEFAULT_CONFIG["tv"]["host"] is None
    assert DEFAULT_CONFIG["mqtt"]["host"] == "localhost"


def test_only_static_logins_work_without_a_uuid(monkeypatch, tmp_path):
    storage = TokenStorage(tmp_path / "tokens.json")
    monkeypatch.setattr("pyvidaa.config.get_storage", lambda: storage)
    assert needs_uuid({"host": "tv"}) is True
    assert needs_uuid({"host": "tv", "uuid": "u"}) is False
    assert needs_uuid({"host": "tv", "auth_mode": "static"}) is False
    storage.save_token("tv:36669", "tv", auth_method="static")
    assert needs_uuid({"host": "tv"}) is False


def test_discovery_uses_only_supported_components():
    config = expand_tv_configs({**_base(), "tvs": {"10.0.0.10": {"uuid": "u"}}})[0]
    components = {topic.split("/")[1] for topic, _ in generate_all_discoveries(config, "x")}
    assert components == {"switch", "number", "sensor", "button", "select"}
    assert retired_discovery_topics(config, "x") == ["homeassistant/media_player/hisense_x/config"]
    assert set(retired_discovery_topics(config, "x")) < set(remove_all_discoveries(config, "x"))
