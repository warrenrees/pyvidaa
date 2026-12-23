"""Key names people type must reach the TV as codes it knows."""

from unittest.mock import MagicMock

import pytest

from pyvidaa.client import VidaaTV
from pyvidaa.keys import ALL_KEYS, get_key


@pytest.mark.parametrize("name, code", [
    ("back", "KEY_RETURNS"),
    ("KEY_BACK", "KEY_RETURNS"),
    ("returns", "KEY_RETURNS"),
    ("rewind", "KEY_BACKS"),
    ("volume_up", "KEY_VOLUMEUP"),
    ("KEY_VOLUME_UP", "KEY_VOLUMEUP"),
    ("vol_down", "KEY_VOLUMEDOWN"),
    ("ch_up", "KEY_CHANNELUP"),
    ("vol+", "KEY_VOLUMEUP"),
    ("ch-", "KEY_CHANNELDOWN"),
    ("Enter", "KEY_OK"),
    ("forwards", "KEY_FORWARDS"),
    ("KEY_FAST_FORWARD", "KEY_FORWARDS"),
    ("ok_long_press", "KEY_OK_LONG_PRESS"),
    ("mute_long", "KEY_MUTE_LONG_PRESS"),
    ("tv_mute", "KEY_TVMUTE"),
    ("5", "KEY_5"),
])
def test_get_key(name, code):
    assert get_key(name) == code
    assert code in ALL_KEYS


def test_unknown_name_is_not_a_known_key():
    assert get_key("nonsense") == "KEY_NONSENSE"
    assert get_key("nonsense") not in ALL_KEYS


@pytest.mark.parametrize("key, sent", [
    ("KEY_FAST_FORWARD", "KEY_FORWARDS"),  # sent by ha_vidaatv
    ("KEY_REWIND", "KEY_BACKS"),
    ("KEY_VOLUME_UP", "KEY_VOLUMEUP"),
    ("KEY_BACK", "KEY_BACK"),  # an exact code is never reinterpreted
    ("KEY_FUTURE", "KEY_FUTURE"),
])
def test_send_key_accepts_constant_names(key, sent):
    tv = VidaaTV("tv.invalid", use_ssl=False, enable_persistence=False)
    tv._publish = MagicMock(return_value=True)

    assert tv.send_key(key) is True
    assert tv._publish.call_args.args[1] == sent
