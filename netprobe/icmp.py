"""Sends and receives pings. It works out nothing about them, that is up to ping.py.

Linux has two kinds of socket for this. The first needs no permissions, and Docker 20.10 and
later allow it. The second needs the NET_RAW permission, which Docker gives containers by
default. Trying both covers old versions of Docker as well as locked down containers.
"""

import os
import select
import socket
import struct
import time

ECHO_REQUEST, ECHO_REPLY = 8, 0
SO_TIMESTAMPNS = 35 # Missing from Python's socket module
PAYLOAD_SIZE = 56 # The same as the ping command


def clock():
    """Seconds since some fixed point. Clock changes don't affect it, and it keeps counting while the computer sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) if hasattr(time, "CLOCK_BOOTTIME") else time.monotonic()


class PingUnavailable(Exception):
    """Pings can't be sent from here at all, which says nothing about the connection."""


class PingSocket:
    def __init__(self):
        self.token = os.urandom(8) # Tells our replies from those to other programs
        self.socket, self.raw = open_socket()
        self.socket.setblocking(False)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
        except OSError: # Only makes the timing a little more exact
            pass

    def send(self, address, number):
        """Sends one ping and returns when. Raises OSError if it can't leave this computer."""
        packet = build_request(self.token, number)
        sent = clock()
        self.socket.sendto(packet, (address, 0))
        return sent

    def receive(self, timeout):
        """Waits for replies and returns the number of each ping answered, and when the reply arrived."""
        select.select([self.socket], [], [], timeout)
        replies = []
        for _ in range(1000): # A flood of packets must not keep us here forever
            try:
                packet, extra, _, _ = self.socket.recvmsg(2048, 128)
            except BlockingIOError:
                break
            received = clock() - time_in_queue(extra, time.time())
            number = read_reply(packet, self.token, self.raw)
            if number is not None:
                replies.append((number, received))
        return replies

    def close(self):
        self.socket.close()


def open_socket():
    errors = []
    for kind in (socket.SOCK_DGRAM, socket.SOCK_RAW):
        try:
            return socket.socket(socket.AF_INET, kind, socket.IPPROTO_ICMP), kind == socket.SOCK_RAW
        except OSError as error:
            errors.append(error.strerror)
    raise PingUnavailable(" / ".join(errors))


def checksum(data):
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def build_request(token, number):
    identifier = int.from_bytes(token[:2], "big")
    payload = (token + struct.pack("!Q", number)).ljust(PAYLOAD_SIZE, b"\0")
    header = struct.pack("!BBHHH", ECHO_REQUEST, 0, 0, identifier, number & 0xFFFF)
    header = struct.pack("!BBHHH", ECHO_REQUEST, 0, checksum(header + payload), identifier, number & 0xFFFF)
    return header + payload


def read_reply(packet, token, raw):
    """The number of the ping that was answered, or None if this isn't a reply to one of ours."""
    if raw and packet: # Raw sockets include the IP header
        packet = packet[(packet[0] & 0x0F) * 4:]
    if len(packet) < 24 or packet[0] != ECHO_REPLY or packet[8:16] != token:
        return None
    return struct.unpack("!Q", packet[16:24])[0]


def time_in_queue(extra, wall_time):
    """How long a packet waited for us to read it, so that a busy computer doesn't look like a slow connection."""
    for level, kind, data in extra:
        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS and len(data) in (8, 16):
            seconds, nanoseconds = struct.unpack("=qq" if len(data) == 16 else "=ii", data)
            waited = wall_time - seconds - nanoseconds / 1e9
            if 0 <= waited < 10: # Anything else means that the clock was just changed
                return waited
    return 0
