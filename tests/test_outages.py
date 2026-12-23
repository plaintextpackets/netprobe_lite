import json
from dataclasses import replace

import pytest

from netprobe.dns_servers import Lookup, ServerReport
from netprobe.outages import CAUSES, OutageWatcher, down_since, find_status
from netprobe.ping import SiteReport
from netprobe.settings import DnsServer
from netprobe.speed_test import Load
from netprobe.storage import Storage
from netprobe.web import Connection, WebReport

BOOT = 500.0 # What icmp.clock() says at the start
DATE = 1_800_000_000.0 # The date at the start
MINE = DnsServer("My_DNS_Server", "192.168.1.1")


def site(name, down=False, since=0.0, address="10.0.0.1"):
    return SiteReport(name, None, down, since, address, None, ())


def dns(*results, now=BOOT):
    """Lookups at the user's server: (time, whether it worked)."""
    lookups = tuple(Lookup(time, 10 if works else None, None if works else "no reply", works) for time, works in results)
    # One earlier lookup worked
    return ServerReport(MINE, lookups[-1] if lookups else Lookup(0, 10), 1 + len(lookups), sum(not works for _, works in results), None, lookups)


def web(*results):
    return tuple(Connection(time, 50 if works else None, None if works else "timed out") for time, works in results)


UP, DOWN = site("1.1.1.1"), site("1.1.1.1", down=True)


def status(sites, connections={}, addresses=(UP, UP), lookups=dns(), router=None, **options):
    found = find_status(sites, connections, addresses, router, lookups, **options)
    return found and (found.cause, found.since)


# What is going on


def test_all_is_well():
    assert status([site("a"), site("b")]) == (None, None)


def test_connection_is_lost():
    sites = [site(name, True, since) for name, since in (("a", 10), ("b", 11), ("c", 12))]
    assert status(sites, addresses=(DOWN, DOWN)) == ("connection", 11) # When half of the sites were down


def router(down, has_answered=True):
    return replace(site("192.168.1.1", down), has_answered=has_answered)


@pytest.mark.parametrize("report,cause", [
    (router(True), "home"),
    (router(False), "provider"),
    (router(None), "connection"),
    (router(True, has_answered=False), "connection"), # It may just not answer pings
    (None, "connection"),
])
def test_router_tells_home_from_provider(report, cause):
    assert status([site("a", True, 10)], addresses=(DOWN, DOWN), router=report) == (cause, 10)


def test_router_alone_is_not_an_outage():
    assert status([site("a")], router=router(True)) == (None, None)
    assert status([site("a", True, 10)], router=router(True)) == ("sites", 10) # An address still answers


def test_fewer_than_half_down_is_not_an_outage():
    assert status([site("a", True), site("b"), site("c")]) == (None, None)


@pytest.mark.parametrize("sites,addresses", [
    ([site("a", True, 10), site("b", True, 10)], (DOWN, UP)),
    ([site("a", True, 10), site("b", True, 10), site("c")], (DOWN, DOWN)),
])
def test_sites_are_down_but_something_else_works(sites, addresses):
    assert status(sites, addresses=addresses) == ("sites", 10)


def test_sites_without_an_address_are_a_dns_problem():
    sites = [site("a", True, 10, address=None), site("b", True, 10, address=None)]
    assert status(sites) == ("dns", 10)
    assert status(sites, addresses=(DOWN, DOWN)) == ("connection", 10)


def test_blocked_ping_is_not_an_outage():
    sites = [site("a", True, 10), site("b", True, 10)]
    assert status(sites, {"a": web((15, True)), "b": web((15, True))}, (DOWN, DOWN)) == (None, None)
    assert status(sites, {"a": web((15, True)), "b": web((15, False))}, (DOWN, DOWN)) == ("sites", 10)


def test_outage_while_ping_is_blocked_starts_with_the_first_failed_connection():
    blocked = site("a", True, 10)
    assert down_since(blocked, web((5, False), (15, True), (25, True))) is None
    assert down_since(blocked, web((15, True), (25, False), (35, False))) == 25
    assert down_since(blocked, web((5, True), (15, False))) == 10
    assert down_since(site("a"), web((15, False))) is None


@pytest.mark.parametrize("sites,known", [
    ([site("a", None), site("b", None)], False),
    ([site("a"), site("b", None)], False), # Half could be down
    ([site("a"), site("b"), site("c", None)], True),
    ([site("a", True), site("b", True), site("c", None)], True),
])
def test_unknown(sites, known):
    assert (status(sites) is not None) == known


def test_dns_server_that_stops_working():
    sites = [site("a"), site("b")]
    assert status(sites, lookups=dns((20, True), (30, False))) == (None, None) # Could be one lost packet
    assert status(sites, lookups=dns((20, True), (30, False), (40, False))) == ("dns", 30)
    assert status(sites, lookups=dns((30, False), (40, False), (50, True))) == (None, None)
    # Failures from while the connection was lost
    assert status(sites, lookups=dns((30, False), (40, False)), ignore_dns_before=35) == (None, None)


def test_dns_server_that_never_worked_is_not_an_outage():
    lookup = Lookup(40, None, "no reply", False)
    assert status([site("a")], lookups=ServerReport(MINE, lookup, 2, 2, 30, (lookup, lookup))) == (None, None)


# The list, with pretend clocks and a real file


class Run:
    def __init__(self, folder, date=DATE):
        self.now, self.date = BOOT, date # They go on together, but the date can also be changed
        self.sites, self.addresses, self.lookups, self.router = [site("a", None)], (DOWN,), dns(), None
        self.storage = Storage(folder, start=lambda work: work())
        self.loads = ()
        self.watcher = OutageWatcher(self, self, self, MINE, self.storage, lambda: self.now, lambda: self.date, lambda: self.loads)

    def report(self, with_pings=None): # Stands in for all three testers
        return self.sites if with_pings is False else [self.lookups, WebReport("other", None, ())]

    def report_addresses(self, with_pings):
        return self.addresses

    def report_router(self, with_pings):
        return self.router

    def for_(self, seconds, state=None):
        """Goes on for a while: "up", "down" (since now), "unknown", or as it was."""
        if state:
            self.sites = [site("a", {"up": False, "down": True, "unknown": None}[state], self.now)]
            self.addresses = (UP if state == "up" else DOWN,)
        for _ in range(int(seconds * 2)):
            self.now, self.date = self.now + 0.5, self.date + 0.5
            self.watcher.step()

    @property
    def outages(self):
        """(start and end in seconds after DATE, cause, whether they are known)"""
        return [
            (round(o.start - DATE), None if o.end is None else round(o.end - DATE), o.cause, o.start_known, o.end_known)
            for o in self.watcher.report()[1]
        ]

    @property
    def unknown(self):
        return [(round(p.start - DATE), round(p.end - DATE)) for p in self.watcher.report()[2]]




@pytest.fixture(autouse=True)
def mixed_reports(monkeypatch):
    # One fake stands in for the DNS and the web tester, so give each report what the other one needs
    monkeypatch.setattr(ServerReport, "site", None, raising=False)
    monkeypatch.setattr(ServerReport, "connections", (), raising=False)
    monkeypatch.setattr(WebReport, "server", None, raising=False)


def test_outage_from_start_to_end(tmp_path, caplog):
    caplog.set_level("INFO")
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(60, "down")
    assert run.outages == [(100, None, "connection", True, True)]
    run.for_(10, "up")
    assert run.outages == [(100, 160, "connection", True, True)]
    assert run.unknown == []
    messages = [message for message in caplog.messages if "utage" in message and "folder" not in message]
    assert len(messages) == 2 and messages[1] == "The outage is over after 60 seconds. The likely cause: nothing on the internet can be reached"


def test_trouble_caused_by_a_speed_test_is_not_an_outage(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.loads = (Load(run.now),)
    run.for_(5)
    run.for_(18, "down")
    run.loads = (Load(BOOT + 100, run.now),)
    run.for_(3)
    run.for_(60, "up")
    assert run.outages == [] and run.unknown == []


def test_outage_that_starts_during_a_speed_test_is_found_a_little_later(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.loads = (Load(run.now),)
    run.for_(5)
    run.for_(29, "down")
    assert run.outages == []
    run.for_(2)
    assert run.outages == [(105, None, "connection", True, True)]


def test_failed_lookups_during_a_speed_test_are_not_an_outage(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.lookups = dns((BOOT + 90, True), (BOOT + 100, False), (BOOT + 110, False))
    run.loads = (Load(BOOT + 98),)
    run.for_(15)
    run.loads = (Load(BOOT + 98, BOOT + 115),)
    run.for_(30)
    assert run.outages == []


def test_the_most_serious_cause_counts(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    for state, cause in (((UP,), "sites"), ((DOWN,), "connection"), ((UP,), "connection")):
        run.sites, run.addresses = [site("a", True, BOOT + 100)], state
        run.for_(20)
        assert run.outages == [(100, None, cause, True, True)]


def test_restarting_the_router_does_not_change_the_cause(tmp_path):
    run = Run(tmp_path)
    run.router = router(False)
    run.for_(100, "up")
    run.for_(60, "down")
    run.router = router(True)
    run.for_(60)
    assert run.watcher.report()[0].cause == "provider"
    run.router = router(False)
    run.for_(60)
    run.for_(5, "up")
    assert run.outages == [(100, 280, "provider", True, True)]


def test_provider_problem_after_a_problem_at_home_is_one_outage(tmp_path):
    run = Run(tmp_path) # A router that restarts and then needs a while to connect
    run.router = router(False)
    run.for_(100, "up")
    run.router = router(True)
    run.for_(60, "down")
    run.router = router(False)
    run.for_(60)
    assert run.outages == [(100, None, "home", True, True)]


def test_router_may_go_down_a_moment_after_the_sites(tmp_path, caplog):
    run = Run(tmp_path)
    run.router = router(False)
    run.for_(100, "up")
    run.for_(1, "down")
    run.router = router(True)
    run.for_(60)
    assert run.outages == [(100, None, "home", True, True)]
    assert "provider" not in caplog.text


def test_home_is_still_noticed_after_another_problem(tmp_path):
    run = Run(tmp_path)
    run.router = router(False)
    run.for_(100, "up")
    run.sites = [site("a", True, BOOT + 100)] # But an address still answers
    run.for_(60)
    run.router, run.addresses = router(True), (DOWN,)
    run.for_(10)
    assert run.outages == [(100, None, "home", True, True)]


@pytest.mark.parametrize("report,warned", [(router(True, has_answered=False), 1), (router(False), 0), (None, 0)])
def test_router_that_never_answers_is_logged_once(tmp_path, caplog, report, warned):
    run = Run(tmp_path)
    run.router = report
    run.for_(30, "up")
    run.for_(30, "down")
    run.for_(30, "up")
    assert caplog.text.count("Check its address") == warned


def test_more_serious_cause_can_have_started_earlier(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.lookups = dns((BOOT + 85, False), (BOOT + 95, False))
    run.for_(5)
    run.sites, run.addresses = [site("a", True, BOOT + 80)], (DOWN,)
    run.for_(5)
    assert run.outages == [(80, None, "connection", True, True)]


def test_dns_failures_during_an_outage_do_not_make_it_longer(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(60, "down")
    run.lookups = dns(*((BOOT + time, False) for time in (110, 120, 130, 140, 150, 159)))
    run.for_(10, "up")
    assert run.outages == [(100, 160, "connection", True, True)]
    run.lookups = dns(*((BOOT + time, False) for time in (150, 159, 169, 179)))
    run.for_(10)
    assert run.outages[1:] == [(169, None, "dns", True, True)] # But it does if they go on


def test_sleep_ends_an_outage_and_is_unknown(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(50, "down")
    run.now, run.date = run.now + 3600, run.date + 3600
    run.for_(10, "unknown")
    run.for_(20, "down")
    run.for_(10, "up")
    assert run.outages == [(100, 150, "connection", True, False), (3760, 3780, "connection", False, True)]
    assert run.unknown == [(150, 3760)]


def test_short_unknown_time_is_not_kept(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(20, "unknown")
    run.for_(100, "up")
    assert (run.outages, run.unknown) == ([], [])


def test_restart(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(50, "down")
    run.for_(20, "up")
    run.watcher.close()
    after = Run(tmp_path, date=DATE + 1000)
    assert after.outages == [(100, 150, "connection", True, True)]
    after.for_(50, "up")
    assert after.unknown == [(170, 1000)]
    assert Run(tmp_path).unknown == [(170, 1000)] # Saved as well


@pytest.mark.parametrize("stopped_cleanly", [True, False])
def test_restart_during_an_outage(tmp_path, stopped_cleanly):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(90, "down")
    if stopped_cleanly:
        run.watcher.close()
    after = Run(tmp_path, date=DATE + 1000)
    start, end, *rest = after.outages[0]
    assert (start, rest) == (100, ["connection", True, False])
    assert end == 190 if stopped_cleanly else 130 <= end <= 190 # At most a minute is lost
    after.for_(50, "down")
    assert after.outages[1] == (1000, None, "connection", False, True)
    assert after.unknown == [(end, 1000)]


# The clock


def test_wrong_clock_after_a_power_cut_is_corrected_once_the_internet_is_back(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.watcher.close()
    # The Raspberry Pi starts again after an hour, but thinks that no time has passed
    after = Run(tmp_path, date=DATE + 90)
    after.for_(300, "down")
    after.for_(5, "up")
    after.date = DATE + 3700 + 305
    after.for_(60)
    assert after.outages == [(3700, 4000, "connection", False, True)]
    assert after.unknown == [(100, 3700)]
    assert Run(tmp_path).outages == after.outages


def test_later_clock_change_leaves_old_outages_alone(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(50, "down")
    run.for_(700, "up")
    run.date += 8 * 3600 # Docker Desktop's clock stands still while the computer sleeps, and then jumps
    run.for_(100)
    assert run.outages == [(100, 150, "connection", True, True)]
    assert run.unknown == [(850, 850 + 8 * 3600)]


def test_system_that_stands_still_during_an_outage(tmp_path):
    run = Run(tmp_path)
    run.for_(700, "up")
    run.for_(50, "down")
    run.date += 8 * 3600
    run.for_(50)
    later = 750 + 8 * 3600
    assert run.outages == [(700, 750, "connection", True, False), (later, None, "connection", False, True)]
    assert run.unknown == [(750, later)]


# The report


def report(run):
    """The measured time, and (number, time down, longest) for each cause that there was."""
    measured, totals = run.watcher.add_up()
    return round(measured), {cause: (t.count, round(t.down), round(t.longest)) for cause, t in totals.items() if t.count}


def test_report_leaves_out_time_that_was_not_measured(tmp_path):
    run = Run(tmp_path)
    assert run.watcher.add_up() is None
    run.for_(100, "up")
    run.for_(50, "down")
    run.for_(100, "up")
    assert report(run) == (250, {"connection": (1, 50, 50)})
    run.watcher.close()
    after = Run(tmp_path, date=DATE + 10_000)
    after.for_(50, "up")
    after.for_(20, "down")
    assert report(after) == (320, {"connection": (2, 70, 50)}) # Also while the outage goes on


def test_start_of_the_report_is_corrected_with_the_clock(tmp_path):
    run = Run(tmp_path, date=DATE - 90 * 24 * 3600)
    run.for_(100, "up")
    run.date = DATE + 100
    run.for_(100)
    assert report(run) == (200, {})
    after = Run(tmp_path, date=DATE + 200) # Saved as well
    after.for_(10, "up")
    assert report(after) == (210, {})


# The file


def test_file_can_be_read_by_people(tmp_path):
    run = Run(tmp_path)
    run.for_(100, "up")
    run.for_(50, "down")
    run.for_(5, "up")
    content = json.loads((tmp_path / "outages.json").read_text())
    assert content["measured_since"] == "2027-01-15T08:00:00+00:00"
    assert content["outages"] == [{
        "start": "2027-01-15T08:01:40+00:00", "end": "2027-01-15T08:02:30+00:00", "cause": "connection", "start_known": True, "end_known": True,
    }]


@pytest.mark.parametrize("damage", ["", "{", "[]", '{"version": 2}', '{"version": 1, "outages": [{}], "unknown": []}', '{"version": 1, "outages": [{"start": 5}], "unknown": []}'])
def test_damaged_file_is_kept_aside(tmp_path, damage, caplog):
    (tmp_path / "outages.json").write_text(damage)
    run = Run(tmp_path)
    run.for_(10, "up")
    run.for_(10, "down")
    assert len(Run(tmp_path).outages) == 1
    aside = [path for path in tmp_path.iterdir() if "damaged" in path.name]
    assert [path.read_text() for path in aside] == [damage]
    assert "is damaged" in caplog.text


def test_file_that_cannot_be_read_is_left_alone(tmp_path, monkeypatch):
    (tmp_path / "outages.json").write_text("important")
    with monkeypatch.context() as patch:
        def refuse(*args, **kwargs):
            raise PermissionError("Permission denied")
        patch.setattr("pathlib.Path.read_text", refuse)
        run = Run(tmp_path)
    run.for_(10, "up")
    run.for_(10, "down")
    assert len(run.outages) == 1
    assert (tmp_path / "outages.json").read_text() == "important"


def test_without_a_folder_outages_are_only_in_memory(tmp_path, caplog):
    run = Run(tmp_path / "missing")
    run.for_(10, "up")
    run.for_(10, "down")
    run.watcher.close()
    assert len(run.outages) == 1
    assert "Add a volume" in caplog.text
    assert not (tmp_path / "missing").exists()


def test_failure_to_save_is_logged_once_and_tried_again(tmp_path, monkeypatch, caplog):
    run = Run(tmp_path)
    with monkeypatch.context() as patch:
        def full(*args):
            raise OSError("No space left on device")
        patch.setattr("os.fsync", full)
        run.for_(200, "up")
        assert caplog.text.count("No space left") == 1
    run.for_(61)
    assert (tmp_path / "last_seen.json").exists()


def test_slow_disk_does_not_hold_up_anything(tmp_path):
    started = []
    storage = Storage(tmp_path, start=started.append)
    for number in range(3):
        storage.save("a.json", number)
    assert len(started) == 1
    assert not (tmp_path / "a.json").exists()
    started[0]()
    assert (tmp_path / "a.json").read_text() == "2" # Only the newest


def test_waiting_changes_are_saved_when_stopping(tmp_path):
    storage = Storage(tmp_path, start=lambda work: None)
    storage.save("a.json", 1)
    storage.close()
    assert (tmp_path / "a.json").read_text() == "1"


def test_old_outages_are_forgotten(tmp_path):
    run = Run(tmp_path)
    run.for_(10, "up")
    run.for_(20, "down")
    run.for_(10, "up")
    run.watcher.close()
    after = Run(tmp_path, date=DATE + 401 * 24 * 3600)
    after.for_(10, "up")
    after.for_(20, "down")
    assert len(after.outages) == 1


def test_every_cause_has_a_text():
    assert set(CAUSES) == {"home", "connection", "provider", "dns", "sites"}
