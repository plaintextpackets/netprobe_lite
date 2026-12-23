import json
import random

import pytest
from prometheus_client import CollectorRegistry, generate_latest

import presentation
from netprobe.dns_servers import Lookup, ServerReport
from netprobe.metrics import Collector
from netprobe.ping import DOWN_AFTER, Ping, SiteReport, calculate_stats
from netprobe.settings import DEFAULTS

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
    def __init__(self, reports):
        self.report = lambda: reports
        self.clock = lambda: NOW


def families(sites, servers=None):
    return list(Collector(DEFAULTS, Fake(sites), Fake(dns() if servers is None else servers)).collect())


def collect(sites, servers=None):
    return {(sample.name, *sample.labels.values()): sample.value for family in families(sites, servers) for sample in family.samples}


def score(sites):
    return collect(sites)["Health_Stats",]


HEALTHY = [site(name) for name in "abcde"]


# The same as v1


@pytest.fixture
def v1(monkeypatch):
    """What v1 reports for the same results."""
    def run(sites, servers):
        data = {
            "stats": [{"site": s.site, "loss": s.stats.loss, "latency": s.stats.latency, "jitter": s.stats.jitter} for s in sites if s.stats],
            "dns_stats": [{"nameserver": s.server.name, "latency": 5000 if s.latest.latency is None else s.latest.latency} for s in servers],
        }

        class FakeRedis:
            def redis_read(self, key):
                return json.dumps(json.dumps(data)) if key == "netprobe" else ""
        monkeypatch.setattr(presentation, "RedisConnect", FakeRedis)
        return list(presentation.CustomCollector().collect())
    return run


@pytest.mark.parametrize("seed", range(30))
def test_same_numbers_as_v1(v1, seed):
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
    assert {name for name, *_ in ours} <= {"Site_Up", "DNS_Lookups_total", "DNS_Failures_total"}


def test_same_names_types_and_labels_as_v1(v1):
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


# When there is nothing to report


def test_nothing_is_reported_without_results():
    unknown = [SiteReport(name, None, None, None, None, None, ()) for name in "ab"]
    metrics = collect(unknown, [ServerReport(DEFAULTS.my_dns_server, None, 0, 0, None, ())])
    assert metrics == {("DNS_Lookups_total", "My_DNS_Server"): 0, ("DNS_Failures_total", "My_DNS_Server"): 0}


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
    assert metrics["Site_Up", "a"] == 1
    assert (metrics["DNS_Lookups_total", "Google_DNS"], metrics["DNS_Failures_total", "Google_DNS"]) == (6, 1)


def test_prometheus_text():
    registry = CollectorRegistry()
    registry.register(Collector(DEFAULTS, Fake(HEALTHY[:1]), Fake(dns())))
    text = generate_latest(registry).decode()
    assert 'Network_Stats{target="a",type="loss"} 0.0' in text
    assert 'DNS_Stats{server="My_DNS_Server"} 20.0' in text
    assert "\nHealth_Stats 0." in text
