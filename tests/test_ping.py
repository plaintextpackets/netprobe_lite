import errno
import socket
import statistics

import pytest

from netprobe import jobs, ping
from netprobe.icmp import PingUnavailable
from netprobe.ping import Pinger

START = 1000.0


class Network:
    """A pretend network and clock. Waiting for replies moves the clock, so nothing really waits."""

    def __init__(self):
        self.now = START
        self.delays = {} # Address: seconds until each reply to a ping. One number, a list for duplicates, or a function of the time
        self.names = {} # Name: addresses, or the error that looking it up gives
        self.lookup_time = {} # Name: seconds
        self.send_error = None
        self.open_error = None
        self.sent = [] # (time, address)
        self.looked_up = [] # (time, name)
        self.arriving = [] # (time, action)

    def clock(self):
        return self.now

    # Used in place of PingSocket

    def open(self):
        if self.open_error:
            raise self.open_error
        return self

    def close(self):
        pass

    def send(self, address, number):
        if self.send_error:
            raise self.send_error
        self.sent.append((self.now, address))
        delays = self.delays.get(address, [])
        if callable(delays):
            delays = delays(self.now)
        for delay in delays if isinstance(delays, list) else [delays]:
            self.arriving.append((self.now + delay, number))
        return self.now

    def receive(self, timeout):
        end = self.now + timeout
        self.now = max(self.now, min([end, *(time for time, _ in self.arriving)]))
        arrived = [item for item in self.arriving if item[0] <= self.now]
        self.arriving = [item for item in self.arriving if item[0] > self.now]
        return [(number, time) for time, number in sorted(arrived)]

    def sleep(self, seconds):
        self.now += seconds

    # Used in place of real lookups and threads

    def find_addresses(self, name):
        self.looked_up.append((self.now, name))
        result = self.names[name]
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def network():
    return Network()


class Run:
    def __init__(self, network, *sites, addresses=(), router=None):
        self.network = network
        self.waiting = [] # (time, work) of lookups that take a while
        self.pinger = Pinger(sites, addresses, router, network.open, network.find_addresses, self.start, network.clock, network.sleep)

    def start(self, work):
        name = next(site.name for site in self.pinger.sites if site.looking_up and site.name not in [n for _, n, _ in self.waiting])
        self.waiting.append((self.network.now + self.network.lookup_time.get(name, 0), name, work))

    def until(self, seconds):
        while self.network.now < START + seconds:
            for item in [item for item in self.waiting if item[0] <= self.network.now]:
                self.waiting.remove(item)
                item[2]()
            self.pinger.step()
        return {report.site: report for report in self.pinger.report()}


@pytest.fixture
def run(network):
    return lambda *sites, **options: Run(network, *sites, **options)


def cut(start, end, delay=0.02):
    """Replies to pings sent outside of the cut."""
    return lambda now: [] if START + start <= now < START + end else [delay]


NO_NAME = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


# Rate and independence


def test_pings_every_site_once_a_second_without_gaps(network, run):
    network.delays = {"10.0.0.1": 0.02, "10.0.0.3": 4} # 10.0.0.2 never answers
    run("10.0.0.1", "10.0.0.2", "10.0.0.3").until(100)
    for address in ("10.0.0.1", "10.0.0.2", "10.0.0.3"):
        times = [time for time, to in network.sent if to == address]
        assert 100 <= len(times) <= 101
        assert all(b - a == pytest.approx(1, abs=0.001) for a, b in zip(times, times[1:]))


def test_sites_are_not_pinged_at_the_same_moment(network, run):
    run("10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4").until(0.9)
    assert [time - START for time, _ in network.sent[:4]] == pytest.approx([0, 0.25, 0.5, 0.75])


def test_hanging_lookup_does_not_hold_up_other_sites(network, run):
    network.names, network.lookup_time = {"slow.example": NO_NAME}, {"slow.example": 40}
    network.delays = {"10.0.0.1": 0.02}
    reports = run("slow.example", "10.0.0.1").until(35)
    assert reports["10.0.0.1"].stats.loss == 0
    assert len(network.sent) == 35
    assert reports["slow.example"].down
    assert reports["slow.example"].stats.loss == 100


# Loss, latency and jitter


def test_latency_and_jitter_match_the_ping_command(network, run):
    network.delays = {"10.0.0.1": lambda now: 0.010 if int(now) % 2 else 0.020}
    stats = run("10.0.0.1").until(90)["10.0.0.1"].stats
    assert stats.loss == 0
    assert stats.latency == pytest.approx(15)
    assert stats.jitter == pytest.approx(5) # Standard deviation of the population, as mdev is
    assert stats.pings == 60


def test_loss_covers_only_the_last_60_seconds(network, run):
    network.delays = {"10.0.0.1": cut(30, 36)}
    site = run("10.0.0.1")
    assert site.until(90)["10.0.0.1"].stats.loss == pytest.approx(10)
    assert site.until(105)["10.0.0.1"].stats.loss == 0


def test_newest_pings_do_not_make_loss_look_too_low(network, run):
    network.delays = {"10.0.0.1": lambda now: [] if int(now) % 10 == 0 else [0.02]}
    site = run("10.0.0.1")
    for seconds in range(70, 85):
        assert site.until(seconds)["10.0.0.1"].stats.loss == pytest.approx(10)


def test_nothing_is_reported_until_there_are_20_results(network, run):
    network.delays = {"10.0.0.1": cut(3, 4), "10.0.0.2": []}
    site = run("10.0.0.1", "10.0.0.2")
    early = site.until(23)
    assert [early[name].stats for name in early] == [None, None]
    assert (early["10.0.0.1"].down, early["10.0.0.2"].down) == (False, True) # Known sooner
    ready = site.until(26)
    assert ready["10.0.0.1"].stats.loss == pytest.approx(100 / ready["10.0.0.1"].stats.pings)
    assert 20 <= ready["10.0.0.1"].stats.pings <= 22
    assert ready["10.0.0.2"].stats.loss == 100


def test_slow_reply_is_not_lost(network, run):
    network.delays = {"10.0.0.1": 4.5}
    stats = run("10.0.0.1").until(90)["10.0.0.1"].stats
    assert (stats.loss, stats.latency) == (0, pytest.approx(4500))


def test_late_reply_is_lost_but_the_site_is_up(network, run):
    network.delays = {"10.0.0.1": 6}
    report = run("10.0.0.1").until(90)["10.0.0.1"]
    assert (report.stats.loss, report.stats.latency, report.stats.jitter) == (100, None, None)
    assert report.down is False


def test_duplicates_are_ignored(network, run):
    network.delays = {"10.0.0.1": lambda now: [] if int(now) % 2 else [0.02, 0.03, 0.5]}
    stats = run("10.0.0.1").until(90)["10.0.0.1"].stats
    assert (stats.loss, stats.latency) == (50, pytest.approx(20))


def test_late_duplicate_does_not_keep_a_site_up(network, run):
    network.delays = {"10.0.0.1": lambda now: [0.02, 9] if now < START + 5 else []}
    assert run("10.0.0.1").until(16)["10.0.0.1"].down is True


# Down and up


def test_down_after_10_seconds_and_up_with_the_first_reply(network, run):
    network.delays = {"10.0.0.1": cut(29.5, 59.5)}
    site = run("10.0.0.1")
    assert site.until(38.5)["10.0.0.1"].down is False
    down = site.until(39.6)["10.0.0.1"]
    assert down.down is True
    assert down.since - START == pytest.approx(29.02, abs=0.01) # The last reply
    assert site.until(59.9)["10.0.0.1"].down is True
    up = site.until(60.2)["10.0.0.1"]
    assert up.down is False
    assert up.since - START == pytest.approx(60.02, abs=0.01)


def test_unreachable_address_is_full_loss(network, run):
    report = run("10.0.0.1").until(90)["10.0.0.1"]
    assert report.down is True
    assert (report.stats.loss, report.stats.latency, report.stats.jitter) == (100, None, None)


@pytest.mark.parametrize("code", [errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EAGAIN])
def test_no_network_is_loss(network, run, code):
    network.delays = {"10.0.0.1": 0.02}
    site = run("10.0.0.1")
    site.until(60)
    network.send_error = OSError(code, "No network")
    report = site.until(95)["10.0.0.1"]
    assert report.down is True
    assert report.stats.loss == pytest.approx(50, abs=2)
    network.send_error = None
    assert site.until(97)["10.0.0.1"].down is False


# Ping itself doesn't work


def test_no_permission_reports_nothing_and_is_logged_once(network, run, caplog):
    network.open_error = PingUnavailable("Operation not permitted")
    network.names = {"gone.example": NO_NAME}
    site = run("10.0.0.1", "gone.example")
    for report in site.until(90).values():
        assert (report.stats, report.down, report.pings) == (None, None, ())
    assert caplog.text.count("NET_RAW") == 1
    network.open_error, network.delays = None, {"10.0.0.1": 0.02} # Tried again from time to time
    assert site.until(130)["10.0.0.1"].stats.loss == 0


def test_refused_ping_reports_nothing(network, run, caplog):
    network.delays = {"10.0.0.1": 0.02}
    site = run("10.0.0.1")
    site.until(60)
    network.send_error = PermissionError(errno.EPERM, "Operation not permitted")
    report = site.until(62)["10.0.0.1"]
    assert (report.stats, report.down) == (None, None) # At once, without waiting for old results to run out
    site.until(80)
    assert caplog.text.count("Operation not permitted") == 1


def test_failure_to_read_replies_opens_a_new_socket(network, run, monkeypatch):
    network.delays = {"10.0.0.1": 0.02}
    site = run("10.0.0.1")
    site.until(30)
    receive, failed = network.receive, []

    def fail_once(timeout):
        if not failed:
            failed.append(True)
            raise OSError(errno.EIO, "Broken")
        return receive(timeout)
    monkeypatch.setattr(network, "receive", fail_once)
    report = site.until(60)["10.0.0.1"]
    assert (report.down, report.stats.loss) == (False, 0)


# Names


def test_unknown_name_is_full_loss(network, run):
    network.names = {"gone.example": NO_NAME}
    report = run("gone.example").until(90)["gone.example"]
    assert report.down is True
    assert (report.stats.loss, report.stats.latency, report.stats.jitter) == (100, None, None)
    assert report.lookup_failing_since == pytest.approx(START, abs=1)


def test_slow_first_lookup_is_not_loss(network, run):
    network.names, network.lookup_time, network.delays = {"a.example": ["10.0.0.1"]}, {"a.example": 3}, {"10.0.0.1": 0.02}
    assert run("a.example").until(40)["a.example"].stats.loss == 0


def test_name_that_starts_working_is_noticed(network, run):
    network.names, network.delays = {"a.example": NO_NAME}, {"10.0.0.1": 0.02}
    site = run("a.example")
    assert site.until(30)["a.example"].down is True
    network.names = {"a.example": ["10.0.0.1"]}
    report = site.until(45)["a.example"]
    assert (report.down, report.lookup_failing_since) == (False, None)


def test_failed_lookup_keeps_the_working_address(network, run, caplog):
    network.names, network.delays = {"a.example": ["10.0.0.1"]}, {"10.0.0.1": 0.02}
    site = run("a.example")
    site.until(200)
    network.names = {"a.example": NO_NAME}
    report = site.until(500)["a.example"]
    assert (report.down, report.stats.loss, report.address) == (False, 0, "10.0.0.1")
    assert report.lookup_failing_since - START == pytest.approx(300, abs=2)
    assert caplog.text.count("can't be found") == 1


def test_changed_address_is_used(network, run):
    network.names, network.delays = {"a.example": ["10.0.0.1"]}, {"10.0.0.1": 0.02, "10.0.0.2": 0.03}
    site = run("a.example")
    site.until(200)
    network.names = {"a.example": ["10.0.0.2"]}
    report = site.until(400)["a.example"]
    assert (report.address, report.stats.loss) == ("10.0.0.2", 0)


def test_address_does_not_change_while_it_is_still_listed(network, run):
    network.names, network.delays = {"a.example": ["10.0.0.1", "10.0.0.2"]}, {"10.0.0.1": 0.02, "10.0.0.2": 0.03}
    site = run("a.example")
    site.until(200)
    network.names = {"a.example": ["10.0.0.2", "10.0.0.1"]}
    assert site.until(700)["a.example"].address == "10.0.0.1"


def test_down_site_is_looked_up_at_once_and_tries_its_other_addresses(network, run):
    network.names, network.delays = {"a.example": ["10.0.0.1", "10.0.0.2"]}, {"10.0.0.1": cut(30, 9999), "10.0.0.2": 0.03}
    report = run("a.example").until(45)["a.example"]
    assert (report.address, report.down) == ("10.0.0.2", False)


def test_addresses_are_never_looked_up(network, run):
    run("10.0.0.1").until(700)
    assert network.looked_up == []


@pytest.mark.parametrize("answers,expected", [
    (["10.0.0.2", "10.0.0.1", "10.0.0.2"], ["10.0.0.2", "10.0.0.1"]),
    (["0.0.0.0"], None), # Pi-hole. This would ping the container itself
])
def test_find_addresses(monkeypatch, answers, expected):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: [(2, 2, 17, "", (answer, 0)) for answer in answers])
    if expected:
        assert ping.find_addresses("a.example") == expected
    else:
        with pytest.raises(OSError, match="blocks"):
            ping.find_addresses("a.example")


# Sleep and memory


def test_sleeping_computer_is_not_an_outage(network, run):
    network.delays = {"10.0.0.1": 3} # So that there are always pings on their way
    site = run("10.0.0.1")
    site.until(60.2)
    assert site.pinger.in_flight
    before = len(network.sent)
    network.arriving.clear()
    network.now += 8 * 60 * 60
    woken = site.until(8 * 60 * 60 + 66)["10.0.0.1"]
    assert (woken.down, woken.stats) == (False, None) # Results from before the sleep don't count
    assert len(network.sent) - before <= 7 # Missed pings aren't sent all at once
    assert site.until(8 * 60 * 60 + 130)["10.0.0.1"].stats.loss == 0
    assert len(site.pinger.in_flight) <= 4 # Those from before the sleep aren't kept


def test_short_delay_is_not_a_pause(network, run):
    network.delays = {"10.0.0.1": 0.02}
    site = run("10.0.0.1")
    site.until(60)
    network.now += 4
    site.pinger.step()
    report = site.pinger.report()[0]
    assert (report.down, report.stats.loss) == (False, 0)


def test_freeze_while_a_ping_is_on_its_way_is_not_loss(network, run):
    network.delays = {"10.0.0.1": 3} # So that there are always pings on their way
    site = run("10.0.0.1")
    site.until(60.2)
    assert site.pinger.in_flight
    network.now += 10
    report = site.until(120)["10.0.0.1"]
    assert (report.down, report.stats.loss) == (False, 0)
    assert report.stats.pings == pytest.approx(50, abs=2)


def test_outage_from_before_a_pause_is_not_carried_over(network, run):
    network.delays = {"10.0.0.1": cut(0, 60)}
    site = run("10.0.0.1")
    assert site.until(50)["10.0.0.1"].down is True
    network.now += 3600
    assert site.pinger.step() is None
    assert site.pinger.report()[0].down is None


def test_single_pings_are_kept_for_5_minutes_and_then_forgotten(network, run):
    site = run("10.0.0.1")
    report = site.until(1000)["10.0.0.1"]
    assert len(report.pings) == pytest.approx(300, abs=1)
    assert len(site.pinger.in_flight) == len(report.pings)
    assert statistics.fmean(p.sent for p in report.pings) == pytest.approx(START + 850, abs=2)


def test_addresses_are_pinged_but_kept_apart_from_the_sites(network, run):
    network.delays = {"10.0.0.1": 0.02}
    pinger = run("10.0.0.2", addresses=["10.0.0.1"])
    pinger.until(30)
    assert [(report.site, report.down) for report in pinger.pinger.report()] == [("10.0.0.2", True)]
    assert [(report.site, report.down) for report in pinger.pinger.report_addresses()] == [("10.0.0.1", False)]
    assert network.looked_up == []


def test_router_is_pinged_but_kept_apart_from_the_sites(network, run):
    network.delays = {"192.168.1.1": lambda now: 0.002 if now > START + 40 else []}
    pinger = run("10.0.0.2", addresses=["10.0.0.1"], router="192.168.1.1")
    pinger.until(30)
    router = pinger.pinger.report_router()
    assert (router.site, router.down, router.has_answered, router.stats.loss) == ("192.168.1.1", True, False, 100)
    pinger.until(45)
    router = pinger.pinger.report_router()
    assert (router.down, router.has_answered) == (False, True)
    assert [report.site for report in pinger.pinger.report() + pinger.pinger.report_addresses()] == ["10.0.0.2", "10.0.0.1"]


def test_no_router(run):
    pinger = run("10.0.0.2", addresses=["10.0.0.1"]).pinger
    assert pinger.report_router() is None
    assert len(pinger.targets) == 2


def test_lookup_threads_do_not_block_stopping(monkeypatch):
    started = []
    monkeypatch.setattr(jobs.threading, "Thread", lambda target, daemon: started.append(daemon) or type("T", (), {"start": lambda self: None})())
    jobs.start_thread(None)
    assert started == [True]
