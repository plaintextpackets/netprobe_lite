"""Measures download and upload speed now and then with LibreSpeed's own program.

A test fills the whole connection, so for a while pings are slow or lost and name lookups fail. That
says nothing about the connection, so:

- The score uses the results from before and after a test
- Trouble that starts during a test only counts as an outage if it goes on for longer than a test can cause
- No test starts during an outage

The program runs as a separate process with a time limit and the lowest priority. It only reports a result
to us: LibreSpeed's own collection of results is off unless it is asked for. Its output contains the user's
public address, which must never be logged or kept.
"""

import json
import logging
import math
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from netprobe.icmp import clock
from netprobe.jobs import start_thread
from netprobe.ping import PAUSE

log = logging.getLogger(__name__)

TOOL = "/opt/librespeed/librespeed-cli" # Also in Dockerfile
FILE = "speed_test.json"

# All in seconds
DURATION = 10 # Of the download, and again of the upload
TIMEOUT = 120 # For everything, including the choice of a server
QUIET_BEFORE = 120 # The connection must have worked for this long, so that the score has normal pings to use during a test
SETTLE = 5 # After a test, until lost replies and failed lookups are behind us
LONGEST_LOAD = 30 # More than the download and upload together. Longer trouble isn't caused by a test
KEEP = 10 * 60 # Longer than any ping or lookup is kept


class Failed(Exception):
    """The message completes the sentence "The speed test failed: "."""


@dataclass(frozen=True)
class Load:
    """When a test was running, as given by icmp.clock()."""
    start: float
    end: float | None = None # None while it lasts


@dataclass(frozen=True)
class Result:
    time: float # Seconds since 1970
    download: float | None = None # Bits per second, as in v1. None if the test failed
    upload: float | None = None

    @property
    def failed(self):
        return self.download is None


def under_load(loads, time):
    return any(load.start <= time and (load.end is None or time <= load.end + SETTLE) for load in loads)


def may_be_load(loads, since, now):
    """Whether trouble that began at `since` and still goes on may only be caused by a speed test."""
    return now - since < LONGEST_LOAD and under_load(loads, since) and under_load(loads, now)


def in_virtual_machine(file=Path("/proc/version")):
    """Whether this is Docker Desktop, or Docker inside WSL. Docker Desktop's own network can be slower than the connection."""
    try:
        return any(name in file.read_text().lower() for name in ("microsoft", "linuxkit"))
    except OSError:
        return False


def printable(text):
    return "".join(character for character in str(text) if character.isprintable())[:200]


def measure(tool=TOOL, options=(), timeout=TIMEOUT):
    """Returns the speeds in bits per second, the server and the bytes used. Raises Failed."""
    command = ["nice", "-n", "19", tool, "--json", "--secure", "--no-icmp", "--duration", str(DURATION), *options]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise Failed(f"it took more than {timeout} seconds") from None
    except OSError as error:
        raise Failed(f"it can't be started: {error.strerror}") from None
    if done.returncode:
        lines = done.stderr.decode(errors="replace").strip().splitlines()
        raise Failed(printable(lines[-1].removeprefix("Terminated due to error: ")) if lines else f"it stopped with code {done.returncode}")
    try:
        [result] = json.loads(done.stdout)
        download, upload = float(result["download"]) * 1e6, float(result["upload"]) * 1e6
        server, used = printable(result["server"]["name"]), int(result["bytes_received"]) + int(result["bytes_sent"])
    except (ValueError, KeyError, TypeError):
        raise Failed("its result can't be understood") from None # Without the result, which has the user's address
    if not (0 < download < math.inf and 0 < upload < math.inf):
        raise Failed(f"nothing could be downloaded from or uploaded to {server}")
    return download, upload, server, used


def read_result(content):
    if content["version"] != 1:
        raise ValueError(f"version {content['version']} isn't known")
    speeds = [content[name] if content[name] is None else float(content[name]) for name in ("download", "upload")]
    return Result(float(content["time"]), *speeds)


class SpeedTester:
    """Call step() over and over from one thread. It never waits. The rest can be called from any thread."""

    def __init__(self, settings, storage, measure=measure, start=start_thread, clock=clock, wall_time=time.time):
        self.settings, self.storage, self.measure, self.start = settings, storage, measure, start
        self.clock, self.wall_time = clock, wall_time
        self.lock = threading.Lock()
        self.results = queue.SimpleQueue()
        self.latest = None
        self.total = self.failed = 0
        self.loads = ()
        self.running = self.spoiled = False
        self.last_step = now = clock()
        self.next_run = now + QUIET_BEFORE
        if settings.enabled:
            self.latest = storage.load(FILE, read_result)
            if self.latest: # Limited, as the clock may be wrong
                due = now + self.latest.time + settings.interval_seconds - wall_time()
                self.next_run = min(max(due, self.next_run), now + settings.interval_seconds)
            log.info("The speed test is on and runs every %.3g hours. Each test uses about 1.25 MB for every Mbps of download speed, and the same for upload", settings.interval_seconds / 3600)
            if in_virtual_machine():
                log.warning("Docker Desktop can limit the speed that Netprobe measures, sometimes to a fraction of the real one. Compare the first result with a speed test in your browser")

    def step(self, status):
        """`status` is the OutageWatcher's, None if it isn't known."""
        if not self.settings.enabled:
            return
        now = self.clock()
        with self.lock:
            paused = now - self.last_step > PAUSE
            if paused: # The computer slept, so a test that is running measured nonsense
                self.spoiled = self.running
            self.last_step = now
            while not self.results.empty():
                self.finish(self.results.get(), now)
            self.loads = tuple(load for load in self.loads if load.end is None or load.end > now - KEEP)
            if paused or not status or status.cause not in (None, "dns"): # Without a DNS server, pings still work
                self.next_run = max(self.next_run, now + QUIET_BEFORE)
            if not self.running and now >= self.next_run and not status.cause:
                self.running, self.spoiled = True, False
                self.next_run = now + self.settings.interval_seconds
                self.loads += (Load(now),)
                self.start(self.work)

    def work(self): # In its own thread
        try:
            self.results.put(self.measure())
        except Failed as error:
            self.results.put(error)
        except Exception as error: # Otherwise it would count as running forever
            log.exception("The speed test went wrong")
            self.results.put(error)

    def finish(self, result, now):
        self.running = False
        self.loads = (*self.loads[:-1], replace(self.loads[-1], end=now))
        if self.spoiled:
            log.info("The speed test is ignored, as the computer was asleep during it")
            return
        self.total += 1
        if isinstance(result, Exception):
            self.failed += 1
            self.latest = Result(self.wall_time())
            log.warning("The speed test failed: %s", result)
        else:
            download, upload, server, used = result
            self.latest = Result(self.wall_time(), download, upload)
            log.info("Speed test: %.0f Mbps down, %.0f Mbps up, with %s. It used %.0f MB", download / 1e6, upload / 1e6, server, used / 1e6)
        self.storage.save(FILE, {"version": 1, **vars(self.latest)})

    def report(self):
        """The latest result or None, whether a test is running, and how many ran and failed since Netprobe started."""
        with self.lock:
            return self.latest, self.running, self.total, self.failed

    def report_loads(self):
        with self.lock:
            return self.loads
