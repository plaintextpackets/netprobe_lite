import errno
import socket
import struct

import pytest

from netprobe import icmp
from netprobe.icmp import SO_TIMESTAMPNS, PingUnavailable, build_request, checksum, open_socket, read_reply, time_in_queue

TOKEN = b"netprobe"


def reply(number, kind=0, token=TOKEN):
    return bytes([kind]) + build_request(token, number)[1:]


def test_request_is_a_valid_ping():
    packet = build_request(TOKEN, 70000)
    assert len(packet) == 64 # Shown as 64 bytes by the ping command
    assert packet[:2] == b"\x08\x00"
    assert checksum(packet) == 0
    assert struct.unpack("!H", packet[6:8])[0] == 70000 - 65536


@pytest.mark.parametrize("number", [1, 65535, 65536, 2**40])
def test_reply_is_matched_to_its_ping(number): # The usual sequence number starts over after 18 hours
    assert read_reply(reply(number), TOKEN, raw=False) == number
    assert read_reply(b"\x46" + bytes(23) + reply(number), TOKEN, raw=True) == number # IP header with an option


@pytest.mark.parametrize("packet", [
    b"", b"\0", reply(1)[:20],
    reply(1, kind=8), # Our own request, seen when pinging this computer
    reply(1, kind=3), # Destination unreachable
    reply(1, token=b"someone!"),
])
def test_other_packets_are_ignored(packet):
    assert read_reply(packet, TOKEN, raw=False) is None
    assert read_reply(b"\x45" + bytes(19) + packet if packet else b"", TOKEN, raw=True) is None


def stamp(seconds, layout="=qq"):
    return [(socket.SOL_SOCKET, SO_TIMESTAMPNS, struct.pack(layout, seconds, 500_000_000))]


def test_time_in_queue():
    assert time_in_queue(stamp(100), 100.75) == 0.25
    assert time_in_queue(stamp(100, "=ii"), 100.75) == 0.25 # 32-bit ARM
    assert time_in_queue([], 100) == 0


@pytest.mark.parametrize("wall_time", [50, 5000])
def test_clock_change_does_not_affect_latency(wall_time):
    assert time_in_queue(stamp(100), wall_time) == 0


@pytest.fixture
def allowed(monkeypatch):
    def allow(*kinds):
        def create(family, kind, protocol):
            if kind not in kinds:
                raise PermissionError(errno.EPERM, "Operation not permitted")
            return kind
        monkeypatch.setattr(icmp.socket, "socket", create)
    return allow


def test_prefers_the_socket_without_permissions(allowed):
    allowed(socket.SOCK_DGRAM, socket.SOCK_RAW)
    assert open_socket() == (socket.SOCK_DGRAM, False)


def test_falls_back_to_a_raw_socket_on_old_docker(allowed):
    allowed(socket.SOCK_RAW)
    assert open_socket() == (socket.SOCK_RAW, True)


def test_neither_socket_allowed(allowed):
    allowed()
    with pytest.raises(PingUnavailable, match="not permitted"):
        open_socket()
