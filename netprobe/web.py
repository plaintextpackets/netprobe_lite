"""Makes a small secure connection to each site and times it.

It shows whether a site that doesn't answer pings is really down. If the connection works, only
ping is blocked. That needs the whole handshake with a checked certificate: a proxy, a
provider's login page or Docker Desktop itself can accept a connection for a site that can't be
reached.

The address comes from the pings, so a failed name lookup isn't mistaken for a failed connection.
"""

import logging
import socket
import ssl
import threading
from collections import deque
from dataclasses import dataclass, field

from netprobe.icmp import clock
from netprobe.jobs import Job, NotPossible, reason_for, start_thread
from netprobe.ping import HISTORY, PAUSE

log = logging.getLogger(__name__)

PORT = 443
INTERVAL = 30 # Seconds between connections to the same site
TIMEOUT = 5 # Seconds
SILENT_AFTER = 4 # Seconds without a ping reply. Less than DOWN_AFTER, so that the result is there in time
SILENT_INTERVAL = 10 # Between connections to a site that doesn't answer pings


@dataclass(frozen=True)
class Connection:
    time: float # When it was started, as given by icmp.clock()
    latency: float | None # Milliseconds until it was ready to use, None if it failed
    error: str | None = None


@dataclass(frozen=True)
class WebReport:
    site: str
    latest: Connection | None # None when there is nothing to report
    connections: tuple[Connection, ...] # The last 5 minutes, oldest first


@dataclass(eq=False)
class State:
    job: Job
    latest: Connection | None = None
    refused: str | None = None # Why connections aren't possible
    connections: deque = field(default_factory=deque)


def connect(name, address, port=PORT, timeout=TIMEOUT, context=ssl.create_default_context()):
    """Returns how many seconds the connection took, or raises OSError."""
    started = clock()
    with socket.create_connection((address, port), timeout) as plain:
        plain.settimeout(max(started + timeout - clock(), 0.001))
        with context.wrap_socket(plain, server_hostname=name):
            return clock() - started


class WebTester:
    """Call step() over and over from the thread that runs the pings. It never waits. report() can be called from any thread."""

    def __init__(self, sites, connect=connect, start=start_thread, clock=clock):
        self.sites, self.connect, self.clock = sites, connect, clock # The sites of the Pinger
        self.lock = threading.Lock()
        self.last_step = now = clock()
        self.states = [ # Spread over a second, so that they don't delay each other
            State(Job(lambda site=site: self.work(site), INTERVAL, first=now + index / len(sites), start=start))
            for index, site in enumerate(sites)
        ]

    def step(self):
        with self.lock:
            now = self.clock()
            paused = now - self.last_step > PAUSE # Asleep or frozen, so nothing is known about that time
            self.last_step = now
            for site, state in zip(self.sites, self.states):
                job = state.job
                if paused:
                    job.forget()
                    state.latest = None
                if site.silent_since is not None and now - site.silent_since >= SILENT_AFTER:
                    job.next_run = min(job.next_run, now if job.last_run < site.silent_since else job.last_run + SILENT_INTERVAL)
                if site.address or site.looked_up: # Otherwise the first lookup is still running
                    finished = job.step(now)
                    if finished:
                        self.count(site, state, *finished)
                while state.connections and state.connections[0].time < now - HISTORY:
                    state.connections.popleft()

    def work(self, site): # In its own thread
        try:
            if not site.address:
                return None, "its address isn't known"
            return self.connect(site.name, site.address) * 1000, None
        except Exception as error:
            try:
                return None, reason_for(error)
            except NotPossible as refused:
                return refused

    def count(self, site, state, started, result):
        if isinstance(result, NotPossible):
            if str(result) != state.refused:
                log.error("Connections to %s can't be made from this container, so they aren't measured: %s", site.name, result)
            state.refused, state.latest = str(result), None
            return
        state.refused = None
        state.latest = Connection(started, *result)
        state.connections.append(state.latest)

    def report(self):
        with self.lock:
            return [WebReport(site.name, state.latest, tuple(state.connections)) for site, state in zip(self.sites, self.states)]
