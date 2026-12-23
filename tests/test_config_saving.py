"""Saving must update the file in use, and keep environment values out of it."""

import yaml
import pytest

from pyvidaa.config import loader


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    for name in loader.ENV_MAPPINGS:
        monkeypatch.delenv(name, raising=False)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    path = tmp_path / "home" / "config.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump({
        "mqtt": {"host": "broker", "password": "from-file"},
        "tvs": {"10.0.0.5": {"host": "10.0.0.5", "alias": "lounge", "mac": "AA:BB:CC:DD:EE:01"}},
        "default_tv": "lounge",
    }))
    monkeypatch.setattr(loader, "CONFIG_SEARCH_PATHS", [path])
    monkeypatch.setattr(loader, "LEGACY_CLI_CONFIG", tmp_path / "none.json")
    monkeypatch.setattr(loader, "LEGACY_BRIDGE_CONFIGS", [])
    monkeypatch.setattr(loader, "_cached_config", None)
    monkeypatch.setattr(loader, "_cached_path", None)
    return path


def _saved(path):
    return yaml.safe_load(path.read_text())


def test_saves_to_the_file_it_loaded(config_file):
    assert loader.set_tv_mac("AA:BB:CC:DD:EE:02") is True
    assert _saved(config_file)["tvs"]["10.0.0.5"]["mac"] == "AA:BB:CC:DD:EE:02"
    assert list((config_file.parent.parent / "work").iterdir()) == []


def test_new_config_goes_to_the_current_directory(config_file):
    config_file.unlink()
    assert loader.add_tv("10.0.0.9", "10.0.0.9") is True
    assert "10.0.0.9" in _saved(config_file.parent.parent / "work" / "config.yaml")["tvs"]


def test_environment_values_are_used_but_not_saved(config_file, monkeypatch):
    monkeypatch.setenv("MQTT_PASSWORD", "secret")
    monkeypatch.setenv("MQTT_USERNAME", "someone")
    monkeypatch.setenv("TV_HOST", "10.0.0.77")
    monkeypatch.setattr(loader, "CONFIG_SEARCH_PATHS", [config_file])
    config = loader.get_config()
    config["default_tv"] = "10.0.0.5"  # TV_* apply to a default given by ID
    assert (config["mqtt"]["password"], config["mqtt"]["username"]) == ("secret", "someone")

    assert loader.update_tv_config("10.0.0.5", {"name": "Lounge"}) is True

    text = config_file.read_text()
    assert "secret" not in text and "someone" not in text and "10.0.0.77" not in text
    saved = _saved(config_file)
    assert saved["mqtt"]["password"] == "from-file"
    assert saved["tvs"]["10.0.0.5"]["name"] == "Lounge"


def test_a_value_set_by_the_caller_replaces_the_environment(config_file, monkeypatch):
    config = yaml.safe_load(config_file.read_text())
    config["default_tv"] = "10.0.0.5"
    config_file.write_text(yaml.safe_dump(config))
    monkeypatch.setenv("TV_MAC", "AA:BB:CC:DD:EE:03")

    loader.set_tv_mac("AA:BB:CC:DD:EE:04")

    assert _saved(config_file)["tvs"]["10.0.0.5"]["mac"] == "AA:BB:CC:DD:EE:04"


def test_alias_updates_the_same_tv(config_file):
    assert loader.update_tv_config("lounge", {"name": "Big TV"}) is True
    tvs = _saved(config_file)["tvs"]
    assert list(tvs) == ["10.0.0.5"]
    assert tvs["10.0.0.5"]["name"] == "Big TV"
