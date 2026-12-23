"""CLI behaviour when the TV cannot do what was asked."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pyvidaa import cli
from pyvidaa.client import AppListTimeoutError, AppNotFoundError


@pytest.fixture
def tv(monkeypatch):
    tv = MagicMock()
    tv.connect.return_value = True
    monkeypatch.setattr(cli, "create_tv_client", lambda *a, **k: tv)
    monkeypatch.setattr(cli, "get_default_tv", lambda: None)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    return tv


@pytest.mark.parametrize("error", [AppNotFoundError, AppListTimeoutError])
def test_app_reports_launch_errors(tv, capsys, error):
    tv.launch_app.side_effect = error("no such app")

    cli.cmd_app(SimpleNamespace(tv=None, ip=None, name="nope"))

    assert "Failed to launch: no such app" in capsys.readouterr().err
    tv.disconnect.assert_called_once()


@pytest.mark.parametrize("powered_on, code", [(True, 0), (False, 1)])
def test_on_reports_unknown_state(tv, capsys, powered_on, code):
    tv.power_on.return_value = powered_on

    assert cli.cmd_on(SimpleNamespace(tv=None, ip=None)) == code

    captured = capsys.readouterr()
    assert ("TV is on!" in captured.out) is powered_on
    assert ("could not confirm" in captured.err) is not powered_on
    tv.disconnect.assert_called_once()
