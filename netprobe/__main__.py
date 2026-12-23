"""Starts Netprobe: python -m netprobe [folder with the settings]"""

import logging
import signal
import sys
import threading

from prometheus_client import REGISTRY, start_http_server

from netprobe.dns_servers import DnsTester
from netprobe.metrics import PORT, Collector
from netprobe.outages import OutageWatcher
from netprobe.ping import ADDRESSES, Pinger
from netprobe.settings import load_or_stop
from netprobe.speed_test import SpeedTester
from netprobe.stack import set_ready, write_files
from netprobe.storage import Storage
from netprobe.web import WebTester

log = logging.getLogger("netprobe")


def run(pinger, dns_tester, web_tester, outages, speed_tester, stop):
    try:
        while not stop.is_set():
            pinger.step() # Waits for up to half a second
            dns_tester.step()
            web_tester.step()
            outages.step()
            speed_tester.step(outages.status)
    finally:
        outages.close()
        pinger.close()


def serve(settings, pinger, dns_tester, web_tester, outages, speed_tester):
    REGISTRY.register(Collector(settings, pinger, dns_tester, web_tester, outages, speed_tester))
    try:
        start_http_server(PORT)
    except OSError as error:
        sys.exit(f"Netprobe can't start, because port {PORT} can't be opened: {error}")
    log.info("Serving the results on port %s at /metrics", PORT)


def main(folder="."):
    set_ready(False) # Left from before a restart
    settings = load_or_stop(folder)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log.info("Using the settings from %s", settings.source)
    for note in settings.notes:
        log.warning(note)

    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    log.info("Pinging %s", ", ".join(settings.sites))
    log.info("Testing DNS servers %s", ", ".join(server.name for server in settings.all_dns_servers))
    pinger = Pinger(settings.sites, ADDRESSES, settings.router)
    dns_tester = DnsTester(settings.dns_test_site, settings.all_dns_servers)
    web_tester = WebTester(pinger.sites)
    storage = Storage()
    speed_tester = SpeedTester(settings.speed_test, storage)
    outages = OutageWatcher(pinger, dns_tester, web_tester, settings.my_dns_server, storage, report_loads=speed_tester.report_loads)
    serve(settings, pinger, dns_tester, web_tester, outages, speed_tester)
    set_ready(write_files())
    run(pinger, dns_tester, web_tester, outages, speed_tester, stop)
    log.info("Stopped")


if __name__ == "__main__":
    main(*sys.argv[1:2])
