"""Serves the results to Prometheus at /metrics.

The names and labels of the v1 metrics must not change, as dashboards and history depend on them.
A metric is left out when there is nothing to report, which shows as a gap.
"""

import logging

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from netprobe.outages import CAUSES
from netprobe.score import health_score, summarize

log = logging.getLogger(__name__)

PORT = 5000 # As in v1
FAILED_LOOKUP = 5000 # Milliseconds, as in v1


class Collector:
    def __init__(self, settings, pinger, dns_tester, web_tester, outages):
        self.settings, self.pinger, self.dns_tester, self.web_tester = settings, pinger, dns_tester, web_tester
        self.outages = outages
        self.was_blocked = False

    def collect(self):
        sites, servers, web = self.pinger.report(), self.dns_tester.report(), self.web_tester.report()
        summary, blocked = summarize(sites, web, self.pinger.clock())
        self.log_blocked(blocked)

        network = GaugeMetricFamily("Network_Stats", "Network statistics for latency and loss from the probe to the destination", labels=["type", "target"])
        for target, result in [*((site.site, site.stats) for site in sites), ("all", summary)]:
            for kind in ("latency", "loss", "jitter"):
                if result and getattr(result, kind) is not None:
                    network.add_metric([kind, target], getattr(result, kind))
        yield network

        for name, targets, text in (
            ("Site_Up", sites, "1 if the site answers pings, 0 after 10 seconds without a reply"),
            ("Address_Up", self.pinger.report_addresses(), "The same for well known addresses, which work without name lookups"),
        ):
            up = GaugeMetricFamily(name, text, labels=["target"])
            for target in targets:
                if target.down is not None:
                    up.add_metric([target.site], 0 if target.down else 1)
            yield up

        router = self.pinger.report_router()
        if router and router.down is not None:
            yield GaugeMetricFamily("Router_Up", "1 if the user's router answers pings, 0 after 10 seconds without a reply", value=0 if router.down else 1)
        if router and router.stats:
            router_stats = GaugeMetricFamily("Router_Stats", "Latency, loss and jitter from the probe to the user's router", labels=["type"])
            for kind in ("latency", "loss", "jitter"):
                if getattr(router.stats, kind) is not None:
                    router_stats.add_metric([kind], getattr(router.stats, kind))
            yield router_stats

        web_up = GaugeMetricFamily("Web_Up", "1 if the last secure connection to the site worked, 0 if it failed", labels=["target"])
        web_time = GaugeMetricFamily("Web_Connection_Time", "Milliseconds to make a secure connection to the site, without the name lookup", labels=["target"])
        for report in web:
            if report.latest:
                web_up.add_metric([report.site], 0 if report.latest.error else 1)
                if report.latest.latency is not None:
                    web_time.add_metric([report.site], report.latest.latency)
        yield web_up
        yield web_time

        if blocked is not None:
            yield GaugeMetricFamily("Ping_Blocked", "1 if there is no score because sites work but don't answer pings", value=int(blocked))

        dns = GaugeMetricFamily("DNS_Stats", "DNS performance statistics for various DNS servers", labels=["server"])
        lookups = CounterMetricFamily("DNS_Lookups", "Lookups at each DNS server since Netprobe started", labels=["server"])
        failures = CounterMetricFamily("DNS_Failures", "Failed lookups at each DNS server since Netprobe started", labels=["server"])
        my_dns_latency = None
        for report in servers:
            name = report.server.name
            lookups.add_metric([name], report.total)
            failures.add_metric([name], report.failed)
            if report.latest:
                latency = FAILED_LOOKUP if report.latest.latency is None else report.latest.latency
                dns.add_metric([name], latency)
                if name == self.settings.my_dns_server.name: # The only one that counts towards the score
                    my_dns_latency = latency
        yield dns
        yield lookups
        yield failures

        status, _, _ = self.outages.report()
        if status:
            yield GaugeMetricFamily("Internet_Up", "0 during an outage, whatever its cause, and 1 otherwise", value=0 if status.cause else 1)
            cause = GaugeMetricFamily("Outage_Cause", "1 for the likely cause of the outage that is going on", labels=["cause"])
            for name in CAUSES:
                cause.add_metric([name], int(name == status.cause))
            yield cause

        if summary:
            health = GaugeMetricFamily("Health_Stats", "Overall internet health function")
            health.add_metric([], health_score(summary, my_dns_latency, self.settings.weights, self.settings.thresholds))
            yield health

    def log_blocked(self, blocked):
        if blocked and not self.was_blocked:
            log.warning("Ping seems to be blocked: the sites don't answer pings, but secure connections to them work. There is no score until pings work")
        elif self.was_blocked and blocked is False:
            log.info("There is a score again")
        if blocked is not None:
            self.was_blocked = blocked
