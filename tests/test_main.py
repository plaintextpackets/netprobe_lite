import logging
import signal

import pytest
from prometheus_client import CollectorRegistry

from netprobe import __main__ as main
from netprobe.outages import Status
from netprobe.settings import DEFAULTS, DnsServer, SpeedTest


class FakePinger:
    def __init__(self, sites, addresses, router, on_step):
        self.sites, self.addresses, self.on_step, self.closed = sites, addresses, on_step, False
        self.router = router

    def step(self):
        self.on_step()

    def close(self):
        self.closed = True


class FakeDnsTester:
    def __init__(self, name="a.example", servers=()):
        self.name, self.servers, self.steps = name, servers, 0

    def step(self):
        self.steps += 1


class FakeWebTester:
    def __init__(self, sites):
        self.sites, self.steps = sites, 0

    def step(self):
        self.steps += 1


class FakeOutageWatcher:
    def __init__(self, *args, report_loads):
        self.args, self.report_loads, self.steps, self.closed = args, report_loads, 0, False
        self.status = Status(None)

    def step(self):
        self.steps += 1

    def close(self):
        self.closed = True


class FakeSpeedTester:
    def __init__(self, *args):
        self.args, self.steps = args, []

    def step(self, status):
        self.steps.append(status)

    def report_loads(self):
        return ()


@pytest.fixture(autouse=True)
def ready(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "set_ready", calls.append)
    monkeypatch.setattr(main, "write_files", lambda: calls.append("files") or True)
    return calls


def test_starts_with_the_settings_logs_warnings_and_stops_cleanly(tmp_path, monkeypatch, caplog, ready):
    (tmp_path / "config.yml").write_text("router: 192.168.1.1\nsites: [a.example, b.example]\ndns: {test_site: c.example, servers: [], my_server: {address: 10.0.0.1, port: 54}}")
    (tmp_path / ".env").write_text("SITES=old.example")
    handlers, created = {}, []
    monkeypatch.setattr(main.signal, "signal", handlers.__setitem__)

    def create(sites, addresses, router):
        created.append(FakePinger(sites, addresses, router, on_step=lambda: handlers[signal.SIGTERM](signal.SIGTERM, None)))
        return created[0]
    monkeypatch.setattr(main, "Pinger", create)
    served = []
    monkeypatch.setattr(main, "serve", lambda *args: served.append(args) or ready.append("served"))
    monkeypatch.setattr(main, "WebTester", FakeWebTester)
    monkeypatch.setattr(main, "OutageWatcher", FakeOutageWatcher)
    monkeypatch.setattr(main, "SpeedTester", FakeSpeedTester)
    monkeypatch.setattr(main, "Storage", lambda: "the storage")
    testers = []
    monkeypatch.setattr(main, "DnsTester", lambda *args: testers.append(FakeDnsTester(*args)) or testers[0])
    with caplog.at_level(logging.INFO):
        main.main(tmp_path)
    assert ready == [False, "served", "files", True]
    assert created[0].sites == ("a.example", "b.example")
    assert created[0].closed
    assert served[0][1:3] == (created[0], testers[0])
    assert served[0][3].sites == created[0].sites
    assert served[0][3].steps == 1
    outages = served[0][4]
    assert outages.args == (created[0], testers[0], served[0][3], DnsServer("My_DNS_Server", "10.0.0.1", 54), "the storage")
    assert (outages.steps, outages.closed) == (1, True)
    speed_tester = served[0][5]
    assert (speed_tester.args, speed_tester.steps) == ((SpeedTest(), "the storage"), [Status(None)])
    assert outages.report_loads == speed_tester.report_loads
    assert created[0].router == "192.168.1.1"
    assert created[0].addresses == ("1.1.1.1", "8.8.8.8")
    assert (testers[0].name, testers[0].servers, testers[0].steps) == ("c.example", (DnsServer("My_DNS_Server", "10.0.0.1", 54),), 1)
    assert "WARNING" in caplog.text and "old settings in .env" in caplog.text
    assert caplog.messages[-1] == "Stopped"


def test_mistake_in_the_settings_stops_the_start(tmp_path, monkeypatch, ready):
    (tmp_path / "config.yml").write_text("sites: 5")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="can't start"):
        main.main()
    assert ready == [False]


def test_port_in_use_stops_the_start(monkeypatch):
    def in_use(port):
        raise OSError("Address already in use")
    monkeypatch.setattr(main, "start_http_server", in_use)
    monkeypatch.setattr(main, "REGISTRY", CollectorRegistry())
    monkeypatch.setattr(main.Collector, "collect", lambda self: [])
    with pytest.raises(SystemExit, match="port 5000 can't be opened"):
        main.serve(DEFAULTS, None, None, None, None, None)
