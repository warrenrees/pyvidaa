"""The token file holds logins for every TV: keep it private and intact."""

import asyncio
import json
import os
import stat

import pytest

from pyvidaa.async_client import AsyncVidaaTV
from pyvidaa.config import TokenStorage


@pytest.fixture
def storage(tmp_path):
    return TokenStorage(tmp_path / "tokens.json")


def _save(storage, host="tv1"):
    storage.save_token(f"{host}:36669", host, access_token="secret")


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_file_is_private_even_if_it_was_not(storage):
    storage.storage_path.write_text("{}")
    storage.storage_path.chmod(0o644)

    _save(storage)

    assert stat.S_IMODE(storage.storage_path.stat().st_mode) == 0o600
    assert [p.name for p in storage.storage_path.parent.iterdir()] == ["tokens.json"]


@pytest.mark.parametrize("content", ['{"tv1": {"access', "[]", ""])
def test_damaged_file_is_kept(storage, content):
    storage.storage_path.write_text(content)
    assert storage.get_token(host="tv2") is None

    _save(storage, "tv2")

    assert storage.get_token(host="tv2")["access_token"] == "secret"
    kept = list(storage.storage_path.parent.glob("tokens.json.damaged-*"))
    assert [p.read_text() for p in kept] == [content]


def test_failed_replace_still_saves(storage, monkeypatch):
    """A file bind-mounted into a container cannot be replaced."""
    _save(storage)

    def refuse(src, dst):
        raise OSError(16, "Device or resource busy")

    monkeypatch.setattr(os, "replace", refuse)
    _save(storage, "tv2")

    assert set(json.loads(storage.storage_path.read_text())) == {"tv1:36669", "tv2:36669"}
    assert len(list(storage.storage_path.parent.iterdir())) == 1


def test_symlink_is_kept(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}")
    link = tmp_path / "tokens.json"
    link.symlink_to(real)

    _save(TokenStorage(link))

    assert link.is_symlink()
    assert "tv1:36669" in json.loads(real.read_text())


def test_async_status_reads_the_custom_store(storage):
    _save(storage)
    tv = AsyncVidaaTV("tv1", storage=storage)

    assert asyncio.run(tv.async_token_status())["has_token"] is True
