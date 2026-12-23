import json

import pytest

import presentation
from helpers.network_helper import SITE_DOWN


def up(site, latency=10, loss=0, jitter=1):
    return {"site": site, "latency": latency, "loss": loss, "jitter": jitter}


def down(site):
    return {"site": site, **SITE_DOWN}


def dns(latency=20):
    return [{"nameserver": "Google_DNS", "latency": 15}, {"nameserver": "My_DNS_Server", "latency": latency}]


@pytest.fixture
def collect(monkeypatch):
    def run(stats=None, dns_stats=None, speed=None):
        data = {}
        if stats is not None:
            data["netprobe"] = json.dumps(json.dumps({"stats": stats, "dns_stats": dns() if dns_stats is None else dns_stats}))
        if speed is not None:
            data["speedtest"] = json.dumps(json.dumps({"speed_stats": speed}))

        class FakeRedis:
            def redis_read(self, key):
                return data.get(key, "")

        monkeypatch.setattr(presentation, "RedisConnect", FakeRedis)
        return {
            (sample.name, *sample.labels.values()): sample.value
            for metric in presentation.CustomCollector().collect()
            for sample in metric.samples
        }
    return run


def test_healthy_connection(collect):
    metrics = collect([up("a"), up("b", latency=30)])
    assert metrics["Network_Stats", "latency", "all"] == 20
    assert metrics["Network_Stats", "loss", "all"] == 0
    assert metrics["DNS_Stats", "My_DNS_Server"] == 20
    assert metrics["Health_Stats",] == pytest.approx(1 - .15 * .2 - .2 / 30 - .05 * .2, abs=1e-5)


def test_total_outage_scores_zero(collect):
    metrics = collect([down(s) for s in "abcde"], dns(5000))
    assert str(metrics["Health_Stats",]) in ("0", "0.0") # Not -0.0
    assert metrics["Network_Stats", "loss", "all"] == 100
    assert ("Network_Stats", "latency", "all") not in metrics


def test_minority_down_is_visible_but_not_scored(collect):
    healthy = collect([up(s) for s in "abc"])
    metrics = collect([up(s) for s in "abc"] + [down("d"), down("e")])
    assert metrics["Network_Stats", "loss", "d"] == 100
    assert ("Network_Stats", "latency", "d") not in metrics
    assert metrics["Network_Stats", "loss", "all"] == 0
    assert metrics["Health_Stats",] == healthy["Health_Stats",]


@pytest.mark.parametrize("ups,downs,loss", [("ab", "cde", 60), ("ab", "cd", 50)])
def test_half_or_more_down_is_scored(collect, ups, downs, loss):
    metrics = collect([up(s) for s in ups] + [down(s) for s in downs])
    assert metrics["Network_Stats", "loss", "all"] == loss
    assert metrics["Health_Stats",] < .4


def test_partial_loss_is_always_scored(collect):
    metrics = collect([up("a", loss=10), up("b"), up("c")])
    assert metrics["Network_Stats", "loss", "all"] == pytest.approx(10 / 3)


def test_reads_results_written_by_older_versions(collect):
    metrics = collect([{"site": "a", "latency": "10.2", "loss": "0", "jitter": "1.1"}])
    assert metrics["Network_Stats", "latency", "a"] == 10.2


def test_no_ping_results_gives_no_score(collect):
    metrics = collect([])
    assert ("Health_Stats",) not in metrics
    assert metrics["DNS_Stats", "My_DNS_Server"] == 20


def test_missing_dns_result_does_not_crash(collect):
    assert collect([up("a")], [])["Health_Stats",] > .9


def test_speedtest_is_independent_of_ping_results(collect):
    assert collect(speed={"download": 5e8, "upload": None}) == {("Speed_Stats", "download"): 5e8}


def test_survives_redis_being_down(monkeypatch):
    class DeadRedis:
        def redis_read(self, key):
            raise ConnectionError("Redis is down")
    monkeypatch.setattr(presentation, "RedisConnect", DeadRedis)
    assert list(presentation.CustomCollector().collect()) == []
