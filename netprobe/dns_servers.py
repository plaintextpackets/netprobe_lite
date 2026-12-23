"""Times a name lookup at every DNS server and counts the failures.

Each lookup runs in its own thread, so one slow server can't hold up the others or the pings.

What counts as what, the same as in v1:

- A lookup works if the server gives an address for the name within TIMEOUT. Anything else is a
  failure, whether the server is silent, refuses, or says that the name doesn't exist
- There is one attempt per lookup, without a retry that would hide a lost packet
- If this computer itself can't do the lookup, it isn't counted, as that says nothing about the server
"""

import errno
import logging
import math
import queue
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
from netprobe.ping import HISTORY, PAUSE, start_thread
from netprobe.settings import DnsServer

log = logging.getLogger(__name__)

INTERVAL = 10 # Seconds between lookups at the same server
TIMEOUT = 5 # Seconds
FAILURES_TO_LOG = 2 # In a row, as single packets get lost all the time

NOT_POSSIBLE = {errno.EPERM, errno.EACCES, errno.EMFILE, errno.ENFILE, errno.ENOMEM} # This computer's fault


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
    next_lookup: float
    started: float | None = None # Of the lookup that is running now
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
        self.name, self.look_up, self.start, self.clock = name, look_up, start, clock
        self.lock = threading.Lock()
        self.results = queue.SimpleQueue()
        self.last_step = now = clock()
        # Spread over a second, so that they don't delay each other
        self.states = [State(server, next_lookup=now + index / len(servers)) for index, server in enumerate(servers)]

    def step(self):
        with self.lock:
            now = self.clock()
            if now - self.last_step > PAUSE: # Asleep or frozen, so nothing is known about that time
                for state in self.states:
                    state.started = state.latest = state.failing_since = None
                    state.failures_in_a_row = 0
            self.last_step = now

            while not self.results.empty():
                state, lookup, problem = self.results.get()
                if state.started == (lookup.time if lookup else problem[0]): # Otherwise it's from before a pause
                    state.started = None
                    if lookup:
                        self.count(state, lookup)
                    else:
                        self.not_possible(state, problem[1])

            for state in self.states:
                if state.started is None and now >= state.next_lookup:
                    state.next_lookup += INTERVAL * (math.floor((now - state.next_lookup) / INTERVAL) + 1)
                    state.started = now
                    self.start(lambda state=state: self.work(state, now))
                while state.lookups and state.lookups[0].time < now - HISTORY:
                    state.lookups.popleft()

    def work(self, state, started): # In its own thread
        lookup = problem = None
        try:
            lookup = Lookup(started, self.look_up(self.name, state.server) * 1000)
        except LookupFailed as error:
            lookup = Lookup(started, None, str(error), error.answered)
        except Exception as error: # Mostly that there is no network
            reason = getattr(error, "strerror", None) or str(error)
            if isinstance(error, OSError) and error.errno in NOT_POSSIBLE:
                problem = started, reason
            else:
                lookup = Lookup(started, None, reason, answered=False)
        self.results.put((state, lookup, problem))

    def count(self, state, lookup):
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
