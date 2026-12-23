import subprocess

import pytest

from helpers import network_helper
from helpers.network_helper import SITE_DOWN, NetworkCollector, parse_ping

RTT = "\nrtt min/avg/max/mdev = 9.123/10.234/14.345/1.456 ms\n"


def summary(received, loss, errors=""):
    return f"--- example.com ping statistics ---\n50 packets transmitted, {received} received, {errors}{loss}% packet loss, time 5000ms"


@pytest.mark.parametrize("output,loss", [
    (summary(50, 0) + RTT, 0),
    (summary(40, 20) + RTT, 20),
    (summary(49, "2.04082") + RTT, 2.04082),
    (summary(25, 50, "+3 errors, ") + RTT, 50), # Used to be read as 3% loss
    (summary(50, 0, "+2 duplicates, ") + RTT, 0),
    (summary(50, 0) + RTT.replace(" ms\n", " ms, pipe 2\n"), 0),
])
def test_reads_loss_latency_and_jitter(output, loss):
    assert parse_ping(output) == {"latency": 10.234, "loss": loss, "jitter": 1.456}


@pytest.mark.parametrize("stdout,stderr", [
    (summary(0, 100), ""),
    (summary(0, 100, "+50 errors, ") + "\npipe 4\n", ""),
    ("", "ping: example.com: Temporary failure in name resolution"),
    ("", "ping: example.com: Name or service not known"),
    ("", "ping: connect: Network is unreachable"),
])
def test_unreachable_site_is_full_loss(stdout, stderr):
    assert parse_ping(stdout, stderr) == SITE_DOWN


def test_broken_ping_is_not_reported_as_an_outage():
    with pytest.raises(ValueError):
        parse_ping("", "ping: socktype: SOCK_RAW: Operation not permitted")


@pytest.fixture
def collector():
    return NetworkCollector(["example.com"], 50, "example.com", [])


def test_down_site_is_kept_in_results(collector, monkeypatch):
    monkeypatch.setattr(network_helper.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, summary(0, 100), ""))
    collector.pingtest(50, "example.com")
    assert collector.stats == [{"site": "example.com", **SITE_DOWN}]


def test_hung_ping_is_an_outage(collector, monkeypatch):
    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired("ping", kwargs["timeout"])
    monkeypatch.setattr(network_helper.subprocess, "run", hang)
    collector.pingtest(50, "example.com")
    assert collector.stats == [{"site": "example.com", **SITE_DOWN}]


def test_missing_ping_command_reports_nothing(collector, monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError("ping")
    monkeypatch.setattr(network_helper.subprocess, "run", missing)
    collector.pingtest(50, "example.com")
    assert collector.stats == []
