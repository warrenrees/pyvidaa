"""LEGACY TVs pair with a PIN and a token, and punish some queries with a PIN."""

from types import SimpleNamespace
import json

import pytest

from pyvidaa.client import VidaaTV
from pyvidaa.config import TokenStorage
from pyvidaa.protocol import AuthMethod
from pyvidaa.topics import (
    TOPIC_GET_STATE,
    TOPIC_TOKEN_RESPONSE,
    TOPIC_VIDAA_CONNECT,
    get_topic,
)

MAC = "AA:BB:CC:DD:EE:01"


def _tv(method, **kwargs):
    kwargs.setdefault("enable_persistence", False)
    tv = VidaaTV("tv.invalid", use_ssl=False, mac_address=MAC, use_dynamic_auth=True,
                 auth_method=method, **kwargs)
    tv._connected = True
    tv.sent = []

    def publish(topic, payload=""):
        tv.sent.append(topic)
        return True

    tv._publish = publish
    return tv


@pytest.mark.parametrize("method", [AuthMethod.LEGACY, AuthMethod.MIDDLE, AuthMethod.MODERN])
def test_pairing_asks_for_a_pin(method):
    tv = _tv(method)

    assert tv.start_pairing() is True
    assert tv.sent == [get_topic(TOPIC_VIDAA_CONNECT, tv.client_id)]


def test_static_pairing_still_uses_an_ordinary_command():
    tv = _tv(AuthMethod.STATIC)

    assert tv.start_pairing() is True
    assert tv.sent == [get_topic(TOPIC_GET_STATE, tv.client_id)]


def _accept_pin(tv, token):
    def message(topic, payload):
        tv._on_message(None, None, SimpleNamespace(
            topic=get_topic(topic, tv.client_id), payload=json.dumps(payload).encode()))

    def publish(topic, payload=""):
        if topic.endswith("/actions/authenticationcode"):
            message("/remoteapp/mobile/{client}/ui_service/data/authenticationcode", {"result": 1})
        elif topic.endswith("/data/gettoken") and token:
            message(TOPIC_TOKEN_RESPONSE, {"accesstoken": "A", "refreshtoken": "R"})
        return True

    tv._publish = publish


def test_legacy_pairing_saves_the_token_with_its_method(tmp_path):
    storage = TokenStorage(tmp_path / "tokens.json")
    tv = _tv(AuthMethod.LEGACY, enable_persistence=True, storage=storage)
    _accept_pin(tv, token=True)
    tv.connect = lambda **kwargs: True

    assert tv.authenticate("1234", timeout=1) is True
    saved = storage.get_token(host="tv.invalid")
    assert (saved["auth_method"], saved["access_token"]) == ("legacy", "A")


@pytest.mark.parametrize("reconnected", [True, False])
def test_pairing_reconnects_with_the_new_token(reconnected):
    """The TV sends nothing back in the session that paired (seen on a 32A35HUV)."""
    tv = _tv(AuthMethod.MODERN)
    _accept_pin(tv, token=True)
    passwords = []

    def connect(**kwargs):
        passwords.append(tv._client.password if hasattr(tv._client, "password") else tv._password)
        assert kwargs["try_fallback"] is False  # would replace the paired client ID
        return reconnected

    tv.connect = connect

    assert tv.authenticate("1234", timeout=1) is True  # paired and saved either way
    assert passwords in (["A"], [b"A"])
    assert tv._should_try_fallback() is False


def test_legacy_pairing_without_a_token_is_not_saved_as_static(tmp_path):
    storage = TokenStorage(tmp_path / "tokens.json")
    tv = _tv(AuthMethod.LEGACY, enable_persistence=True, storage=storage)
    _accept_pin(tv, token=False)

    assert tv.authenticate("1234", timeout=0.05) is False
    assert storage.get_token(host="tv.invalid") is None


def test_state_and_volume_come_from_broadcasts_only():
    tv = _tv(AuthMethod.LEGACY)
    assert tv.get_state(timeout=0.05) is None
    assert tv.get_volume(timeout=0.05) is None

    def broadcast(topic, payload):
        tv._on_message(None, None, SimpleNamespace(topic=topic, payload=json.dumps(payload).encode()))

    broadcast("/remoteapp/mobile/broadcast/ui_service/state", {"statetype": "livetv"})
    broadcast("/remoteapp/mobile/broadcast/platform_service/actions/volumechange",
              {"volume_type": 0, "volume_value": 12})

    assert tv.get_state(timeout=0.05) == {"statetype": "livetv"}
    assert tv.get_volume(timeout=0.05) == 12
    assert tv.sent == []
