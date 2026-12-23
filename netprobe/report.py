"""Adds up the outages of the last 30 days, for the report that people can show their provider."""

from dataclasses import dataclass

DAYS = 30


@dataclass(frozen=True)
class Totals: # The time is in seconds
    count: int = 0
    down: float = 0
    longest: float = 0


def add_up(causes, outages, unknown, since, until, days=DAYS):
    """The measured time, and the totals for each cause. None if nothing was measured yet.

    `since` is when Netprobe first measured anything, and `until` is the last time it did. All in
    seconds since 1970. Unknown time counts neither as up nor as down.
    """
    if since is None or until is None:
        return None
    begin = max(since, until - days * 24 * 60 * 60)

    def inside(period):
        return max(0, min(until if period.end is None else period.end, until) - max(period.start, begin))

    measured = until - begin - sum(inside(period) for period in unknown)
    if measured <= 0:
        return None
    totals = {}
    for cause in causes:
        lengths = [length for length in (inside(outage) for outage in outages if outage.cause == cause) if length > 0]
        totals[cause] = Totals(len(lengths), sum(lengths), max(lengths, default=0))
    return measured, totals
