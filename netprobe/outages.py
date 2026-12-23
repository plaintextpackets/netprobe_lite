"""Notices outages, works out the likely cause and keeps a list of them.

There is an outage when half or more of the sites are down, the same rule as for the score, or when
the user's DNS server stops working. The causes, with the most serious first:

- home: nothing can be reached, not even the user's router
- connection: nothing on the internet can be reached, and it isn't known whether the router can be
- provider: the router can be reached, but nothing on the internet
- dns: the connection works, but names can't be looked up
- sites: half or more of the sites are down, but something else can be reached

Home or provider is decided when the connection is lost. Many people restart their router during an
outage of their provider, which doesn't make it a problem at home.

Time in which Netprobe couldn't measure, for example because it wasn't running, is kept as
unknown. An outage that such a time interrupts ends there, as nobody knows how it went on.

The list has normal dates and times, but a computer without a battery clock, such as a Raspberry
Pi, has the wrong time after a power cut until the internet is back. So until the connection has
worked for a while, a change of the clock also corrects what was noted since the start.
"""

import logging
import math
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from netprobe.icmp import clock
from netprobe.report import add_up
from netprobe.speed_test import may_be_load

log = logging.getLogger(__name__)

CAUSES = { # The most serious first
    "home": "not even the router can be reached, so it's probably the router or the home network",
    "connection": "nothing on the internet can be reached",
    "provider": "the router can be reached, but nothing on the internet, so it's probably the provider",
    "dns": "name lookups fail, although the connection works",
    "sites": "most of the sites can't be reached, although the connection works",
}
SERIOUSNESS = list(CAUSES)
CONNECTION_LOST = ("home", "connection", "provider")

# All in seconds
STEP = 0.5
LOG_AFTER = 3 # Until then the cause may still change, as sites and addresses don't go down at the same moment
SAVE_INTERVAL = 60 # How exactly the end is known if the power fails
MIN_UNKNOWN = 60 # Shorter times aren't worth keeping
CLOCK_JUMP = 2
CLOCK_SETTLED = 10 * 60 # The connection has worked this long, so the clock must be right by now
KEEP = 400 * 24 * 60 * 60 # A little longer than Prometheus does
MAX_ENTRIES = 5000

DNS_FAILURES = 2 # In a row

OUTAGES_FILE, LAST_SEEN_FILE = "outages.json", "last_seen.json"


@dataclass(frozen=True)
class Status:
    cause: str | None # None when all is well
    since: float | None = None # As given by icmp.clock()


@dataclass
class Period: # Times are seconds since 1970
    start: float
    end: float | None = None # None while it lasts


@dataclass
class Outage(Period):
    cause: str = "connection"
    start_known: bool = True # False if it was already there when Netprobe started measuring
    end_known: bool = True # False if Netprobe stopped measuring before it was over


def down_since(site, connections):
    """When the site went down, or None if it isn't, or only blocks ping."""
    if not site.down:
        return None
    during = [connection for connection in connections if connection.time >= site.since]
    works = [index for index, connection in enumerate(during) if connection.error is None]
    if not works:
        return site.since
    after = during[works[-1] + 1:]
    return after[0].time if after else None


def find_status(sites, connections, addresses, router, dns, ignore_dns_before=-math.inf):
    """What is going on now, or None if that isn't known.

    `router` is None if the user hasn't entered its address. `dns` is the report on the user's own server. `connections` has the web connections by site.
    """
    since = {site.site: down_since(site, connections.get(site.site, ())) for site in sites}
    down = [site for site in sites if since[site.site] is not None]
    unknown = [site for site in sites if site.down is None]

    if 2 * len(down) >= len(sites):
        start = sorted(since[site.site] for site in down)[math.ceil(len(sites) / 2) - 1] # When it became half
        if len(down) + len(unknown) == len(sites) and not any(address.down is False for address in addresses):
            if not router or router.down is None or not router.has_answered: # Some routers never answer pings
                return Status("connection", start)
            return Status("home" if router.down else "provider", start)
        without_address = [site for site in down if site.address is None]
        return Status("dns" if 2 * len(without_address) >= len(down) else "sites", start)
    if 2 * (len(down) + len(unknown)) >= len(sites):
        return None

    if dns.failed < dns.total: # If it never worked, the setting is more likely wrong
        failures = []
        for lookup in reversed(dns.lookups):
            if lookup.error is None or lookup.time < ignore_dns_before:
                break
            failures.append(lookup)
        if dns.latest and len(failures) >= DNS_FAILURES:
            return Status("dns", failures[-1].time)
    return Status(None)


def long_enough(unknown):
    return [period for period in unknown if period.end - period.start >= MIN_UNKNOWN]


class OutageWatcher:
    """Call step() over and over from one thread. It never waits. report() can be called from any thread."""

    def __init__(self, pinger, dns_tester, web_tester, my_dns_server, storage, clock=clock, wall_time=time.time, report_loads=tuple):
        self.report_loads = report_loads # When speed tests were running
        self.pinger, self.dns_tester, self.web_tester, self.my_dns_server = pinger, dns_tester, web_tester, my_dns_server
        self.storage, self.clock, self.wall_time = storage, clock, wall_time
        self.lock = threading.Lock()
        self.outages, self.unknown, self.measured = storage.load(OUTAGES_FILE, read_lists) or ([], [], None)
        # `measured` starts when Netprobe first measured anything, and has no end
        self.known_until = storage.load(LAST_SEEN_FILE, lambda content: from_text(content["last_seen"]))
        self.to_correct = [] # What was noted with a clock that may be wrong: (entry, names of its times)
        for outage in self.outages:
            if outage.end is None: # Netprobe stopped during it
                outage.end, outage.end_known = max(outage.start, self.known_until or 0), False

        now = clock()
        self.offset = wall_time() - now
        self.next_step = self.next_save = now
        self.known_this_run = False # Whether known_until is from this run
        self.status = None
        self.current = None # The outage that is going on
        self.opened = self.logged = self.lost = None
        self.router_checked = False
        self.was_up = False
        self.up_since = None
        self.clock_settled = False
        self.connection_bad_until = -math.inf

    def step(self):
        now = self.clock()
        if now < self.next_step:
            return
        self.next_step = now + STEP
        sites = self.pinger.report(with_pings=False)
        connections = {report.site: report.connections for report in self.web_tester.report()}
        dns = next(report for report in self.dns_tester.report() if report.server == self.my_dns_server)
        router = self.pinger.report_router(with_pings=False)
        loads = self.report_loads()
        ignore_dns_before = max([self.connection_bad_until, *(load.end for load in loads if load.end is not None)])
        status = find_status(sites, connections, self.pinger.report_addresses(with_pings=False), router, dns, ignore_dns_before)
        if status and status.cause and not self.current and may_be_load(loads, status.since, now):
            status = Status(None) # If it's real, it is noted a little later, with the right start
        self.check_router(router, status)
        with self.lock:
            self.update(status, now)

    def check_router(self, router, status):
        if self.router_checked or not router or not status or status.cause or router.down is None:
            return
        self.router_checked = True
        if router.down and not router.has_answered:
            log.warning(
                "The internet works, but the router at %s doesn't answer pings. Check its address in the settings. "
                "Without an answer, problems at home can't be told from problems at the provider", router.site,
            )

    def update(self, status, now):
        jumped = self.follow_clock(now)
        self.status = status
        time_now = now + self.offset
        if status is None:
            self.interrupt()
            self.up_since = None
            return

        begin = min(time_now, status.since + self.offset) if status.cause and not jumped else time_now
        if self.known_until is not None and (begin - self.known_until >= MIN_UNKNOWN or not self.known_this_run):
            # The time since the last run is always noted, as it can turn out longer once the clock is right
            self.interrupt()
            self.note(self.unknown, Period(self.known_until, begin), ("start", "end") if self.known_this_run else ("end",))
        self.known_until, self.known_this_run = time_now, True
        if self.measured is None:
            self.measured = Period(begin)
            self.note_time(self.measured, ("start",))

        if status.cause:
            self.up_since = None
            if status.cause != "dns":
                self.connection_bad_until = now # Lookups that failed until now aren't the fault of the DNS server
            if not self.current:
                self.current = Outage(begin, cause=status.cause, start_known=self.was_up)
                self.opened, self.logged, self.lost = now, None, None
                self.note(self.outages, self.current, ("start", "end"))
            elif self.is_better_cause(status.cause, now):
                self.current.cause, self.current.start = status.cause, min(self.current.start, begin)
                self.changed()
            if self.lost is None and status.cause in CONNECTION_LOST:
                self.lost = now
            self.status = replace(status, cause=self.current.cause)
            if now - self.opened >= LOG_AFTER and self.logged != self.current.cause:
                self.logged = self.current.cause
                log.warning("Outage since %s: %s", datetime.fromtimestamp(self.current.start).strftime("%H:%M:%S"), CAUSES[self.current.cause])
        else:
            if self.current:
                self.current.end = max(time_now, self.current.start)
                log.warning("The outage is over after %.0f seconds. The likely cause: %s", self.current.end - self.current.start, CAUSES[self.current.cause])
                self.current = None
                self.changed()
            self.was_up = True
            self.up_since = now if self.up_since is None else self.up_since
            self.clock_settled = self.clock_settled or now - self.up_since >= CLOCK_SETTLED

        if now >= self.next_save:
            self.save_last_seen(now)

    def is_better_cause(self, cause, now):
        if cause in CONNECTION_LOST and self.lost is not None and now - self.lost >= LOG_AFTER:
            return False # Decided. The router may have been restarted since
        return SERIOUSNESS.index(cause) < SERIOUSNESS.index(self.current.cause)

    def interrupt(self):
        """Nothing is known from here on."""
        self.was_up = False
        if self.current:
            self.current.end, self.current.end_known = max(self.known_until, self.current.start), False
            self.current = None
            self.changed()

    def follow_clock(self, now):
        """Returns whether the clock jumped although it was right, which means that the whole system stood still."""
        offset = self.wall_time() - now
        moved = offset - self.offset
        if abs(moved) < CLOCK_JUMP:
            return False
        self.offset = offset
        if self.clock_settled: # The clock was right before. Any gap is noticed as unknown time
            return True
        for entry, names in self.to_correct:
            for name in names:
                if getattr(entry, name) is not None:
                    setattr(entry, name, getattr(entry, name) + moved)
        if self.known_this_run:
            self.known_until += moved
        self.changed()
        return False

    def note(self, entries, entry, times):
        entries.append(entry)
        self.note_time(entry, times)

    def note_time(self, entry, times):
        if not self.clock_settled:
            self.to_correct.append((entry, times))
        self.changed()

    def changed(self):
        oldest = self.clock() + self.offset - KEEP
        for entries in (self.outages, self.unknown):
            entries[:] = [entry for entry in entries if entry.end is None or entry.end > oldest][-MAX_ENTRIES:]
        self.storage.save(OUTAGES_FILE, write_lists(self.outages, long_enough(self.unknown), self.measured))
        self.save_last_seen(self.clock())

    def save_last_seen(self, now):
        self.next_save = now + SAVE_INTERVAL
        if self.known_until is not None:
            self.storage.save(LAST_SEEN_FILE, {"last_seen": to_text(self.known_until)})

    def report(self):
        """The current status, or None if it isn't known, and all outages and unknown times, oldest first."""
        with self.lock:
            return self.status, tuple(replace(outage) for outage in self.outages), tuple(replace(period) for period in long_enough(self.unknown))

    def add_up(self):
        """What the report shows, see report.py."""
        with self.lock:
            return add_up(CAUSES, self.outages, long_enough(self.unknown), self.measured and self.measured.start, self.known_until)

    def close(self):
        with self.lock:
            self.save_last_seen(self.clock())
        self.storage.close()


# The file. Times are written as text, so that people can read them


def to_text(seconds):
    return None if seconds is None else datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def from_text(text):
    return None if text is None else datetime.fromisoformat(text).timestamp()


def write_lists(outages, unknown, measured):
    return {
        "version": 1,
        "measured_since": to_text(measured and measured.start),
        "outages": [{**vars(outage), "start": to_text(outage.start), "end": to_text(outage.end)} for outage in outages],
        "unknown": [{"start": to_text(period.start), "end": to_text(period.end)} for period in unknown],
    }


def read_lists(content):
    if content["version"] != 1:
        raise ValueError(f"version {content['version']} isn't known")
    outages = []
    for entry in content["outages"]:
        if entry["cause"] not in CAUSES:
            raise ValueError(f"cause {entry['cause']} isn't known")
        outages.append(Outage(from_text(entry["start"]), from_text(entry["end"]), entry["cause"], bool(entry["start_known"]), bool(entry["end_known"])))
    unknown = [Period(from_text(entry["start"]), from_text(entry["end"])) for entry in content["unknown"]]
    since = from_text(content.get("measured_since"))
    return outages, unknown, since and Period(since)
