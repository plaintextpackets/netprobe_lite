"""Times a name lookup at every DNS server and counts the failures.

Each lookup runs in its own thread, so one slow server can't hold up the others or the pings.

What counts as what, the same as in v1:

- A lookup works if the server gives an address for the name within TIMEOUT. Anything else is a
  failure, whether the server is silent, refuses, or says that the name doesn't exist
- There is one attempt per lookup, without a retry that would hide a lost packet
- If this computer itself can't do the lookup, it isn't counted, as that says nothing about the server
"""

import logging
import socket
import threading
from collections import deque
from dataclasses import dataclass, field

import dns.exception
import dns.flags
import dns.message
import dns.rcode
import dns.rdatatype

from netprobe.icmp import clock
from netprobe.jobs import Job, NotPossible, reason_for, start_thread
from netprobe.ping import HISTORY, PAUSE
from netprobe.settings import DnsServer

log = logging.getLogger(__name__)

INTERVAL = 10 # Seconds between lookups at the same server
TIMEOUT = 5 # Seconds
FAILURES_TO_LOG = 2 # In a row, as single packets get lost all the time


class LookupFailed(Exception):
    def __init__(self, reason, answered=False):
        super().__init__(reason)
        self.answered = answered


@dataclass(frozen=True)
class Lookup:
    time: float # When it was started, as given by icmp.clock()
    latency: float | None # Milliseconds, None if it failed
    error: str | None = None
    answered: bool = True # False if nothing came back. A server that answers with an error can be reached


@dataclass(frozen=True)
class ServerReport:
    server: DnsServer
    latest: Lookup | None # None when there is nothing to report
    total: int # Lookups since Netprobe started
    failed: int
    failing_since: float | None # The first failure since the last lookup that worked
    lookups: tuple[Lookup, ...] # The last 5 minutes, oldest first


@dataclass(eq=False)
class State:
    server: DnsServer
    job: Job
    latest: Lookup | None = None
    total: int = 0
    failed: int = 0
    failures_in_a_row: int = 0
    failing_since: float | None = None
    error: str | None = None # Why lookups aren't possible
    lookups: deque = field(default_factory=deque)


def look_up(name, server, timeout=TIMEOUT):
    """Returns how many seconds the lookup took, or raises LookupFailed or OSError.

    Doesn't use dnspython's own sending, as its timeout goes wrong when the clock is changed.
    """
    query = dns.message.make_query(name, "A")
    family = socket.AF_INET6 if ":" in server.address else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as connection:
        connection.connect((server.address, server.port)) # Only lets replies from this server through
        packet = query.to_wire()
        started = clock()
        connection.send(packet)
        while True:
            left = started + timeout - clock()
            if left <= 0:
                raise LookupFailed("no reply")
            connection.settimeout(left)
            try:
                data = connection.recv(65535)
            except TimeoutError:
                raise LookupFailed("no reply") from None
            took = clock() - started
            try:
                reply = dns.message.from_wire(data, ignore_trailing=True)
            except dns.exception.DNSException:
                continue
            if query.is_response(reply):
                break

    if reply.rcode() != dns.rcode.NOERROR:
        raise LookupFailed(f"the server answered {dns.rcode.to_text(reply.rcode())}", answered=True)
    # A very long answer is cut short. It still shows that the lookup works
    if not reply.flags & dns.flags.TC and not any(records.rdtype == dns.rdatatype.A for records in reply.answer):
        raise LookupFailed("the server gave no address", answered=True)
    return took


class DnsTester:
    """Call step() over and over from one thread. It never waits. report() can be called from any thread."""

    def __init__(self, name, servers, look_up=look_up, start=start_thread, clock=clock):
        self.name, self.look_up, self.clock = name, look_up, clock
        self.lock = threading.Lock()
        self.last_step = now = clock()
        self.states = [ # Spread over a second, so that they don't delay each other
            State(server, Job(lambda server=server: self.work(server), INTERVAL, first=now + index / len(servers), start=start))
            for index, server in enumerate(servers)
        ]

    def step(self):
        with self.lock:
            now = self.clock()
            if now - self.last_step > PAUSE: # Asleep or frozen, so nothing is known about that time
                for state in self.states:
                    state.job.forget()
                    state.latest = state.failing_since = None
                    state.failures_in_a_row = 0
            self.last_step = now

            for state in self.states:
                finished = state.job.step(now)
                if finished:
                    self.count(state, *finished)
                while state.lookups and state.lookups[0].time < now - HISTORY:
                    state.lookups.popleft()

    def work(self, server): # In its own thread
        try:
            return self.look_up(self.name, server) * 1000, None, True
        except LookupFailed as error:
            return None, str(error), error.answered
        except Exception as error: # Mostly that there is no network
            try:
                return None, reason_for(error), False
            except NotPossible as refused:
                return refused

    def count(self, state, started, result):
        if isinstance(result, NotPossible):
            return self.not_possible(state, str(result))
        lookup = Lookup(started, *result)
        name = f"{state.server.name} ({state.server.address})"
        state.error, state.latest = None, lookup
        state.lookups.append(lookup)
        state.total += 1
        if lookup.error is None:
            if state.failures_in_a_row >= FAILURES_TO_LOG:
                log.info("DNS server %s works again", name)
            state.failures_in_a_row, state.failing_since = 0, None
            return
        state.failed += 1
        state.failures_in_a_row += 1
        if state.failures_in_a_row == 1:
            state.failing_since = lookup.time
        if state.failures_in_a_row == FAILURES_TO_LOG:
            log.warning("DNS server %s can't look up %s: %s", name, self.name, lookup.error)

    def not_possible(self, state, error):
        if error != state.error:
            log.error("DNS server %s can't be tested from this container, so it isn't measured: %s", state.server.name, error)
        state.error, state.latest, state.failing_since, state.failures_in_a_row = error, None, None, 0

    def report(self):
        with self.lock:
            return [
                ServerReport(state.server, state.latest, state.total, state.failed, state.failing_since, tuple(state.lookups))
                for state in self.states
            ]
