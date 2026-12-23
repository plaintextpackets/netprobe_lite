"""Turns the results into answers for people: is it OK, where is the problem, and what is it good enough for?

The dashboard shows the numbers below as words, so they must stay the same.
"""

from netprobe.outages import CONNECTION_LOST
from netprobe.score import health_score

# The connection as a whole
DOWN, POOR, GOOD = 0, 1, 2
NOT_MEASURED = 3 # It works, but ping is blocked

GOOD_SCORE = 0.8

# Each place where a problem can be
PROBLEM, SLOW, FINE, UNKNOWN, NOT_SET_UP = range(5)

# The router is close, so it should do much better than any site
ROUTER_LIMITS = (1, 20, 10) # The highest loss in percent, latency and jitter in milliseconds

# Each activity: the limits for a good and for a fair rating, in the same order. Estimates, based on what
# the makers of apps for calls recommend, and on what is commonly considered playable in fast online games
BAD, FAIR, WELL = 0, 1, 2
ACTIVITIES = {
    "video_calls": ((1, 150, 30), (3, 300, 50)),
    "gaming": ((1, 50, 15), (2, 100, 30)),
}


def within(result, limits):
    return all(value is not None and value <= limit for value, limit in zip((result.loss, result.latency, result.jitter), limits))


def rate_connection(status, summary, blocked, score):
    """None if it isn't known."""
    if status and status.cause:
        return DOWN
    if blocked:
        return NOT_MEASURED
    if not status or score is None:
        return None
    return GOOD if score >= GOOD_SCORE else POOR


def rate_areas(status, connection, router, dns_latency, sites, summary, settings):
    """`dns_latency` is the user's own server's. It is None without a result, and very high after a failed lookup."""
    if not status:
        return {}
    lost = status.cause in CONNECTION_LOST
    # Whether pings alone are bad enough, as slow name lookups lower the score too
    slow = connection == POOR and health_score(summary, None, settings.weights, settings.thresholds) < GOOD_SCORE
    router_slow = bool(slow and router and router.has_answered and router.stats and not within(router.stats, ROUTER_LIMITS))

    if not router:
        home = NOT_SET_UP
    elif lost:
        home = {"home": PROBLEM, "provider": FINE}.get(status.cause, UNKNOWN)
    else:
        home = SLOW if router_slow else UNKNOWN if slow and not router.has_answered else FINE

    if lost:
        provider = PROBLEM if status.cause == "provider" else UNKNOWN
    elif slow:
        provider = SLOW if home == FINE else UNKNOWN
    else:
        provider = FINE

    if lost or dns_latency is None and status.cause != "dns":
        dns = UNKNOWN
    elif status.cause == "dns":
        dns = PROBLEM
    else:
        dns = SLOW if dns_latency >= settings.thresholds.dns_latency else FINE

    if lost or status.cause == "dns":
        reachable = UNKNOWN
    else:
        reachable = PROBLEM if any(sites) or status.cause == "sites" else FINE
    return {"home": home, "provider": provider, "dns": dns, "sites": reachable}


def rate_activities(connection, summary):
    if connection == DOWN:
        return dict.fromkeys(ACTIVITIES, BAD)
    if connection not in (POOR, GOOD):
        return {}
    return {name: WELL if within(summary, good) else FAIR if within(summary, fair) else BAD for name, (good, fair) in ACTIVITIES.items()}
