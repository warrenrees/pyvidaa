"""Volume, mute and malformed messages."""

import json
from types import SimpleNamespace

import pytest

from pyvidaa.client import VidaaTV
from pyvidaa.topics import TOPIC_SEND_KEY, get_topic

VOLUME = "/remoteapp/mobile/broadcast/platform_service/actions/volumechange"


@pytest.fixture
def tv():
    tv = VidaaTV("tv.invalid", use_ssl=False, enable_persistence=False)
    tv._connected = True
    tv.sent = []
    tv.replies = []

    def publish(topic, payload=""):
        tv.sent.append((topic, payload))
        for reply in tv.replies:
            deliver(tv, VOLUME, reply)
        return True

    tv._publish = publish
    return tv


def deliver(tv, topic, payload):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    tv._on_message(None, None, SimpleNamespace(topic=topic, payload=raw))


@pytest.mark.parametrize("volume_type", [0, 1])
def test_speaker_and_amplifier_volume(tv, volume_type):
    tv.replies = [{"volume_type": volume_type, "volume_value": 31}]
    assert tv.get_volume(timeout=0.1) == 31
    assert tv.cached_volume == 31


def test_mute_message_is_not_taken_as_the_volume(tv):
    tv.replies = [{"volume_type": 2, "volume_value": 1}, {"volume_type": 0, "volume_value": 17}]
    assert tv.get_volume(timeout=0.1) == 17
    assert tv.is_muted is True


@pytest.mark.parametrize("reported, wanted, presses", [
    (None, True, 1), (None, False, 0),
    (0, True, 1), (0, False, 0),
    (1, True, 0), (1, False, 1),
])
def test_set_mute_only_toggles_when_needed(tv, reported, wanted, presses):
    if reported is not None:
        deliver(tv, VOLUME, {"volume_type": 2, "volume_value": reported})

    assert tv.set_mute(wanted) is True
    assert tv.set_mute(wanted) is True  # repeating it changes nothing

    assert tv.sent == [(get_topic(TOPIC_SEND_KEY, tv.client_id), "KEY_MUTE")] * presses
    assert tv.is_muted is wanted


@pytest.mark.parametrize("topic", [
    VOLUME,
    "/remoteapp/mobile/broadcast/ui_service/state",
    "/remoteapp/mobile/broadcast/ui_service/data/hotelmodechange",
])
@pytest.mark.parametrize("payload", [b"\xff\xfe", b"{", b""])
def test_malformed_payload_does_not_escape_the_mqtt_thread(tv, topic, payload):
    deliver(tv, topic, payload)
