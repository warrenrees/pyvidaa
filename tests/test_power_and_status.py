"""Power when the TV does not report its state, and why a connect failed."""

from unittest.mock import MagicMock

import pytest

from pyvidaa.client import VidaaTV


def _tv(state=None, info=None):
    tv = VidaaTV("tv.invalid", use_ssl=False, enable_persistence=False)
    tv._connected = True
    tv.get_state = MagicMock(return_value=state)
    tv.get_tv_info = MagicMock(return_value=info)
    tv.send_key = MagicMock(return_value=True)
    return tv


@pytest.mark.parametrize("state, info, on, presses_on, presses_off", [
    ({"statetype": "livetv"}, None, True, 0, 1),
    ({"statetype": "fake_sleep_1"}, None, True, 0, 1),
    ({"statetype": "fake_sleep_0"}, None, False, 1, 0),
    # The broadcast state is more specific, so gettvinfo does not override it.
    ({"statetype": "livetv"}, {"fake_sleep_state": 0}, True, 0, 1),
    (None, {"fake_sleep_state": 1}, True, 0, 1),
    (None, {"fake_sleep_state": 0}, False, 1, 0),
    (None, {"fake_sleep_state": "0"}, False, 1, 0),
])
def test_power_uses_the_known_state(state, info, on, presses_on, presses_off):
    tv = _tv(state, info)
    assert tv.is_on() is on

    assert tv.power_on() is True
    assert tv.send_key.call_count == presses_on
    tv.send_key.reset_mock()
    assert tv.power_off() is True
    assert tv.send_key.call_count == presses_off


@pytest.mark.parametrize("info", [None, {}, [], {"fake_sleep_state": None}])
def test_unknown_power_state_sends_nothing(info):
    tv = _tv(None, info)

    assert (tv.is_on(), tv.power_on(), tv.power_off()) == (False, False, False)
    tv.send_key.assert_not_called()


@pytest.mark.parametrize("rc, rejected", [(0, False), (3, False), (4, True), (5, True)])
def test_login_rejected(rc, rejected):
    tv = _tv()
    tv._client = MagicMock()
    assert tv.login_rejected is False

    tv._on_connect(tv._client, None, None, rc)

    assert tv.login_rejected is rejected


def test_login_rejected_survives_a_failed_fallback_but_not_a_new_connect():
    tv = _tv()
    tv._client = MagicMock()
    tv._on_connect(tv._client, None, None, 5)
    tv._on_connect(tv._client, None, None, 3)
    assert tv.login_rejected is True

    tv._client.connect.side_effect = OSError("unreachable")
    assert tv.connect(timeout=0.01) is False
    assert tv.login_rejected is False
