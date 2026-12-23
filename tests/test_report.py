import pytest

from netprobe.outages import Outage, Period
from netprobe.report import Totals, add_up

DAY = 24 * 60 * 60
NOW = 1_800_000_000.0
BEGIN = NOW - 30 * DAY


def test_only_the_last_30_days_count():
    outages = [
        Outage(BEGIN - 500, BEGIN - 100, "provider"),
        Outage(BEGIN - 100, BEGIN + 60, "provider"), # Only the part inside
        Outage(NOW - 1000, NOW - 900, "provider"),
        Outage(NOW - 500, NOW - 480, "home"),
        Outage(NOW - 30, None, "dns"),
    ]
    measured, totals = add_up(("home", "provider", "dns", "sites"), outages, [], BEGIN - 5 * DAY, NOW)
    assert measured == 30 * DAY
    assert totals == {"home": Totals(1, 20, 20), "provider": Totals(2, 160, 100), "dns": Totals(1, 30, 30), "sites": Totals()}


def test_new_install_only_counts_since_it_started():
    assert add_up((), [], [], NOW - 2 * DAY, NOW) == (2 * DAY, {})


def test_unknown_time_is_not_measured():
    unknown = [Period(BEGIN - DAY, BEGIN + DAY), Period(NOW - 500, NOW - 200)]
    assert add_up((), [], unknown, 0, NOW) == (29 * DAY - 300, {})


@pytest.mark.parametrize("since,until", [(None, None), (None, NOW), (NOW, NOW), (NOW + 100, NOW)]) # The last with a wrong clock
def test_nothing_measured(since, until):
    assert add_up((), [], [], since, until) is None
