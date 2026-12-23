"""Pings every site once a second and keeps the results in memory.

One loop sends all pings and reads all replies without ever waiting for a particular site.
Name lookups can hang, so each runs in its own thread.

What counts as what:

- A ping is answered if its reply arrives within REPLY_WAIT, and lost otherwise. A later reply
  leaves it lost, but shows that the site is up. Duplicate replies are ignored
- Loss, latency and jitter cover 60 seconds of pings that had their full REPLY_WAIT. Counting
  newer ones would make loss look too low, as replies are known at once and losses aren't
- A ping that can't be sent because there is no network, or no address for the name, is lost
- A ping that this computer refuses to send for another reason isn't counted at all, as that
  says nothing about the connection
- If a lookup fails for a site that already has an address, that address is still pinged and the
  results count. DNS trouble is noted separately, so that it can be told from a lost connection
"""

import errno
import ipaddress
import logging
import math
import queue
import socket
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from netprobe.icmp import PingSocket, PingUnavailable, clock
from netprobe.jobs import start_thread

log = logging.getLogger(__name__)

# Times are in seconds
INTERVAL = 1
REPLY_WAIT = 5
WINDOW = 60
DOWN_AFTER = 10
HISTORY = 5 * 60 # How long single pings are kept
MIN_PINGS = 20 # With fewer results than this, one lost ping would look like a serious problem
PAUSE = 5 # A longer gap than this means that the computer was asleep or Netprobe was frozen. Must be well below DOWN_AFTER
LOOKUP_INTERVAL = 5 * 60
LOOKUP_RETRY = 10 # After a failed lookup, or while the site is down
ADDRESSES = ("1.1.1.1", "8.8.8.8") # Cloudflare and Google. Pinged as well, as they work without name lookups
REOPEN_INTERVAL = 10 # Between attempts when pings can't be sent at all
MAX_WAIT = 0.5 # Keeps stopping quick

NO_WAY_OUT = { # The ping couldn't leave because of the network, as opposed to ping not working
    errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EADDRNOTAVAIL, errno.ENODEV,
    errno.ENOBUFS, errno.EAGAIN, errno.ETIMEDOUT,
    getattr(errno, "EHOSTDOWN", None), getattr(errno, "ENONET", None), # Not on every system
}


@dataclass(slots=True)
class Ping:
    sent: float
    number: int | None = None # None if it never left
    reply_time: float | None = None # Seconds until the reply, even if it came too late

    @property
    def answered(self):
        return self.reply_time is not None and self.reply_time <= REPLY_WAIT


@dataclass(frozen=True)
class Stats:
    loss: float # Percent
    latency: float | None # Milliseconds, None without any reply
    jitter: float | None # Standard deviation of the latency, called mdev by the ping command
    pings: int # How many this is based on, 60 unless Netprobe just started or was interrupted


@dataclass(frozen=True)
class SiteReport:
    """Everything known about a site. Times are in seconds as given by icmp.clock()."""
    site: str
    stats: Stats | None # None when there is nothing to report
    down: bool | None # None when it isn't known yet, or can't be measured
    since: float | None # When it went up or down. Down counts from the last reply
    address: str | None
    lookup_failing_since: float | None
    pings: tuple[Ping, ...] # The last 5 minutes, oldest first
    has_answered: bool = False # At least once since Netprobe started


@dataclass(eq=False)
class Site:
    name: str
    next_ping: float
    address: str | None = None
    pings: deque = field(default_factory=deque)

    down: bool | None = None
    since: float | None = None
    has_answered: bool = False
    silent_since: float | None = None # Last reply, or the first ping if there was none
    error: str | None = None # Why pings can't be measured

    next_lookup: float | None = 0 # None for sites given as an address
    looking_up: bool = False
    looked_up: bool = False # At least one lookup has finished
    lookup_failing_since: float | None = None


def decided_pings(pings, now):
    """The 60 seconds of pings that had their full time to be answered."""
    return [ping for ping in pings if now - REPLY_WAIT - WINDOW < ping.sent <= now - REPLY_WAIT]


def statistics_of(pings):
    times = [ping.reply_time * 1000 for ping in pings if ping.answered]
    return Stats(
        loss=100 * (len(pings) - len(times)) / len(pings),
        latency=statistics.fmean(times) if times else None,
        jitter=statistics.pstdev(times) if times else None,
        pings=len(pings),
    )


def calculate_stats(pings, now):
    decided = decided_pings(pings, now)
    return statistics_of(decided) if len(decided) >= MIN_PINGS else None


def find_addresses(name):
    found = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_DGRAM)
    addresses = list(dict.fromkeys(entry[4][0] for entry in found))
    if "0.0.0.0" in addresses: # How ad blockers such as Pi-hole answer. Pinging it would reach this computer
        raise OSError("the DNS server blocks this name")
    return addresses


def is_address(name):
    try:
        ipaddress.IPv4Address(name)
        return True
    except ValueError:
        return False


class Pinger:
    """Call step() over and over from one thread. report() can be called from any thread."""

    def __init__(self, names, addresses=(), router=None, open_socket=PingSocket, find_addresses=find_addresses, start=start_thread, clock=clock, sleep=time.sleep):
        self.open_socket, self.find_addresses, self.start = open_socket, find_addresses, start
        self.clock, self.sleep = clock, sleep
        self.lock = threading.Lock()
        self.socket = None
        self.next_open = self.last_step = now = clock()
        self.unavailable = False
        self.last_number = 0
        self.in_flight = {} # Ping number: (site, ping)
        self.lookups = queue.SimpleQueue()
        targets = []
        everything = [*names, *addresses, *([router] if router else [])]
        for index, name in enumerate(everything): # Spread over the second, so that pings don't delay each other
            site = Site(name, next_ping=now + INTERVAL * index / len(everything))
            if is_address(name):
                site.address, site.next_lookup = name, None
            targets.append(site)
        self.targets = targets
        self.sites = targets[:len(names)]
        self.addresses = targets[len(names):len(names) + len(addresses)]
        self.router = targets[-1] if router else None

    def step(self):
        """Waits until there is something to do, but never long, and does it."""
        self.open_if_needed()
        wait = min(site.next_ping for site in self.targets) - self.clock()
        replies = self.receive(min(max(wait, 0), MAX_WAIT))
        with self.lock:
            now = self.clock()
            if now - self.last_step > PAUSE:
                self.resume(now)
            self.last_step = now
            for number, received in replies:
                self.handle_reply(number, received)
            while not self.lookups.empty():
                self.handle_lookup(*self.lookups.get(), now)
            for site in self.targets:
                self.check_down(site, now)
                self.look_up_if_due(site, now)
                if now >= site.next_ping:
                    self.ping(site, now)
                    # The next whole interval. After a delay, missed pings are skipped and not sent all at once
                    site.next_ping += INTERVAL * (math.floor((now - site.next_ping) / INTERVAL) + 1)
                self.forget_old(site, now)

    def report(self, with_pings=True):
        """The sites from the settings. Without the pings and their statistics it is quick enough to ask for all the time."""
        return self.report_on(self.sites, with_pings)

    def report_addresses(self, with_pings=True):
        """The addresses that are only there to tell a lost connection from failed name lookups."""
        return self.report_on(self.addresses, with_pings)

    def report_router(self, with_pings=True):
        """None if the user hasn't entered the router's address."""
        return self.report_on([self.router], with_pings)[0] if self.router else None

    def report_on(self, targets, with_pings):
        with self.lock:
            now = self.clock()
            return [
                SiteReport(
                    site=site.name,
                    stats=None if site.down is None or not with_pings else calculate_stats(site.pings, now),
                    down=site.down,
                    since=site.since,
                    address=site.address,
                    lookup_failing_since=site.lookup_failing_since,
                    pings=tuple(Ping(ping.sent, ping.number, ping.reply_time) for ping in site.pings) if with_pings else (),
                    has_answered=site.has_answered,
                )
                for site in targets
            ]

    def close(self):
        if self.socket:
            self.socket.close()
            self.socket = None

    # The socket

    def open_if_needed(self):
        if self.socket or self.clock() < self.next_open:
            return
        try:
            self.socket = self.open_socket()
        except PingUnavailable as error:
            self.next_open = self.clock() + REOPEN_INTERVAL
            if not self.unavailable:
                log.error("Pings can't be sent from this container, so nothing is measured: %s. Allow the NET_RAW permission (cap_add) to fix this", error)
            self.unavailable = True
            return
        if self.unavailable:
            log.info("Pings can be sent again")
        self.unavailable = False

    def receive(self, wait):
        if self.socket:
            try:
                return self.socket.receive(wait)
            except OSError as error:
                log.error("Reading replies failed, starting again: %s", error)
                self.close()
                self.next_open = self.clock() + REOPEN_INTERVAL
        self.sleep(wait)
        return []

    # Pings

    def ping(self, site, now):
        if not self.socket:
            return self.cannot_measure(site)

        ping = Ping(now)
        if site.address:
            self.last_number += 1
            try:
                ping.sent = self.socket.send(site.address, self.last_number)
                ping.number = self.last_number
                self.in_flight[ping.number] = site, ping
            except OSError as error:
                if error.errno not in NO_WAY_OUT:
                    return self.cannot_measure(site, str(error))
        elif not site.looked_up:
            # The first lookup is still running. If it takes too long, that is a failure too
            if site.silent_since is None:
                site.silent_since = now
            if now - site.silent_since < REPLY_WAIT:
                return

        site.error = None
        site.pings.append(ping)
        if site.silent_since is None:
            site.silent_since = ping.sent

    def cannot_measure(self, site, error=None):
        if error and error != site.error:
            log.error("%s can't be pinged from this container, so it isn't measured: %s", site.name, error)
        site.error = error
        site.down = site.since = site.silent_since = None

    def handle_reply(self, number, received):
        site, ping = self.in_flight.pop(number, (None, None))
        if not site: # A duplicate, or older than anything we keep
            return
        ping.reply_time = max(received - ping.sent, 0)
        site.has_answered = True
        site.silent_since = max(received, site.silent_since or 0) # Replies can arrive out of order
        if site.down is not False:
            if site.down:
                log.info("%s answers pings again after %.0f seconds", site.name, received - site.since)
            site.down, site.since = False, received

    def check_down(self, site, now):
        if not site.down and site.silent_since is not None and now - site.silent_since >= DOWN_AFTER:
            site.down, site.since = True, site.silent_since
            if site.next_lookup is not None: # Its address may have changed
                site.next_lookup = now
            log.warning("%s doesn't answer pings", site.name)

    def forget_old(self, site, now):
        while site.pings and site.pings[0].sent < now - HISTORY:
            self.in_flight.pop(site.pings.popleft().number, None)

    def resume(self, now):
        """Netprobe didn't run for a while. What happened in that time is unknown, and isn't an outage."""
        log.info("Netprobe was paused for %.0f seconds, for example because the computer was asleep", now - self.last_step)
        for site in self.targets:
            undecided = [ping for ping in site.pings if ping.reply_time is None and ping.sent > self.last_step - REPLY_WAIT]
            for ping in undecided:
                site.pings.remove(ping)
                self.in_flight.pop(ping.number, None)
            site.down = site.since = site.silent_since = None
            if site.next_lookup is not None:
                site.next_lookup = now

    # Name lookups

    def look_up_if_due(self, site, now):
        if site.next_lookup is None or site.looking_up or now < site.next_lookup:
            return
        site.looking_up = True

        def work():
            try:
                addresses, error = self.find_addresses(site.name), None
            except Exception as problem: # Also names that Python refuses to look up
                addresses, error = [], problem
            self.lookups.put((site, addresses, error))
        self.start(work)

    def handle_lookup(self, site, addresses, error, now):
        site.looking_up, site.looked_up = False, True
        if not addresses:
            if site.lookup_failing_since is None:
                site.lookup_failing_since = now
                log.warning("The address of %s can't be found: %s%s", site.name, error, f". Still using {site.address}" if site.address else "")
            site.next_lookup = now + LOOKUP_RETRY
            return

        if site.lookup_failing_since is not None:
            log.info("The address of %s is found again", site.name)
            site.lookup_failing_since = None
        if site.address not in addresses:
            site.address = addresses[0]
        elif site.down: # Another of its addresses may work
            site.address = addresses[(addresses.index(site.address) + 1) % len(addresses)]
        site.next_lookup = now + (LOOKUP_RETRY if site.down else LOOKUP_INTERVAL)
