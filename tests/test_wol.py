"""Wake-on-LAN packets, without sending any."""

from unittest.mock import patch

import pytest

from pyvidaa import wol

WIFI, ETHERNET = "AA:BB:CC:DD:EE:01", "aabbccddee02"


@pytest.fixture
def sent():
    packets = []

    def sendto(packet, address):
        packets.append((packet, address))

    with patch.object(wol.socket, "socket") as factory, patch.object(wol.time, "sleep"):
        factory.return_value.__enter__.return_value.sendto = sendto
        yield packets


def test_usual_ports_then_the_way_the_app_does_it(sent):
    assert wol.wake_tv(WIFI, "10.0.0") is True

    magic = b"\xff" * 6 + bytes.fromhex("AABBCCDDEE01") * 16
    hosts = ("255.255.255.255", "10.0.0.255")
    assert sent[:4] == [(magic, (host, port)) for host in hosts for port in (9, 7)]
    assert sent[4:] == [(magic + b"\x00" * 6, (host, 33129)) for host in hosts] * 5


def test_both_interfaces_are_woken(sent):
    assert wol.wake_tv([WIFI, ETHERNET]) is True

    woken = {packet[6:12] for packet, (_, port) in sent if port == 33129}
    assert woken == {bytes.fromhex("AABBCCDDEE01"), bytes.fromhex("AABBCCDDEE02")}


@pytest.mark.parametrize("macs", ["192.168.1.5", []])
def test_nothing_usable_is_reported(sent, macs):
    assert wol.wake_tv(macs) is False
    assert sent == []
