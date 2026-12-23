import random
from dataclasses import replace

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from netprobe.dns_servers import Lookup, ServerReport
from netprobe.metrics import Collector
from netprobe.outages import Outage, Status
from netprobe.ping import DOWN_AFTER, Ping, SiteReport, calculate_stats
from netprobe.report import Totals
from netprobe.settings import DEFAULTS, SpeedTest
from netprobe.speed_test import Load, Result
from netprobe.web import Connection, WebReport
from tests.v1_metrics import netprobe_metrics

NOW = 10_000.0
MINUTE = 65 # Seconds ago at which the current results start


def site(name, reply=0.02, silent=(), down=None, start=300):
    """A site that was pinged every second. `silent` has periods without replies, in seconds ago: (from, to)."""
    pings = []
    for ago in range(start, 0, -1):
        lost = any(begin >= ago > end for begin, end in silent)
        pings.append(Ping(NOW - ago + 0.5, reply_time=None if lost or ago <= 0 else reply(ago) if callable(reply) else reply))
    if down is None:
        down = any(end == 0 and begin >= DOWN_AFTER for begin, end in silent)
    return SiteReport(name, calculate_stats(pings, NOW), down, 0, "10.0.0.1", None, tuple(pings))


def dns(latency=20, my_latency=20):
    servers = DEFAULTS.all_dns_servers
    return [
        ServerReport(server, Lookup(0, my_latency if server == DEFAULTS.my_dns_server else latency), 6, 1, None, ())
        for server in servers
    ]


class Fake:
    def __init__(self, reports, router=None, added_up=None):
        self.report = lambda: reports
        self.add_up = lambda: added_up
        self.report_addresses = lambda: [site("1.1.1.1")]
        self.report_router = lambda: router
        self.clock = lambda: NOW


class FakeSpeedTester:
    def __init__(self, *loads, report=(None, False, 0, 0)):
        self.report_loads, self.report = lambda: loads, lambda: report


NO_OUTAGE = Fake((Status(None), (), ()))
REPORT_METRICS = {"Report_Measured_Time", "Report_Outages", "Report_Time_Down", "Report_Longest_Outage"}


def families(sites, servers=None, web=(), outages=NO_OUTAGE, speed_tester=FakeSpeedTester(), settings=DEFAULTS):
    return list(Collector(settings, Fake(sites), Fake(dns() if servers is None else servers), Fake(web), outages, speed_tester).collect())


def collect(sites, servers=None, web=(), **options):
    return {(sample.name, *sample.labels.values()): sample.value for family in families(sites, servers, web, **options) for sample in family.samples}


def score(sites, web=()):
    return collect(sites, web=web)["Health_Stats",]


def web(name, *results):
    """Web connections to a site: (seconds ago, whether it worked)."""
    connections = tuple(Connection(NOW - ago, 50 if works else None, None if works else "timed out") for ago, works in results)
    return WebReport(name, connections[-1] if connections else None, connections)


WORKS = [(ago, True) for ago in range(295, 0, -10)]
FAILS = [(ago, False) for ago in range(295, 0, -10)]


HEALTHY = [site(name) for name in "abcde"]


# The same as v1


def v1(sites, servers):
    """What v1 reports for the same results."""
    return list(netprobe_metrics({
        "stats": [{"site": s.site, "loss": s.stats.loss, "latency": s.stats.latency, "jitter": s.stats.jitter} for s in sites if s.stats],
        "dns_stats": [{"nameserver": s.server.name, "latency": 5000 if s.latest.latency is None else s.latest.latency} for s in servers],
    }))


@pytest.mark.parametrize("seed", range(30))
def test_same_numbers_as_v1(seed):
    pick = random.Random(seed)
    sites = []
    for name in "abcdefg"[:pick.randint(1, 7)]:
        if pick.random() < 0.3:
            sites.append(site(name, silent=[(300, 0)]))
            continue
        loss = pick.choice([0, 0, 0.02, 0.2])
        delays = {ago: None if pick.random() < loss else pick.uniform(0.001, 0.15) for ago in range(1, 301)}
        sites.append(site(name, reply=delays.get))
    servers = dns(latency=pick.uniform(1, 200), my_latency=pick.choice([None, 5, 60, 400]))
    ours = collect(sites, servers)
    for family in v1(sites, servers):
        for sample in family.samples:
            assert ours.pop((sample.name, *sample.labels.values())) == pytest.approx(sample.value, abs=1e-5)
    assert {name for name, *_ in ours} <= {"Site_Up", "Address_Up", "Ping_Blocked", "Internet_Up", "Outage_Cause", "DNS_Lookups_total", "DNS_Failures_total", "Connection_Status", "Area_Status", "Activity_Rating"}


def test_same_names_types_and_labels_as_v1():
    def shape(found):
        return {(family.name, family.type, *(tuple(sample.labels) for sample in family.samples[:1])) for family in found}
    assert shape(v1(HEALTHY, dns())) == {
        ("Network_Stats", "gauge", ("type", "target")), ("DNS_Stats", "gauge", ("server",)), ("Health_Stats", "gauge", ()),
    }
    assert shape(v1(HEALTHY, dns())) <= shape(families(HEALTHY))


# Sites that go down or come back


@pytest.mark.parametrize("silent", [
    *[(ago, 0) for ago in (1, 5, 6, 7, 9, 10, 11, 14, 15, 16, 30, 60, 66, 200)], # Going down
    *[(ago + 40, ago) for ago in (1, 2, 5, 6, 20, 50, 64)], # Back again
    (20, 10), # Just long enough to be down
])
@pytest.mark.parametrize("count", [1, 2])
def test_minority_that_fails_never_dents_the_score(silent, count):
    sites = HEALTHY[count:] + [site(name, silent=[silent]) for name in "xy"[:count]]
    metrics = collect(sites)
    assert metrics["Health_Stats",] == score(HEALTHY)
    assert metrics["Network_Stats", "loss", "all"] == 0
    # The site itself still shows its loss
    assert metrics["Network_Stats", "loss", "x"] == pytest.approx(100 * max(0, min(silent[0], MINUTE) - max(silent[1], 5)) / 60)


@pytest.mark.parametrize("silent", [(15, 6), (40, 38)])
def test_short_loss_at_one_site_is_scored(silent):
    metrics = collect(HEALTHY[1:] + [site("x", silent=[silent])])
    assert metrics["Network_Stats", "loss", "all"] == pytest.approx(100 * (silent[0] - silent[1]) / 300)


@pytest.mark.parametrize("ups,downs", [(2, 3), (2, 2), (1, 1)])
def test_half_or_more_that_fail_are_scored(ups, downs):
    sites = HEALTHY[:ups] + [site(name, silent=[(25, 0)]) for name in "xyz"[:downs]]
    assert collect(sites)["Network_Stats", "loss", "all"] == pytest.approx(100 * 20 * downs / (60 * (ups + downs)))
    assert score(sites) < 0.45


def test_total_outage_scores_zero_as_soon_as_every_site_is_down():
    sites = [site(name, silent=[(11, 0)]) for name in "abcde"]
    metrics = collect(sites, dns(None, None))
    assert str(metrics["Health_Stats",]) in ("0", "0.0") # Not -0.0
    assert metrics["Network_Stats", "loss", "all"] == 100
    assert ("Network_Stats", "latency", "all") not in metrics
    assert metrics["Site_Up", "a"] == 0


def test_total_outage_still_counts_after_it_ended():
    metrics = collect([site(name, silent=[(45, 15)]) for name in "abcde"])
    assert metrics["Network_Stats", "loss", "all"] == 50


def test_site_that_stays_down_after_a_total_outage():
    sites = [site(name, silent=[(45, 25)]) for name in "abcd"] + [site("x", silent=[(45, 0)])]
    # Everyone's 20 lost pings count, but not those that only x lost
    assert collect(sites)["Network_Stats", "loss", "all"] == pytest.approx(100 * 100 / 280)


def test_only_site_is_always_scored():
    assert score([site("a", silent=[(30, 5)])]) < 0.45


def test_pause_is_not_part_of_a_silence():
    # Eight lost pings before the computer slept and eight after it are two short losses, and not a site that was down
    broken = site("x", silent=[(57, 33)])
    pings = tuple(ping for ping in broken.pings if not 42 <= NOW - ping.sent + 0.5 <= 49)
    broken = SiteReport("x", calculate_stats(pings, NOW), False, 0, None, None, pings)
    assert collect(HEALTHY[1:] + [broken])["Network_Stats", "loss", "all"] > 0


# Ping is blocked


@pytest.mark.parametrize("seconds", [10, 11, 15, 30, 66, 300])
def test_no_score_when_ping_is_blocked(seconds, caplog):
    metrics = collect([site(name, silent=[(seconds, 0)]) for name in "abcde"], web=[web(name, *WORKS) for name in "abcde"])
    assert ("Health_Stats",) not in metrics
    assert ("Network_Stats", "loss", "all") not in metrics
    assert (metrics["Ping_Blocked",], metrics["Site_Up", "a"], metrics["Web_Up", "a"]) == (1, 0, 1)
    assert ("Network_Stats", "loss", "a") in metrics
    assert "Ping seems to be blocked" in caplog.text


def test_blocked_ping_is_logged_once(caplog):
    caplog.set_level("INFO")
    blocked = Fake([site("a", silent=[(300, 0)])]), Fake(dns()), Fake([web("a", *WORKS)]), NO_OUTAGE
    collector = Collector(DEFAULTS, *blocked, FakeSpeedTester())
    list(collector.collect())
    list(collector.collect())
    assert len(caplog.messages) == 1
    collector.pinger = Fake(HEALTHY)
    list(collector.collect())
    assert caplog.messages[1:] == ["There is a score again"]


@pytest.mark.parametrize("seconds", [6, 9]) # Blocked for so short that the sites don't count as down yet
def test_score_does_not_drop_before_the_sites_count_as_down(seconds):
    assert score([site(name, silent=[(seconds, 0)]) for name in "abcde"], [web(name, (seconds - 4, True)) for name in "abcde"]) == score(HEALTHY)


def test_outage_with_failing_web_connections_scores_zero():
    metrics = collect([site(name, silent=[(12, 0)]) for name in "abcde"], dns(None, None), [web(name, (20, True), (7, False)) for name in "abcde"])
    assert (metrics["Health_Stats",], metrics["Ping_Blocked",], metrics["Web_Up", "a"]) == (0, 0, 0)


def test_web_connections_from_before_the_outage_prove_nothing():
    assert score([site(name, silent=[(12, 0)]) for name in "abcde"], [web(name, (13, True)) for name in "abcde"]) < 0.1


def test_outage_while_ping_is_blocked():
    metrics = collect([site(name, silent=[(200, 0)]) for name in "abcde"], web=[web(name, (50, True), (40, False)) for name in "abcde"])
    assert (metrics["Network_Stats", "loss", "all"], metrics["Ping_Blocked",]) == (100, 0)


def test_one_failed_connection_while_ping_is_blocked_is_not_an_outage():
    metrics = collect([site(name, silent=[(200, 0)]) for name in "abcde"], web=[web("a", *FAILS), *(web(name, *WORKS) for name in "bcde")])
    assert (("Health_Stats",) in metrics, metrics["Ping_Blocked",]) == (False, 1)


def test_sites_that_block_ping_are_left_out_even_if_they_are_most():
    metrics = collect(HEALTHY[:2] + [site(name, silent=[(300, 0)]) for name in "xyz"], web=[web(name, *WORKS) for name in "xyz"])
    assert (metrics["Health_Stats",], metrics["Ping_Blocked",]) == (score(HEALTHY), 0)


def test_sites_that_are_down_count_when_others_block_ping():
    metrics = collect([site(name, silent=[(300, 0)]) for name in "abcde"], web=[web("a", *WORKS), web("b", *WORKS), *(web(name, *FAILS) for name in "cde")])
    assert (metrics["Network_Stats", "loss", "all"], metrics["Ping_Blocked",]) == (100, 0)


def test_time_with_ping_blocked_does_not_count_afterwards():
    after = [site(name, silent=[(200, 20)]) for name in "abcde"]
    assert score(after, [web(name, *WORKS) for name in "abcde"]) == score(HEALTHY)
    just_after = collect([site(name, silent=[(200, 7)]) for name in "abcde"], web=[web(name, *WORKS) for name in "abcde"])
    assert (("Health_Stats",) in just_after, just_after["Ping_Blocked",]) == (False, 1) # Too few pings to tell


def test_only_the_outage_counts_when_ping_was_blocked_before_it():
    # Blocked from 60 seconds ago, and the internet was down from about 45 to 10 seconds ago
    results = [(55, True), (45, True), (35, False), (25, False), (15, False)]
    metrics = collect([site(name, silent=[(60, 10)]) for name in "abcde"], web=[web(name, *results) for name in "abcde"])
    assert metrics["Network_Stats", "loss", "all"] == pytest.approx(100 * 35 / 45) # 15 of the 60 pings are left out


def test_site_that_blocks_ping_does_not_count_during_an_outage_of_others():
    sites = [site("x", silent=[(300, 0)]), site("d"), *(site(name, silent=[(40, 20)]) for name in "abc")]
    metrics = collect(sites, web=[web("x", *WORKS), *(web(name, *FAILS) for name in "abc")])
    assert metrics["Network_Stats", "loss", "all"] == pytest.approx(100 * 20 * 3 / (60 * 4))


def test_connection_that_waited_for_the_end_of_an_outage_does_not_hide_it():
    # Started 1 second before the end, and completed after it
    late = WebReport("a", None, (Connection(NOW - 21, 3000),))
    sites = [site(name, silent=[(40, 20)]) for name in "abcde"]
    assert collect(sites, web=[late] + [WebReport(name, None, late.connections) for name in "bcde"])["Network_Stats", "loss", "all"] == pytest.approx(100 / 3)


# When there is nothing to report


def test_nothing_is_reported_without_results():
    unknown = [SiteReport(name, None, None, None, None, None, ()) for name in "ab"]
    families_found = families(unknown, [ServerReport(DEFAULTS.my_dns_server, None, 0, 0, None, ())], outages=Fake((None, (), ())))
    metrics = {(sample.name, *sample.labels.values()): sample.value for family in families_found for sample in family.samples}
    assert metrics == {("Address_Up", "1.1.1.1"): 1, ("DNS_Lookups_total", "My_DNS_Server"): 0, ("DNS_Failures_total", "My_DNS_Server"): 0}


def test_site_without_results_does_not_affect_the_score():
    assert score([*HEALTHY, SiteReport("x", None, None, None, None, None, ())]) == score(HEALTHY)


def test_missing_dns_result_is_not_a_failure():
    without = collect(HEALTHY, [])["Health_Stats",]
    assert without == pytest.approx(score(HEALTHY) + 0.05 * 0.2)
    assert collect(HEALTHY, dns(my_latency=None))["Health_Stats",] == pytest.approx(without - 0.05)


def test_only_my_own_dns_server_counts_towards_the_score():
    slow_others = dns(latency=90)
    assert collect(HEALTHY, slow_others)["Health_Stats",] == collect(HEALTHY, slow_others[::-1])["Health_Stats",] == score(HEALTHY)


def test_new_metrics():
    metrics = collect(HEALTHY[:1])
    assert (metrics["Site_Up", "a"], metrics["Address_Up", "1.1.1.1"]) == (1, 1)
    connected = collect(HEALTHY[:1], web=[web("a", (5, True))])
    assert (connected["Web_Up", "a"], connected["Web_Connection_Time", "a"]) == (1, 50)
    failed = collect(HEALTHY[:1], web=[web("a", (5, False))])
    assert failed["Web_Up", "a"] == 0
    assert ("Web_Connection_Time", "a") not in failed
    assert (metrics["DNS_Lookups_total", "Google_DNS"], metrics["DNS_Failures_total", "Google_DNS"]) == (6, 1)


@pytest.mark.parametrize("cause,up,shown", [(None, 1, [0, 0, 0, 0, 0]), ("home", 0, [1, 0, 0, 0, 0]), ("dns", 0, [0, 0, 0, 1, 0])])
def test_outage_metrics(cause, up, shown):
    found = {family.name: family for family in families(HEALTHY, outages=Fake((Status(cause, NOW), (), ())))}
    assert found["Internet_Up"].samples[0].value == up
    assert [sample.value for sample in found["Outage_Cause"].samples] == shown


def collect_with_router(router):
    collector = Collector(DEFAULTS, Fake(HEALTHY, router), Fake(dns()), Fake(()), NO_OUTAGE, FakeSpeedTester())
    return {(sample.name, *sample.labels.values()): sample.value for family in collector.collect() for sample in family.samples}


def test_router_metrics():
    metrics = collect_with_router(site("192.168.1.1", reply=0.002))
    assert metrics["Router_Up",] == 1
    assert metrics["Router_Stats", "latency"] == pytest.approx(2)
    assert metrics["Health_Stats",] == score(HEALTHY) # It isn't part of the score
    assert ("Network_Stats", "loss", "192.168.1.1") not in metrics
    down = collect_with_router(site("192.168.1.1", silent=[(300, 0)]))
    assert (down["Router_Up",], down["Router_Stats", "loss"], down["Health_Stats",]) == (0, 100, score(HEALTHY))
    assert ("Router_Stats", "latency") not in down


def test_no_router_metrics_without_a_router():
    assert not [name for name, *_ in collect(HEALTHY) if name.startswith("Router")]
    assert not [name for name, *_ in collect_with_router(SiteReport("192.168.1.1", None, None, None, None, None, ())) if name.startswith("Router")]


def test_outage_list():
    long_ago = [Outage(1000 + n, 1001 + n) for n in range(60)]
    latest = [Outage(1_800_000_000, 1_800_000_090, "dns"), Outage(1_800_001_000, 1_800_001_010, "home", end_known=False), Outage(1_800_002_000, None, "provider")]
    fakes = Fake(HEALTHY), Fake(dns()), Fake(()), Fake((Status("provider", NOW), (*long_ago, *latest), ()))
    found = {family.name: family for family in Collector(DEFAULTS, *fakes, FakeSpeedTester(), wall_time=lambda: 1_800_002_030).collect()}
    listed = [(*sample.labels.values(), sample.value) for sample in found["Outage_Length"].samples]
    assert len(listed) == 50
    assert listed[-3:] == [
        ("2027-01-15T08:00:00+00:00", "dns", "over", 90),
        ("2027-01-15T08:16:40+00:00", "home", "uncertain", 10),
        ("2027-01-15T08:33:20+00:00", "provider", "now", 30),
    ]


def test_report():
    totals = {"provider": Totals(2, 90, 60), "home": Totals()}
    found = {(sample.name, *sample.labels.values()): sample.value for family in families(HEALTHY, outages=Fake((Status(None), (), ()), added_up=(1000, totals))) for sample in family.samples}
    assert {name: value for name, value in found.items() if name[0] in REPORT_METRICS} == {
        ("Report_Measured_Time",): 1000,
        ("Report_Outages", "provider"): 2, ("Report_Time_Down", "provider"): 90, ("Report_Longest_Outage", "provider"): 60,
        ("Report_Outages", "home"): 0, ("Report_Time_Down", "home"): 0, ("Report_Longest_Outage", "home"): 0,
    }
    assert not REPORT_METRICS & {name for name, *_ in collect(HEALTHY)} # Nothing was measured yet


def test_answers():
    good = collect(HEALTHY)
    assert (good["Connection_Status",], good["Activity_Rating", "gaming"], good["Area_Status", "sites"]) == (2, 2, 2)
    one_down = collect(HEALTHY[1:] + [site("x", silent=[(300, 0)])])
    assert (one_down["Connection_Status",], one_down["Area_Status", "sites"]) == (2, 0)
    blocked = collect([site(name, silent=[(300, 0)]) for name in "abcde"], web=[web(name, *WORKS) for name in "abcde"])
    assert (blocked["Connection_Status",], blocked["Area_Status", "sites"]) == (3, 2)
    assert ("Activity_Rating", "gaming") not in blocked


# During a speed test


@pytest.mark.parametrize("load", [Load(NOW - 25), Load(NOW - 40, NOW - 18), Load(NOW - 90, NOW - 60)])
def test_speed_test_does_not_change_the_score(load):
    from_, to = NOW - load.start, 0 if load.end is None else NOW - load.end
    disturbed = [
        site(name, reply=lambda ago: 0.4 if to < ago <= from_ else 0.02, silent=[(from_ - 1, max(from_ - 13, to))], down=load.end is None)
        for name in "abcde"
    ]
    for one in disturbed: # Down since the test began, as far as the pings can tell
        object.__setattr__(one, "since", load.start + 1)
    slow_dns = [
        ServerReport(server.server, Lookup(NOW - 5, None), 6, 1, None, (Lookup(load.start - 10, 20), Lookup(load.start + 5, None)))
        for server in dns()
    ]
    metrics = collect(disturbed, slow_dns, speed_tester=FakeSpeedTester(load))
    assert metrics["Health_Stats",] == score(HEALTHY)
    assert (metrics["Network_Stats", "loss", "all"], metrics["Network_Stats", "latency", "all"]) == (0, pytest.approx(20))
    assert (metrics["Ping_Blocked",], metrics["Connection_Status",], metrics["Area_Status", "sites"], metrics["Area_Status", "dns"]) == (0, 2, 2, 2)
    assert collect(disturbed, slow_dns).get(("Health_Stats",), 0) < score(HEALTHY) # Without knowing about the test


def test_loss_before_a_speed_test_still_counts():
    sites = [site(name, silent=[(50, 44)]) for name in "abcde"]
    assert collect(sites, speed_tester=FakeSpeedTester(Load(NOW - 25)))["Network_Stats", "loss", "all"] == pytest.approx(10)


SPEED_TEST_ON = replace(DEFAULTS, speed_test=SpeedTest(True))


def collect_speed(*report):
    return {name: value for name, value in collect(HEALTHY, settings=SPEED_TEST_ON, speed_tester=FakeSpeedTester(report=report)).items() if name[0].startswith("Speed")}


def test_speed_metrics():
    assert not [name for name, *_ in collect(HEALTHY) if name.startswith("Speed")] # Off
    waiting = {("Speed_Test_Running",): 0, ("Speed_Tests_total",): 0, ("Speed_Test_Failures_total",): 0}
    assert collect_speed(None, False, 0, 0) == waiting
    worked = collect_speed(Result(1000, 200e6, 100e6), True, 3, 1)
    assert worked == {
        ("Speed_Test_Running",): 1, ("Speed_Tests_total",): 3, ("Speed_Test_Failures_total",): 1,
        ("Speed_Test_Time",): 1000, ("Speed_Test_Success",): 1, ("Speed_Stats", "download"): 200e6, ("Speed_Stats", "upload"): 100e6,
    }
    failed = collect_speed(Result(1000), False, 3, 2)
    assert failed["Speed_Test_Success",] == 0 and ("Speed_Stats", "download") not in failed


def test_prometheus_text():
    registry = CollectorRegistry()
    registry.register(Collector(DEFAULTS, Fake(HEALTHY[:1]), Fake(dns()), Fake([web("a", (5, True))]), NO_OUTAGE, FakeSpeedTester()))
    text = generate_latest(registry).decode()
    assert 'Network_Stats{target="a",type="loss"} 0.0' in text
    assert 'DNS_Stats{server="My_DNS_Server"} 20.0' in text
    assert "\nHealth_Stats 0." in text
