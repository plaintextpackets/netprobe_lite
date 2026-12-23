from types import SimpleNamespace

import pytest

from netprobe.outages import CAUSES, Status
from netprobe.ratings import rate_activities, rate_areas, rate_connection
from netprobe.score import Summary, health_score
from netprobe.settings import DEFAULTS

GOOD, LOSSY = Summary(0, 20, 2), Summary(4, 20, 2)
OK = Status(None)


def router(loss=0, latency=1, jitter=1, has_answered=True):
    return SimpleNamespace(has_answered=has_answered, stats=Summary(loss, latency, jitter))


def areas(cause=None, summary=GOOD, router=None, dns=20, sites=(False, False)):
    status = Status(cause)
    score = summary and health_score(summary, dns, DEFAULTS.weights, DEFAULTS.thresholds)
    connection = rate_connection(status, summary, False, score)
    return tuple(rate_areas(status, connection, router, dns, sites, summary, DEFAULTS).values())


@pytest.mark.parametrize("status,blocked,score,expected", [
    (OK, False, 0.8, 2), (OK, False, 0.79, 1), (OK, True, None, 3), (OK, None, None, None), (None, False, 0.9, None),
    *((Status(cause), False, 0.9, 0) for cause in CAUSES),
    (Status("connection"), True, None, 0),
])
def test_connection(status, blocked, score, expected):
    assert rate_connection(status, None, blocked, score) == expected


PROBLEM, SLOW, FINE, UNKNOWN, NOT_SET_UP = range(5)


@pytest.mark.parametrize("arguments,expected", [ # Home, provider, DNS, sites
    ({}, (NOT_SET_UP, FINE, FINE, FINE)),
    ({"router": router()}, (FINE, FINE, FINE, FINE)),
    ({"router": router(loss=100, latency=None, jitter=None, has_answered=False)}, (FINE, FINE, FINE, FINE)), # It only doesn't answer pings
    ({"cause": "connection"}, (NOT_SET_UP, UNKNOWN, UNKNOWN, UNKNOWN)),
    ({"cause": "connection", "router": router(has_answered=False)}, (UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN)),
    ({"cause": "home", "router": router()}, (PROBLEM, UNKNOWN, UNKNOWN, UNKNOWN)),
    ({"cause": "provider", "router": router()}, (FINE, PROBLEM, UNKNOWN, UNKNOWN)),
    ({"cause": "dns", "dns": 5000}, (NOT_SET_UP, FINE, PROBLEM, UNKNOWN)),
    ({"cause": "dns", "dns": None}, (NOT_SET_UP, FINE, PROBLEM, UNKNOWN)),
    ({"cause": "sites", "sites": (True, True)}, (NOT_SET_UP, FINE, FINE, PROBLEM)),
    ({"sites": (True, False)}, (NOT_SET_UP, FINE, FINE, PROBLEM)),
    ({"dns": 100}, (NOT_SET_UP, FINE, SLOW, FINE)),
    ({"dns": None}, (NOT_SET_UP, FINE, UNKNOWN, FINE)),
    ({"summary": LOSSY}, (NOT_SET_UP, UNKNOWN, FINE, FINE)),
    ({"summary": LOSSY, "router": router()}, (FINE, SLOW, FINE, FINE)),
    ({"summary": LOSSY, "router": router(loss=4)}, (SLOW, UNKNOWN, FINE, FINE)),
    ({"summary": LOSSY, "router": router(latency=21)}, (SLOW, UNKNOWN, FINE, FINE)),
    ({"summary": LOSSY, "router": router(has_answered=False)}, (UNKNOWN, UNKNOWN, FINE, FINE)),
    ({"summary": Summary(1.2, 20, 2), "dns": 5000}, (NOT_SET_UP, FINE, SLOW, FINE)), # Only poor because of the DNS server
    ({"summary": None}, (NOT_SET_UP, FINE, FINE, FINE)), # Ping is blocked, so slowness can't be seen
])
def test_areas(arguments, expected):
    assert areas(**arguments) == expected


def test_nothing_is_known_about_areas_without_a_status():
    assert rate_areas(None, None, None, 20, [], None, DEFAULTS) == {}


@pytest.mark.parametrize("summary,video_calls,gaming", [
    (Summary(0, 20, 2), 2, 2),
    (Summary(1, 50, 15), 2, 2),
    (Summary(0, 51, 2), 2, 1),
    (Summary(0, 20, 31), 1, 0),
    (Summary(3, 20, 2), 1, 0),
    (Summary(0, 301, 2), 0, 0),
    (Summary(100, None, None), 0, 0),
])
def test_activities(summary, video_calls, gaming):
    assert rate_activities(1, summary) == {"video_calls": video_calls, "gaming": gaming}


def test_activities_without_measurements():
    assert rate_activities(0, None) == {"video_calls": 0, "gaming": 0}
    assert rate_activities(3, None) == rate_activities(None, None) == {}
