"""Detection must survive odd replies, and discovery must return only TVs."""

import http.client
import socket
from unittest.mock import patch

import pytest

from pyvidaa import discovery, protocol
from pyvidaa.discovery import DiscoveredTV


@pytest.mark.parametrize("error", [
    socket.timeout("timed out"),
    ConnectionResetError(),
    http.client.RemoteDisconnected("closed"),
    http.client.IncompleteRead(b""),
    UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
])
def test_detection_errors_are_not_raised(error):
    with patch.object(protocol, "_fetch_descriptor", side_effect=error):
        assert protocol.detect_protocol("tv", retry_delay=0) is None


def test_detection_gives_up_on_a_tv_that_is_off():
    """Every attempt times out; each used to be repeated for 30 seconds."""
    now = [0.0]
    ports = []

    def time_out(host, port, timeout):
        ports.append(port)
        now[0] += timeout
        raise socket.timeout("timed out")

    def sleep(seconds):
        now[0] += seconds

    with patch.object(protocol, "_fetch_descriptor", side_effect=time_out), \
            patch.object(protocol.time, "monotonic", lambda: now[0]), \
            patch.object(protocol.time, "sleep", sleep):
        assert protocol.detect_protocol("tv") is None

    assert now[0] <= 13
    assert set(ports[:2]) == {38400, 18400}


def test_discover_all_returns_only_tvs():
    found = {
        "tv": DiscoveredTV("tv", source="ssdp_msearch", location="http://tv/desc.xml"),
        "asleep": DiscoveredTV("asleep", source="ssdp_msearch",
                               location="http://asleep:1/MediaServer/rendererdevicedesc.xml"),
        "router": DiscoveredTV("router", source="ssdp_msearch", location="http://router/igd.xml"),
    }
    udp = {"old": DiscoveredTV("old", source="udp")}

    def probe(ip):
        return DiscoveredTV("tv", name="Lounge", source="probe") if ip == "tv" else None

    with patch.object(discovery, "discover_ssdp", return_value=found), \
            patch.object(discovery, "discover_udp", return_value=udp), \
            patch.object(discovery, "probe_ip", side_effect=probe):
        devices = discovery.discover_all(timeout=0)

    assert set(devices) == {"tv", "asleep", "old"}
    assert (devices["tv"].name, devices["tv"].source) == ("Lounge", "ssdp_msearch")
