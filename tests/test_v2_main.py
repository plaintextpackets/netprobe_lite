import logging
import signal
import threading

import pytest

from netprobe import __main__ as main
from netprobe.dns_servers import Lookup, ServerReport
from netprobe.ping import SiteReport, Stats
from netprobe.settings import DnsServer


class FakePinger:
    def __init__(self, sites=("a.example",), on_step=lambda: None):
        self.sites, self.on_step, self.closed = sites, on_step, False

    def step(self):
        self.on_step()

    def report(self):
        return [SiteReport("a.example", Stats(0, 12.34, 1.26, 60), False, 0, "10.0.0.1", None, ())]

    def close(self):
        self.closed = True


class FakeDnsTester:
    def __init__(self, name="a.example", servers=()):
        self.name, self.servers, self.steps = name, servers, 0

    def step(self):
        self.steps += 1

    def report(self):
        return [ServerReport(DnsServer("One", "10.0.0.1"), Lookup(0, 12.34), 6, 1, None, ())]


def test_starts_with_the_settings_logs_warnings_and_stops_cleanly(tmp_path, monkeypatch, caplog):
    (tmp_path / "config.yml").write_text("sites: [a.example, b.example]\ndns: {test_site: c.example, servers: [], my_server: {address: 10.0.0.1, port: 54}}")
    (tmp_path / ".env").write_text("SITES=old.example")
    monkeypatch.chdir(tmp_path)
    handlers, created = {}, []
    monkeypatch.setattr(main.signal, "signal", handlers.__setitem__)

    def create(sites):
        created.append(FakePinger(sites, on_step=lambda: handlers[signal.SIGTERM](signal.SIGTERM, None)))
        return created[0]
    monkeypatch.setattr(main, "Pinger", create)
    testers = []
    monkeypatch.setattr(main, "DnsTester", lambda *args: testers.append(FakeDnsTester(*args)) or testers[0])
    with caplog.at_level(logging.INFO):
        main.main()
    assert created[0].sites == ("a.example", "b.example")
    assert created[0].closed
    assert (testers[0].name, testers[0].servers, testers[0].steps) == ("c.example", (DnsServer("My_DNS_Server", "10.0.0.1", 54),), 1)
    assert "WARNING" in caplog.text and "old settings in .env" in caplog.text
    assert caplog.messages[-1] == "Stopped"


def test_mistake_in_the_settings_stops_the_start(tmp_path, monkeypatch):
    (tmp_path / "config.yml").write_text("sites: 5")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="can't start"):
        main.main()


def test_logs_results_every_minute(caplog):
    times, stop = iter(range(0, 1000, 10)), threading.Event()
    steps = []

    def step():
        steps.append(1)
        if len(steps) == 13:
            stop.set()
    with caplog.at_level(logging.INFO):
        main.run(FakePinger(on_step=step), FakeDnsTester(), stop, clock=lambda: next(times))
    assert caplog.messages == [
        "a.example: up, loss 0.0%, latency 12.3 ms, jitter 1.3 ms",
        "One: 12.3 ms. 1 of 6 lookups failed since the start",
    ] * 2


@pytest.mark.parametrize("stats,down,expected", [
    (None, None, "a.example: unknown, no results yet"),
    (None, True, "a.example: down, no results yet"),
    (Stats(100, None, None, 60), True, "a.example: down, loss 100.0%"),
])
def test_describe(stats, down, expected):
    assert main.describe(SiteReport("a.example", stats, down, 0, None, None, ())) == expected


@pytest.mark.parametrize("latest,expected", [
    (None, "One: no results yet"),
    (Lookup(0, None, "no reply", False), "One: failed, no reply. 1 of 6 lookups failed since the start"),
])
def test_describe_dns(latest, expected):
    assert main.describe_dns(ServerReport(DnsServer("One", "10.0.0.1"), latest, 6, 1, None, ())) == expected
