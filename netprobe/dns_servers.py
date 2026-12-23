"""Times a name lookup at every DNS server and counts the failures.

Each lookup runs in its own thread, so one slow server can't hold up the others or the pings.

What counts as what, the same as in v1:

- A lookup works if the server gives an address for the name within TIMEOUT. Anything else is a
  failure, whether the server is silent, refuses, or says that the name doesn't exist
- There is one attempt per lookup, without a retry that would hide a lost packet
- If this computer itself can't do the lookup, it isn't counted, as that says nothing about the server
"""

import logging
import select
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
    client: "Client"
    job: Job = None
    latest: Lookup | None = None
    total: int = 0
    failed: int = 0
    failures_in_a_row: int = 0
    failing_since: float | None = None
    error: str | None = None # Why lookups aren't possible
    lookups: deque = field(default_factory=deque)


class Client:
    """Looks up names at one server, always from the same port.

    Docker Desktop (seen in 4.28) stops delivering replies to a port that was used and then rested for some
    minutes, until it's restarted. With a new port for each lookup, ever more lookups would fail.

    The port can still turn out to be such a one, or the network can change. So after a lookup without a
    reply, the next is sent from a new port as well, and the port that gets the reply is kept.
    """

    def __init__(self, server):
        self.server = server
        self.sockets = [] # The one that got the last reply comes first
        self.silent = False # Whether the last lookup got no reply

    def look_up(self, name, timeout=TIMEOUT):
        """Returns how many seconds the lookup took, or raises LookupFailed or OSError. Must not run twice at once.

        Doesn't use dnspython's own sending, as its timeout goes wrong when the clock is changed.
        """
        self.prepare()
        query = dns.message.make_query(name, "A")
        started = clock()
        self.silent = True
        waiting, error = self.send(query.to_wire())
        while waiting:
            left = started + timeout - clock()
            if left <= 0:
                raise LookupFailed("no reply")
            for connection in select.select(waiting, [], [], left)[0]:
                try:
                    data = connection.recv(65535)
                    took = clock() - started
                    reply = dns.message.from_wire(data, ignore_trailing=True)
                except OSError as problem: # For example that nothing listens there
                    waiting.remove(connection)
                    error = problem
                    continue
                except dns.exception.DNSException:
                    continue
                if query.is_response(reply): # Otherwise it may be a late one to an earlier lookup
                    self.silent = False
                    self.keep(connection)
                    check(reply)
                    return took
        raise error

    def prepare(self):
        if self.silent or not self.sockets:
            for connection in self.sockets[1:]:
                connection.close()
            self.sockets = self.sockets[:1]
            family = socket.AF_INET6 if ":" in self.server.address else socket.AF_INET
            connection = socket.socket(family, socket.SOCK_DGRAM)
            connection.setblocking(False)
            try:
                connection.connect((self.server.address, self.server.port)) # Only lets replies from this server through
            except OSError:
                connection.close()
                raise
            self.sockets.append(connection)
        for connection in self.sockets:
            self.empty(connection)

    def empty(self, connection):
        """Removes late replies, and errors that belong to an earlier lookup."""
        for _ in range(100): # Never endless, whatever arrives
            try:
                connection.recv(65535)
            except BlockingIOError:
                return
            except OSError:
                pass

    def send(self, packet):
        """The sockets on which a reply can come, and the last error."""
        sent, error = [], None
        for connection in self.sockets:
            try:
                connection.send(packet)
                sent.append(connection)
            except OSError as problem:
                error = problem
        return sent, error

    def keep(self, connection):
        for other in self.sockets:
            if other is not connection:
                other.close()
        self.sockets = [connection]


def check(reply):
    if reply.rcode() != dns.rcode.NOERROR:
        raise LookupFailed(f"the server answered {dns.rcode.to_text(reply.rcode())}", answered=True)
    # A very long answer is cut short. It still shows that the lookup works
    if not reply.flags & dns.flags.TC and not any(records.rdtype == dns.rdatatype.A for records in reply.answer):
        raise LookupFailed("the server gave no address", answered=True)


class DnsTester:
    """Call step() over and over from one thread. It never waits. report() can be called from any thread."""

    def __init__(self, name, servers, new_client=Client, start=start_thread, clock=clock):
        self.name, self.new_client, self.clock = name, new_client, clock
        self.lock = threading.Lock()
        self.last_step = now = clock()
        self.states = [State(server, new_client(server)) for server in servers]
        for index, state in enumerate(self.states): # Spread over a second, so that they don't delay each other
            state.job = Job(lambda state=state: self.work(state.client), INTERVAL, first=now + index / len(servers), start=start)

    def step(self):
        with self.lock:
            now = self.clock()
            if now - self.last_step > PAUSE: # Asleep or frozen, so nothing is known about that time
                for state in self.states:
                    state.job.forget()
                    state.client = self.new_client(state.server) # The old one's port has rested, and it may still be in use
                    state.latest = state.failing_since = None
                    state.failures_in_a_row = 0
            self.last_step = now

            for state in self.states:
                finished = state.job.step(now)
                if finished:
                    self.count(state, *finished)
                while state.lookups and state.lookups[0].time < now - HISTORY:
                    state.lookups.popleft()

    def work(self, client): # In its own thread
        try:
            return client.look_up(self.name) * 1000, None, True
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
