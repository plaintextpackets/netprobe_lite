"""Starts Netprobe: python -m netprobe"""

import logging
import signal
import threading

from netprobe.icmp import clock
from netprobe.ping import Pinger
from netprobe.settings import load_or_stop

LOG_INTERVAL = 60 # Seconds. Nothing else shows the results yet
STATES = {None: "unknown", False: "up", True: "down"}

log = logging.getLogger("netprobe")


def describe(report):
    text = f"{report.site}: {STATES[report.down]}"
    if report.stats is None:
        return f"{text}, no results yet"
    text += f", loss {report.stats.loss:.1f}%"
    if report.stats.latency is not None:
        text += f", latency {report.stats.latency:.1f} ms, jitter {report.stats.jitter:.1f} ms"
    return text


def run(pinger, stop, clock=clock):
    next_log = clock() + LOG_INTERVAL
    try:
        while not stop.is_set():
            pinger.step()
            if clock() >= next_log:
                next_log = clock() + LOG_INTERVAL
                for report in pinger.report():
                    log.info(describe(report))
    finally:
        pinger.close()


def main():
    settings = load_or_stop()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Using the settings from %s", settings.source)
    for note in settings.notes:
        log.warning(note)

    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    log.info("Pinging %s", ", ".join(settings.sites))
    run(Pinger(settings.sites), stop)
    log.info("Stopped")


if __name__ == "__main__":
    main()
