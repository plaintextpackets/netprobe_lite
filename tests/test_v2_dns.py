import errno
import socket
import threading

import dns.flags
import dns.message
import dns.rcode
import dns.rrset
import pytest

from netprobe.dns_servers import DnsTester, Lookup, LookupFailed, look_up
from netprobe.settings import DnsServer

START = 1000.0
ONE, TWO = DnsServer("One", "10.0.0.1"), DnsServer("Two", "10.0.0.2", 54)
NO_REPLY = LookupFailed("no reply")


# Single lookups, with a small DNS server on this computer


@pytest.fixture
def serve():
    """Starts a server that answers one query with the packets that `answer` makes from it."""
    sockets = []

    def start(answer):
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.settimeout(5)
        server.bind(("127.0.0.1", 0))
        sockets.append(server)

        def work():
            data, client = server.recvfrom(512)
            for packet in answer(dns.message.from_wire(data)):
                server.sendto(packet, client)
        threading.Thread(target=work, daemon=True).start()
        return DnsServer("Local", "127.0.0.1", server.getsockname()[1])
    yield start
    for server in sockets:
        server.close()


def reply(query, *records, rcode=dns.rcode.NOERROR, flags=0):
    message = dns.message.make_response(query)
    message.set_rcode(rcode)
    message.flags |= flags
    message.answer = [dns.rrset.from_text(*record) for record in records]
    return message.to_wire()


ALIAS = ("a.example.", 60, "IN", "CNAME", "b.example.")
ADDRESS = ("b.example.", 60, "IN", "A", "10.1.1.1")


@pytest.mark.parametrize("answer", [
    lambda query: [reply(query, ALIAS, ADDRESS)],
    lambda query: [reply(query, flags=dns.flags.TC)], # Too long for one packet
    lambda query: [b"nonsense", reply(dns.message.make_query("a.example", "A", id=query.id ^ 1), ADDRESS), reply(query, ADDRESS)],
])
def test_working_lookup_on_a_custom_port(serve, answer):
    assert 0 <= look_up("a.example", serve(answer)) < 5


@pytest.mark.parametrize("answer,error", [
    (lambda query: [reply(query, rcode=dns.rcode.NXDOMAIN)], "NXDOMAIN"),
    (lambda query: [reply(query, rcode=dns.rcode.SERVFAIL)], "SERVFAIL"),
    (lambda query: [reply(query, ALIAS)], "no address"),
])
def test_unusable_answer_is_a_failure(serve, answer, error):
    with pytest.raises(LookupFailed, match=error) as caught:
        look_up("a.example", serve(answer))
    assert caught.value.answered


@pytest.mark.parametrize("answer", [
    lambda query: [],
    lambda query: [reply(dns.message.make_query("a.example", "A", id=query.id ^ 1), ADDRESS)], # To someone else's question
])
def test_no_reply_is_a_failure(serve, answer):
    with pytest.raises(LookupFailed, match="no reply") as caught:
        look_up("a.example", serve(answer), timeout=0.1)
    assert not caught.value.answered


# The schedule and counting, with a pretend clock


class Run:
    def __init__(self, *servers):
        self.now = START
        self.results = {} # Server: seconds, or an error
        self.durations = {} # Server: how long until its lookup ends, if not at once
        self.asked = [] # (time, server)
        self.running = [] # (end, work)
        self.tester = DnsTester("a.example", servers, self.look_up, self.start, lambda: self.now)

    def look_up(self, name, server):
        assert name == "a.example"
        result = self.results.get(server, 0.02)
        if isinstance(result, Exception):
            raise result
        return result

    def start(self, work):
        server = next(s.server for s in self.tester.states if s.job.started == self.now and (self.now, s.server) not in self.asked)
        self.asked.append((self.now, server))
        self.running.append((self.now + self.durations.get(server, 0), work))

    def until(self, seconds):
        while self.now < START + seconds:
            for item in [item for item in self.running if item[0] <= self.now]:
                self.running.remove(item)
                item[1]()
            self.tester.step()
            self.now += 0.5
        return {report.server: report for report in self.tester.report()}


def test_every_server_is_asked_every_10_seconds():
    servers = [DnsServer(str(number), "10.0.0.1", number) for number in range(1, 9)]
    run = Run(*servers)
    reports = run.until(95)
    for server in servers:
        times = [time for time, asked in run.asked if asked == server]
        assert len(times) == 10
        assert {b - a for a, b in zip(times, times[1:])} == {10}
        assert (reports[server].total, reports[server].failed, reports[server].latest.latency) == (10, 0, 20)


def test_silent_server_does_not_hold_up_the_others():
    run = Run(ONE, TWO)
    run.results[ONE], run.durations[ONE] = NO_REPLY, 5
    reports = run.until(98)
    assert (reports[ONE].total, reports[ONE].failed) == (10, 10)
    assert (reports[TWO].total, reports[TWO].failed) == (10, 0)


def test_hanging_lookup_is_not_started_twice():
    run = Run(ONE)
    run.durations[ONE] = 35
    run.until(34)
    assert len(run.asked) == 1


def test_failures_are_counted_and_end_with_a_working_lookup(caplog):
    run = Run(ONE)
    run.until(25)
    run.results[ONE] = NO_REPLY
    report = run.until(55)[ONE]
    assert (report.total, report.failed) == (6, 3)
    assert report.latest == Lookup(report.latest.time, None, "no reply", answered=False)
    assert report.failing_since == report.lookups[3].time
    run.results[ONE] = 0.03
    report = run.until(65)[ONE]
    assert (report.total, report.failed, report.failing_since, report.latest.latency) == (7, 3, None, 30)
    assert [message for message in caplog.messages if "no reply" in message] == ["DNS server One (10.0.0.1) can't look up a.example: no reply"]


def test_single_failure_is_counted_but_not_logged(caplog):
    run = Run(ONE)
    run.results[ONE] = NO_REPLY
    run.until(5)
    run.results[ONE] = 0.02
    assert run.until(15)[ONE].failed == 1
    assert caplog.messages == []


def test_no_network_is_a_failure():
    run = Run(ONE)
    run.results[ONE] = OSError(errno.ENETUNREACH, "Network is unreachable")
    report = run.until(5)[ONE]
    assert (report.failed, report.latest.answered) == (1, False)
    assert report.latest.error == "Network is unreachable"


def test_lookup_that_this_computer_refuses_is_not_counted(caplog):
    run = Run(ONE)
    run.until(15)
    run.results[ONE] = PermissionError(errno.EPERM, "Operation not permitted")
    report = run.until(45)[ONE]
    assert (report.total, report.failed, report.latest, report.failing_since) == (2, 0, None, None)
    assert caplog.text.count("not permitted") == 1


def test_sleeping_computer_is_not_a_failure():
    run = Run(ONE)
    run.until(15)
    run.results[ONE], run.durations[ONE] = NO_REPLY, 3 # Running when the computer goes to sleep
    run.until(21)
    assert run.running
    run.now += 8 * 60 * 60
    run.results[ONE], run.durations[ONE] = 0.02, 1
    run.tester.step()
    assert run.tester.report()[0].latest is None # Too old
    run.results[ONE] = NO_REPLY
    run.running[0][1]() # The one from before the sleep ends
    run.running.pop(0)
    run.results[ONE] = 0.02
    report = run.until(8 * 60 * 60 + 40)[ONE]
    assert report.failed == 0
    assert report.latest.latency == 20


def test_single_lookups_are_kept_for_5_minutes():
    report = Run(ONE).until(1000)[ONE]
    assert (len(report.lookups), report.total) == (30, 100)
