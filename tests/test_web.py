import errno
import socket
import ssl
import threading

import pytest
from conftest import ROOT

from netprobe.ping import Site
from netprobe.web import WebTester, connect

START = 1000.0
CERTIFICATE = ROOT / "tests" / "web_test.pem"


# Single connections, with a small server on this computer


@pytest.fixture
def serve():
    """Accepts one connection. Without a handshake, it behaves like a proxy that can't reach the site."""
    servers = []

    def start(handshake=True):
        server = socket.create_server(("127.0.0.1", 0))
        server.settimeout(5)
        servers.append(server)

        def work():
            client, _ = server.accept()
            servers.append(client)
            if handshake:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(CERTIFICATE)
                try:
                    servers.append(context.wrap_socket(client, server_side=True))
                except OSError: # The other side refused the certificate
                    pass
        threading.Thread(target=work, daemon=True).start()
        return server.getsockname()[1]
    yield start
    for server in servers:
        server.close()


TRUSTED = ssl.create_default_context(cafile=CERTIFICATE)


def test_working_connection(serve):
    assert 0 <= connect("a.example", "127.0.0.1", serve(), context=TRUSTED) < 5


@pytest.mark.parametrize("name,options", [
    ("b.example", {"context": TRUSTED}), # The certificate of another site, such as a login page
    ("a.example", {}), # A certificate that nobody vouches for
])
def test_wrong_certificate_is_a_failure(serve, name, options):
    with pytest.raises(ssl.SSLCertVerificationError):
        connect(name, "127.0.0.1", serve(), **options)


def test_accepting_the_connection_is_not_enough(serve): # Docker Desktop does that, even without internet
    with pytest.raises(TimeoutError):
        connect("a.example", "127.0.0.1", serve(handshake=False), timeout=0.2, context=TRUSTED)


# The schedule, with a pretend clock


class Run:
    def __init__(self, *names):
        self.now = START
        self.results = {} # Name: seconds, or an error
        self.durations = {} # Name: how long until its connection ends, if not at once
        self.connected = [] # (time, name, address)
        self.running = [] # (end, work)
        self.sites = [Site(name, 0, address="10.0.0.1", silent_since=START, looked_up=True) for name in names]
        self.silent = set() # Names of the sites that don't answer pings
        self.tester = WebTester(self.sites, self.connect, self.start, lambda: self.now)

    def connect(self, name, address):
        self.connected.append((self.now, name, address))
        result = self.results.get(name, 0.05)
        if isinstance(result, Exception):
            raise result
        return result

    def start(self, work):
        name = next(site.name for site, state in zip(self.sites, self.tester.states) if state.job.started == self.now and not any(w is work for _, w in self.running))
        self.running.append((self.now + self.durations.get(name, 0), work))

    def until(self, seconds):
        while self.now < START + seconds:
            for site in self.sites:
                if site.name not in self.silent:
                    site.silent_since = self.now
            for item in [item for item in self.running if item[0] <= self.now]:
                self.running.remove(item)
                item[1]()
            self.tester.step()
            self.now += 0.5
        return {report.site: report for report in self.tester.report()}


def times(report):
    return [connection.time - START for connection in report.connections]


def test_connects_every_30_seconds():
    run = Run("a.example", "b.example")
    reports = run.until(100)
    assert times(reports["a.example"]) == [0, 30, 60, 90]
    assert times(reports["b.example"]) == [0.5, 30.5, 60.5, 90.5]
    assert reports["a.example"].latest.latency == 50
    assert run.connected[0][1:] == ("a.example", "10.0.0.1")


def test_site_that_stops_answering_pings_is_checked_soon_and_more_often():
    run = Run("a.example", "b.example")
    run.until(40)
    run.silent.add("a.example")
    reports = run.until(70)
    assert times(reports["a.example"]) == [0, 30, 43.5, 53.5, 63.5] # Before it counts as down, at 49.5
    assert times(reports["b.example"]) == [0.5, 30.5, 60.5]
    run.silent.clear()
    assert len(times(run.until(100)["a.example"])) <= 7


def test_silence_right_after_a_connection_is_checked_in_time():
    run = Run("a.example")
    run.until(61)
    run.silent.add("a.example")
    assert times(run.until(68)["a.example"])[-2:] == [60, 64.5]


def test_hanging_site_does_not_hold_up_the_others():
    run = Run("a.example", "b.example")
    run.durations["a.example"] = 50
    reports = run.until(100)
    assert times(reports["b.example"]) == [0.5, 30.5, 60.5, 90.5]
    assert times(reports["a.example"]) == [0]


@pytest.mark.parametrize("error,reason", [
    (TimeoutError("timed out"), "timed out"),
    (OSError(errno.ENETUNREACH, "Network is unreachable"), "Network is unreachable"),
    (ssl.SSLCertVerificationError(1, "wrong certificate"), "wrong certificate"),
])
def test_failed_connection(error, reason):
    run = Run("a.example")
    run.results["a.example"] = error
    latest = run.until(5)["a.example"].latest
    assert (latest.latency, latest.error) == (None, reason)


def test_connection_that_this_computer_refuses_is_not_counted(caplog):
    run = Run("a.example")
    run.results["a.example"] = PermissionError(errno.EPERM, "Operation not permitted")
    report = run.until(100)["a.example"]
    assert (report.latest, report.connections) == (None, ())
    assert caplog.text.count("not permitted") == 1


def test_waits_for_the_first_name_lookup():
    run = Run("a.example")
    run.sites[0].address, run.sites[0].looked_up = None, False
    assert run.until(5)["a.example"].latest is None
    run.sites[0].looked_up = True # But the name wasn't found
    assert "address" in run.until(10)["a.example"].latest.error
    assert run.connected == []


def test_sleeping_computer_is_not_a_failure():
    run = Run("a.example")
    run.until(29)
    run.results["a.example"], run.durations["a.example"] = TimeoutError("timed out"), 3
    run.until(31)
    assert run.running
    run.now += 8 * 60 * 60
    run.durations.clear()
    old = run.running.pop()[1]
    run.tester.step()
    assert run.tester.report()[0].latest is None
    old()
    run.tester.step()
    assert run.tester.report()[0].latest is None # The one from before the sleep doesn't count
    run.results["a.example"] = 0.05
    report = run.until(8 * 60 * 60 + 70)["a.example"]
    assert report.connections and not any(connection.error for connection in report.connections)


def test_connections_are_kept_for_5_minutes():
    assert len(Run("a.example").until(2000)["a.example"].connections) == 10
