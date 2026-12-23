"""Starts Netprobe: python -m netprobe"""

import logging
import signal
import sys
import threading

from prometheus_client import REGISTRY, start_http_server

from netprobe.dns_servers import DnsTester
from netprobe.metrics import PORT, Collector
from netprobe.ping import Pinger
from netprobe.settings import load_or_stop

log = logging.getLogger("netprobe")


def run(pinger, dns_tester, stop):
    try:
        while not stop.is_set():
            pinger.step() # Waits for up to half a second
            dns_tester.step()
    finally:
        pinger.close()


def serve(settings, pinger, dns_tester):
    REGISTRY.register(Collector(settings, pinger, dns_tester))
    try:
        start_http_server(PORT)
    except OSError as error:
        sys.exit(f"Netprobe can't start, because port {PORT} can't be opened: {error}")
    log.info("Serving the results on port %s at /metrics", PORT)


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
    pinger, dns_tester = Pinger(settings.sites), DnsTester(settings.dns_test_site, settings.all_dns_servers)
    serve(settings, pinger, dns_tester)
    run(pinger, dns_tester, stop)
    log.info("Stopped")


if __name__ == "__main__":
    main()
