import json
import subprocess
import sys

import pytest

from netprobe import speed_test
from netprobe.outages import Status
from netprobe.settings import SpeedTest
from netprobe.speed_test import QUIET_BEFORE, Failed, Load, Result, SpeedTester, in_virtual_machine, may_be_load, measure, under_load
from netprobe.storage import Storage

DATE = 1_800_000_000.0
HOUR = 3600
SPEEDS = (200e6, 100e6, "a server", 400e6)
REPORT = {"server": {"name": "New York\x1b[31m", "url": "https://x"}, "client": {"ip": "203.0.113.7"}, "bytes_sent": 70, "bytes_received": 130, "upload": 100.31, "download": 184.23}


class Run:
    def __init__(self, folder, enabled=True, date=DATE):
        self.now, self.date, self.started, self.outcome = 500.0, date, [], SPEEDS
        self.tester = SpeedTester(
            SpeedTest(enabled, 6 * HOUR), Storage(folder, start=lambda work: work()), self.measure, self.started.append, lambda: self.now, lambda: self.date,
        )

    def measure(self):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    def for_(self, seconds, status=Status(None)):
        for _ in range(int(seconds)):
            self.now, self.date = self.now + 1, self.date + 1
            self.tester.step(status)

    def finish(self):
        self.started.pop()()
        self.for_(1)


# When it runs


def test_does_nothing_when_off(tmp_path):
    run = Run(tmp_path, enabled=False)
    run.for_(HOUR)
    assert not run.started and run.tester.report() == (None, False, 0, 0) and not list(tmp_path.iterdir())


def test_runs_every_interval_but_never_twice_at_once(tmp_path):
    run = Run(tmp_path)
    run.for_(QUIET_BEFORE - 1)
    assert not run.started
    run.for_(7 * HOUR)
    assert len(run.started) == 1 and run.tester.report()[1]
    run.finish()
    assert run.tester.report()[0] == Result(run.date, 200e6, 100e6)
    run.for_(2)
    assert len(run.started) == 1


def test_restarts_do_not_cause_more_tests(tmp_path):
    first = Run(tmp_path)
    first.for_(QUIET_BEFORE)
    first.finish()
    second = Run(tmp_path, date=first.date + HOUR)
    assert second.tester.report() == (first.tester.report()[0], False, 0, 0)
    second.for_(5 * HOUR - 10)
    assert not second.started
    second.for_(10)
    assert len(second.started) == 1


@pytest.mark.parametrize("change,wait", [(-1000 * HOUR, 6 * HOUR), (1000 * HOUR, QUIET_BEFORE)])
def test_wrong_clock(tmp_path, change, wait):
    first = Run(tmp_path)
    first.for_(QUIET_BEFORE)
    first.finish()
    second = Run(tmp_path, date=DATE + change)
    second.for_(wait - 1)
    assert not second.started
    second.for_(1)
    assert len(second.started) == 1


def test_unreliable_dns_server_only_delays_it(tmp_path):
    run = Run(tmp_path)
    run.for_(QUIET_BEFORE + 10, Status("dns"))
    assert not run.started
    run.for_(1)
    assert len(run.started) == 1


@pytest.mark.parametrize("status", [None, Status("connection"), Status("provider"), Status("sites")])
def test_waits_until_the_connection_has_worked_for_a_while(tmp_path, status):
    run = Run(tmp_path)
    run.for_(HOUR, status)
    run.for_(QUIET_BEFORE - 1)
    assert not run.started
    run.for_(1)
    assert len(run.started) == 1


def test_sleep(tmp_path, caplog):
    run = Run(tmp_path)
    run.now += HOUR
    run.for_(QUIET_BEFORE) # Not at once, as there are no normal pings yet
    assert not run.started
    run.for_(1)
    run.now += HOUR
    run.for_(1)
    run.finish()
    assert run.tester.report() == (None, False, 0, 0)


@pytest.mark.parametrize("version,expected", [
    ("Linux version 5.15.146.1-microsoft-standard-WSL2", True), # Docker Desktop on Windows
    ("Linux version 6.6.16-linuxkit", True), # On a Mac
    ("Linux version 6.12.25+rpt-rpi-v8", False),
])
def test_warns_about_docker_desktop(tmp_path, monkeypatch, caplog, version, expected):
    (tmp_path / "version").write_text(version)
    assert in_virtual_machine(tmp_path / "version") == expected and not in_virtual_machine(tmp_path / "missing")
    monkeypatch.setattr(speed_test, "in_virtual_machine", lambda: expected)
    Run(tmp_path, enabled=False)
    assert "Docker Desktop" not in caplog.text
    Run(tmp_path)
    assert ("Docker Desktop" in caplog.text) == expected


# Results


@pytest.mark.parametrize("error", [Failed("no server answers"), RuntimeError("a mistake of ours")])
def test_failure_is_a_failure_and_not_zero(tmp_path, error):
    run = Run(tmp_path)
    run.outcome = error
    run.for_(QUIET_BEFORE)
    run.finish()
    latest, running, total, failed = run.tester.report()
    assert latest == Result(run.date) and latest.failed and (running, total, failed) == (False, 1, 1)
    assert Run(tmp_path).tester.report()[0] == latest # Also after a restart
    run.for_(6 * HOUR) # Not sooner, as every attempt may use data
    assert len(run.started) == 1


@pytest.mark.parametrize("content", ["{", "[]", '{"version": 2}', '{"version": 1, "time": 5, "download": "x", "upload": 1}'])
def test_damaged_file_does_not_matter(tmp_path, content):
    (tmp_path / speed_test.FILE).write_text(content)
    run = Run(tmp_path)
    run.for_(QUIET_BEFORE)
    assert len(run.started) == 1


# The time in which it disturbs the others


def test_loads(tmp_path):
    run = Run(tmp_path)
    run.for_(QUIET_BEFORE)
    start = run.now
    assert run.tester.report_loads() == (Load(start),)
    run.for_(20)
    run.finish()
    assert run.tester.report_loads() == (Load(start, start + 21),)
    run.for_(HOUR)
    assert run.tester.report_loads() == ()


def test_trouble_during_a_test():
    loads = (Load(100, 125),)
    assert [under_load(loads, time) for time in (99, 100, 130, 131)] == [False, True, True, False]
    assert under_load((Load(100),), 5000)
    assert may_be_load(loads, 105, 120)
    assert not may_be_load(loads, 99, 120) # It began before the test
    assert not may_be_load(loads, 105, 131) # It goes on after the test
    assert not may_be_load((Load(100),), 105, 135) # It lasts too long


# The program, with a stand-in for it


@pytest.fixture
def program(monkeypatch):
    real, commands = subprocess.run, []

    def use(code):
        def run(command, **options):
            commands.append(command)
            return real([sys.executable, "-c", code], **options)
        monkeypatch.setattr(subprocess, "run", run)
        return commands
    return use


def test_reads_the_result(program):
    commands = program(f"print({json.dumps([REPORT])!r})")
    assert measure() == (pytest.approx(184.23e6), pytest.approx(100.31e6), "New York[31m", 200)
    assert commands[0][:4] == ["nice", "-n", "19", speed_test.TOOL] and "--json" in commands[0]
    assert not [option for option in commands[0] if "share" in option or "telemetry" in option]


@pytest.mark.parametrize("code,message", [
    ("import sys; sys.exit('Something\\nTerminated due to error: no server answers')", "no server answers"),
    ("import sys; sys.exit(3)", "it stopped with code 3"),
    ("import time; time.sleep(60)", "it took more than 1 seconds"),
    ("print('203.0.113.7')", "its result can't be understood"),
    ("print('[]')", "its result can't be understood"),
    (f"print({json.dumps([{**REPORT, 'upload': 0}])!r})", "nothing could be downloaded from or uploaded to New York[31m"),
    (f"print({json.dumps([{**REPORT, 'download': float('nan')}])!r})", "nothing could be downloaded from or uploaded to New York[31m"),
])
def test_failures(program, code, message):
    program(code)
    with pytest.raises(Failed) as error:
        measure(timeout=1 if "sleep" in code else 30)
    assert str(error.value) == message


def test_missing_program(monkeypatch):
    def missing(*args, **options):
        raise FileNotFoundError(2, "No such file or directory")
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(Failed, match="can't be started"):
        measure()
