"""Serves the results to Prometheus at /metrics.

The names and labels of the v1 metrics must not change, as dashboards and history depend on them.
A metric is left out when there is nothing to report, which shows as a gap.
"""

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from netprobe.score import health_score, summarize

PORT = 5000 # As in v1
FAILED_LOOKUP = 5000 # Milliseconds, as in v1


class Collector:
    def __init__(self, settings, pinger, dns_tester):
        self.settings, self.pinger, self.dns_tester = settings, pinger, dns_tester

    def collect(self):
        sites, servers = self.pinger.report(), self.dns_tester.report()
        summary = summarize(sites, self.pinger.clock())

        network = GaugeMetricFamily("Network_Stats", "Network statistics for latency and loss from the probe to the destination", labels=["type", "target"])
        for target, result in [*((site.site, site.stats) for site in sites), ("all", summary)]:
            for kind in ("latency", "loss", "jitter"):
                if result and getattr(result, kind) is not None:
                    network.add_metric([kind, target], getattr(result, kind))
        yield network

        up = GaugeMetricFamily("Site_Up", "1 if the site answers pings, 0 after 10 seconds without a reply", labels=["target"])
        for site in sites:
            if site.down is not None:
                up.add_metric([site.site], 0 if site.down else 1)
        yield up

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

        if summary:
            health = GaugeMetricFamily("Health_Stats", "Overall internet health function")
            health.add_metric([], health_score(summary, my_dns_latency, self.settings.weights, self.settings.thresholds))
            yield health
