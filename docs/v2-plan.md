# Netprobe v2 plan

Status: draft. Items marked **agreed** are settled, the rest are proposals.

## Why

- Six containers and a full git clone are needed to run a small tool, which breaks on Portainer, QNAP and similar (#19, #29, #48)
- Redis only passes one value between two scripts
- Probes run for about 5 seconds and then sleep for 30, so short outages are missed
- Limited to five sites and four DNS servers

## Design

- One Python container runs the probes, keeps results in memory and serves `/metrics`. Prometheus and Grafana OSS stay, giving three containers in total
- Ping continuously rather than in bursts, with "down" as a real state
- Optional ping of the user's router, to tell home network problems from ISP problems
- One validated YAML config, with any number of sites and DNS servers. Each DNS server can have its own port, 53 by default (#56). Existing `.env` files keep working
- Code is inside the image, and one compose file is all that's needed to install
- Current metric names are kept throughout v2, so history and external Grafana setups survive
- Better default sites. amazon.com didn't answer pings when tested in December 2026

### Speed test (agreed)

- Optional and off by default, about every 6 hours when enabled
- Runs as a separate process with a timeout, so it can't disturb the probes
- A failed test is recorded as failed, never as 0
- Ping results taken during a test are marked and left out of the score
- Not part of the score by default. #71 can be an opt-in later
- LibreSpeed is the first provider to try, replacing `speedtest-cli`
- Trial before the beta: a week on several connections, including one above 1 Gbps. If it often fails or reads well below a manual test, remove the feature and recommend Speedtest Tracker

## Repo and releases

- Same repo. Build on a `next` branch while `master` stays on v1, then merge at release
- Publish as `:2` and `:2.x.y`, never `:latest`
- Publish only from a version tag, after the maintainer approves
- Weekly image rebuild and Dependabot. GitHub turns off scheduled workflows after 60 days without repo activity, so failures to run need an alert

## Order of work

1. v1.4.4: outage fixes, tests, CI and release pipeline
2. Core: probes, config and metrics, with tests
3. Packaging: compose file, dashboard and migration guide, then a beta
4. Agents: issue triage (labels and draft replies only), bug fix PRs on request, PR review, weekly dependency PRs. None of them can merge, release or access publishing credentials

## Open questions

- License. The README says non-commercial but there is no LICENSE file. Settle this before accepting outside code. PolyForm Noncommercial is the closest standard match, MIT or AGPL would allow commercial use and may need contributors' consent
- Working with Bouni, whose fork (https://github.com/Bouni/netprobe) already has a single container, YAML config and LibreSpeed
- Traceroute hop counts, prototyped in May 2024 but not finished
