"""Combines the results of all sites into one, and works out the score with the v1 formula.

If fewer than half of the sites are down, the fault is most likely theirs, so they are left out.
v1 did that for a whole round of pings. Here results cover the last 60 seconds, in which a site
can go down or come back, so it is decided for each lost ping: it is left out if its site wasn't
answering at all while most of the other sites were.

A site that doesn't answer pings but accepts a web connection isn't down. Ping is blocked there,
so its lost pings are left out too. If that leaves nothing to go on, there is no score.

Pings during a speed test are left out as well. Older ones take their place, so the score stays as it was.
"""

import math
from dataclasses import dataclass

from netprobe.ping import DOWN_AFTER, INTERVAL, MIN_PINGS, PAUSE, REPLY_WAIT, WINDOW, decided_pings, statistics_of
from netprobe.speed_test import SETTLE, may_be_load, under_load


@dataclass(frozen=True)
class Summary:
    loss: float | None
    latency: float | None
    jitter: float | None


def find_silences(pings, now):
    """The periods in which a site didn't answer pings at all: (last answered ping, next answered ping).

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


def worked_without_ping(silence, connections, time):
    """Whether web connections to the site worked at that time, while it didn't answer pings."""
    start, end = silence
    during = [
        connection for connection in connections
        # One that was only completed after the silence may have waited for the connection to come back
        if start <= connection.time < end and (connection.error or connection.time + connection.latency / 1000 < end)
    ]
    if not during:
        return False
    return next((connection for connection in during if connection.time >= time), during[-1]).error is None


def pings_without_load(pings, now, loads):
    """The latest 60 seconds of pings that had their full time to be answered, without the time of speed tests."""
    end = now - REPLY_WAIT
    start = end - WINDOW
    for load in reversed(loads):
        load_end = end if load.end is None else min(load.end + SETTLE, end)
        if load_end > max(start, load.start):
            start -= load_end - load.start
    return [ping for ping in pings if start < ping.sent <= end and not under_load(loads, ping.sent)]


def summarize(reports, web_reports, now, loads=()):
    """The `all` averages, and whether ping is blocked. The averages are None if there is nothing to base them on.

    `loads` are the times of speed tests.
    """
    reports = [report for report in reports if report.stats]
    if not reports:
        return None, None
    connections = {report.site: report.connections for report in web_reports}
    silences = {report.site: find_silences(report.pings, now) for report in reports}

    def is_down(site, time): # Neither answers pings nor accepts web connections
        return any(start <= time < end and not worked_without_ping((start, end), connections.get(site, ()), time) for start, end in silences[site])

    def is_silent(site, time):
        return any(start <= time < end for start, end in silences[site])

    def most_are_up(time):
        return 2 * sum(is_down(site, time) for site in silences) < len(reports)

    if all(report.down and not may_be_load(loads, report.since, now) for report in reports): # Known at once, although the last 60 seconds still have replies
        return (None, True) if most_are_up(now) else (Summary(100, None, None), False)

    results = []
    for report in reports:
        counted = [
            ping for ping in (pings_without_load(report.pings, now, loads) if loads else decided_pings(report.pings, now))
            if ping.answered or not is_silent(report.site, ping.sent)
            or is_down(report.site, ping.sent) and not most_are_up(ping.sent)
        ]
        if counted:
            results.append(statistics_of(counted))
    if sum(result.pings for result in results) < MIN_PINGS: # Ping was blocked until just now
        return None, True

    def average(name): # Each site counts equally, or less if only a part of its minute is counted
        values = [(getattr(result, name), result.pings) for result in results if getattr(result, name) is not None]
        return sum(value * pings for value, pings in values) / sum(pings for _, pings in values) if values else None

    return Summary(average("loss"), average("latency"), average("jitter")), False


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
