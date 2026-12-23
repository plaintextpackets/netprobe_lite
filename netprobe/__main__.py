"""Starts Netprobe: python -m netprobe"""

import logging
import signal
import threading

from netprobe.dns_servers import DnsTester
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


def describe_dns(report):
    if report.latest is None:
        return f"{report.server.name}: no results yet"
    result = f"{report.latest.latency:.1f} ms" if report.latest.error is None else f"failed, {report.latest.error}"
    return f"{report.server.name}: {result}. {report.failed} of {report.total} lookups failed since the start"


def run(pinger, dns_tester, stop, clock=clock):
    next_log = clock() + LOG_INTERVAL
    try:
        while not stop.is_set():
            pinger.step() # Waits for up to half a second
            dns_tester.step()
            if clock() >= next_log:
                next_log = clock() + LOG_INTERVAL
                for report in pinger.report():
                    log.info(describe(report))
                for report in dns_tester.report():
                    log.info(describe_dns(report))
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
    log.info("Testing DNS servers %s", ", ".join(server.name for server in settings.all_dns_servers))
    run(Pinger(settings.sites), DnsTester(settings.dns_test_site, settings.all_dns_servers), stop)
    log.info("Stopped")


if __name__ == "__main__":
    main()
