"""Combines the results of all sites into one, and works out the score with the v1 formula.

If fewer than half of the sites are down, the fault is most likely theirs, so they are left out.
v1 did that for a whole round of pings. Here results cover the last 60 seconds, in which a site
can go down or come back, so it is decided for each lost ping: it is left out if its site wasn't
answering at all while most of the other sites were.
"""

import math
from dataclasses import dataclass

from netprobe.ping import DOWN_AFTER, INTERVAL, PAUSE, REPLY_WAIT, decided_pings, statistics_of


@dataclass(frozen=True)
class Summary:
    loss: float | None
    latency: float | None
    jitter: float | None


def find_silences(pings, now):
    """The periods in which a site didn't answer at all: (last answered ping, next answered ping).

    Short ones are ordinary packet loss and aren't included, unless it isn't known yet how long
    they will last. Otherwise a failing site would affect the score until it counts as down.
    """
    silences = []
    lost, start, previous = 0, None, None

    def end(time):
        if lost >= DOWN_AFTER / INTERVAL:
            silences.append((start, time))

    for ping in pings:
        if not ping.answered and ping.sent > now - REPLY_WAIT: # A reply may still come
            continue
        if previous is not None and ping.sent - previous > PAUSE: # Nothing is known about the time in between
            end(previous + INTERVAL)
            lost, previous = 0, None
        if ping.answered:
            end(ping.sent)
            lost = 0
        else:
            if not lost:
                start = ping.sent if previous is None else previous
            lost += 1
        previous = ping.sent
    if lost:
        silences.append((start, math.inf))
    return silences


def summarize(reports, now):
    """The `all` averages, or None when no site has results."""
    reports = [report for report in reports if report.stats]
    if not reports:
        return None
    if all(report.down for report in reports): # At once, although the last 60 seconds still have replies
        return Summary(100, None, None)

    silences = [find_silences(report.pings, now) for report in reports]

    def is_silent(site_silences, time):
        return any(start <= time < end for start, end in site_silences)

    results = []
    for report, own in zip(reports, silences):
        counted = [
            ping for ping in decided_pings(report.pings, now)
            if ping.answered or not is_silent(own, ping.sent)
            or 2 * sum(is_silent(other, ping.sent) for other in silences) >= len(reports)
        ]
        if counted:
            results.append(statistics_of(counted))

    def average(name): # Each site counts equally, or less if only a part of its minute is counted
        values = [(getattr(result, name), result.pings) for result in results if getattr(result, name) is not None]
        return sum(value * pings for value, pings in values) / sum(pings for _, pings in values) if values else None

    return Summary(average("loss"), average("latency"), average("jitter"))


def penalty(value, threshold): # 0 is perfect, 1 is at or beyond the threshold
    if value is None: # Nothing replied
        return 1
    return min(value / threshold, 1)


def health_score(summary, dns_latency, weights, thresholds):
    """From 0 to 1. Without a DNS result, DNS takes nothing away, as a failed lookup has a result too."""
    score = (
        1
        - weights.loss * penalty(summary.loss, thresholds.loss)
        - weights.latency * penalty(summary.latency, thresholds.latency)
        - weights.jitter * penalty(summary.jitter, thresholds.jitter)
        - weights.dns_latency * (0 if dns_latency is None else penalty(dns_latency, thresholds.dns_latency))
    )
    return max(0, round(score, 6)) # Rounding avoids results like -0.0000000001
