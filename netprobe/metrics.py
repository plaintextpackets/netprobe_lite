"""Serves the results to Prometheus at /metrics.

The names and labels of the v1 metrics must not change, as dashboards and history depend on them.
A metric is left out when there is nothing to report, which shows as a gap.
"""

import logging
import time

from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from netprobe.outages import CAUSES, to_text
from netprobe.ratings import rate_activities, rate_areas, rate_connection
from netprobe.report import DAYS
from netprobe.score import health_score, summarize
from netprobe.speed_test import may_be_load, under_load

log = logging.getLogger(__name__)

PORT = 5000 # As in v1
FAILED_LOOKUP = 5000 # Milliseconds, as in v1
LISTED_OUTAGES = 50 # The latest ones


class Collector:
    def __init__(self, settings, pinger, dns_tester, web_tester, outages, speed_tester, wall_time=time.time):
        self.settings, self.pinger, self.dns_tester, self.web_tester = settings, pinger, dns_tester, web_tester
        self.outages, self.speed_tester, self.wall_time = outages, speed_tester, wall_time
        self.was_blocked = False

    def collect(self):
        sites, servers, web = self.pinger.report(), self.dns_tester.report(), self.web_tester.report()
        now, loads = self.pinger.clock(), self.speed_tester.report_loads()
        summary, blocked = summarize(sites, web, now, loads)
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
                    quiet = [lookup for lookup in report.lookups if not under_load(loads, lookup.time)] if loads else []
                    my_dns_latency = latency if not quiet else FAILED_LOOKUP if quiet[-1].latency is None else quiet[-1].latency
        yield dns
        yield lookups
        yield failures

        status, outages, _ = self.outages.report()
        if status:
            yield GaugeMetricFamily("Internet_Up", "0 during an outage, whatever its cause, and 1 otherwise", value=0 if status.cause else 1)
            cause = GaugeMetricFamily("Outage_Cause", "1 for the likely cause of the outage that is going on", labels=["cause"])
            for name in CAUSES:
                cause.add_metric([name], int(name == status.cause))
            yield cause

        length = GaugeMetricFamily("Outage_Length", "Seconds that each of the latest outages lasted. The state is now, over or uncertain", labels=["start", "cause", "state"])
        for outage in outages[-LISTED_OUTAGES:]:
            state = "now" if outage.end is None else "over" if outage.start_known and outage.end_known else "uncertain"
            end = self.wall_time() if outage.end is None else outage.end
            length.add_metric([to_text(outage.start), outage.cause, state], max(0, end - outage.start))
        yield length

        added_up = self.outages.add_up()
        if added_up:
            measured, totals = added_up
            yield GaugeMetricFamily("Report_Measured_Time", f"Seconds that Netprobe could measure in the last {DAYS} days", value=measured)
            for name, value, text in (
                ("Report_Outages", "count", "Number of outages"),
                ("Report_Time_Down", "down", "Seconds without internet"),
                ("Report_Longest_Outage", "longest", "Seconds that the longest outage lasted"),
            ):
                family = GaugeMetricFamily(name, f"{text} in the last {DAYS} days, by likely cause", labels=["cause"])
                for cause, total in totals.items():
                    family.add_metric([cause], getattr(total, value))
                yield family

        score = None
        if summary:
            score = health_score(summary, my_dns_latency, self.settings.weights, self.settings.thresholds)
            health = GaugeMetricFamily("Health_Stats", "Overall internet health function")
            health.add_metric([], score)
            yield health

        connection = rate_connection(status, summary, blocked, score)
        if connection is not None:
            yield GaugeMetricFamily("Connection_Status", "0 is down, 1 is poor, 2 is good, 3 is working but not measured as ping is blocked", value=connection)
        connected = {report.site for report in web if report.latest and not report.latest.error}
        down = [site.down and site.site not in connected and not may_be_load(loads, site.since, now) for site in sites]
        areas = GaugeMetricFamily("Area_Status", "Where a problem is: 0 is a problem, 1 is slow, 2 is fine, 3 is unknown, 4 is not set up", labels=["area"])
        for name, value in rate_areas(status, connection, router, my_dns_latency, down, summary, self.settings).items():
            areas.add_metric([name], value)
        yield areas
        activities = GaugeMetricFamily("Activity_Rating", "What the connection is good enough for, as an estimate: 0 is poor, 1 is fair, 2 is good", labels=["activity"])
        for name, value in rate_activities(connection, summary).items():
            activities.add_metric([name], value)
        yield activities

        if self.settings.speed_test.enabled:
            yield from self.collect_speed()

    def collect_speed(self):
        latest, running, total, failed = self.speed_tester.report()
        yield GaugeMetricFamily("Speed_Test_Running", "1 while a speed test runs, which slows down pings and lookups", value=int(running))
        yield CounterMetricFamily("Speed_Tests", "Speed tests since Netprobe started", value=total)
        yield CounterMetricFamily("Speed_Test_Failures", "Failed speed tests since Netprobe started", value=failed)
        if not latest:
            return
        yield GaugeMetricFamily("Speed_Test_Time", "When the latest speed test ended, in seconds since 1970", value=latest.time)
        yield GaugeMetricFamily("Speed_Test_Success", "1 if the latest speed test worked, 0 if it failed", value=int(not latest.failed))
        if not latest.failed:
            speed = GaugeMetricFamily("Speed_Stats", "Result of the latest speed test in bits per second", labels=["direction"])
            for direction in ("download", "upload"):
                speed.add_metric([direction], getattr(latest, direction))
            yield speed

    def log_blocked(self, blocked):
        if blocked and not self.was_blocked:
            log.warning("Ping seems to be blocked: the sites don't answer pings, but secure connections to them work. There is no score until pings work")
        elif self.was_blocked and blocked is False:
            log.info("There is a score again")
        if blocked is not None:
            self.was_blocked = blocked
