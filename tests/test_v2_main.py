import logging
import signal
import threading

import pytest

from netprobe import __main__ as main
from netprobe.ping import SiteReport, Stats


class FakePinger:
    def __init__(self, sites=("a.example",), on_step=lambda: None):
        self.sites, self.on_step, self.closed = sites, on_step, False

    def step(self):
        self.on_step()

    def report(self):
        return [SiteReport("a.example", Stats(0, 12.34, 1.26, 60), False, 0, "10.0.0.1", None, ())]

    def close(self):
        self.closed = True


def test_starts_with_the_settings_logs_warnings_and_stops_cleanly(tmp_path, monkeypatch, caplog):
    (tmp_path / "config.yml").write_text("sites: [a.example, b.example]")
    (tmp_path / ".env").write_text("SITES=old.example")
    monkeypatch.chdir(tmp_path)
    handlers, created = {}, []
    monkeypatch.setattr(main.signal, "signal", handlers.__setitem__)

    def create(sites):
        created.append(FakePinger(sites, on_step=lambda: handlers[signal.SIGTERM](signal.SIGTERM, None)))
        return created[0]
    monkeypatch.setattr(main, "Pinger", create)
    with caplog.at_level(logging.INFO):
        main.main()
    assert created[0].sites == ("a.example", "b.example")
    assert created[0].closed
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
        main.run(FakePinger(on_step=step), stop, clock=lambda: next(times))
    assert set(caplog.messages) == {"a.example: up, loss 0.0%, latency 12.3 ms, jitter 1.3 ms"}
    assert len(caplog.messages) == 2


@pytest.mark.parametrize("stats,down,expected", [
    (None, None, "a.example: unknown, no results yet"),
    (None, True, "a.example: down, no results yet"),
    (Stats(100, None, None, 60), True, "a.example: down, loss 100.0%"),
])
def test_describe(stats, down, expected):
    assert main.describe(SiteReport("a.example", stats, down, 0, None, None, ())) == expected
