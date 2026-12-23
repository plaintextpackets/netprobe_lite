# Netprobe v2 plan

Status: design confirmed by the maintainer in December 2026. Steps 1 to 15 are built, and the speed test is on trial. Items under [To settle while building](#to-settle-while-building) are still open.

## Why

- Six containers and a full git clone are needed to run a small tool, which breaks on Portainer, QNAP and similar (#19, #29, #48)
- Redis only passes one value between two scripts
- Probes run for about 5 seconds and then sleep for 30, so short outages are missed
- Limited to five sites and four DNS servers
- The dashboard shows numbers but doesn't say whether the connection is OK, or whose fault a problem is

## Design

### Install and upgrade

- One Python container runs the probes, keeps results in memory and serves `/metrics`. Prometheus and Grafana stay, giving three containers in total
- Code is inside the image, and one compose file is all that's needed to install. The Netprobe container writes the Prometheus and Grafana settings to shared volumes, so no other files are needed
- Grafana changes from the Enterprise image to the open source one
- History and Grafana logins survive an upgrade: the compose project name, volume names, metric names, and `job` and `instance` labels stay the same
- Prometheus keeps a year of data instead of 30 days

How the image and compose file work, settled in step 11:

- `compose.yml` is the file that users download. The v1 files were removed from `next` in step 14, and are on `master` and in the v1 tags
- Netprobe reads `config.yml` or `.env` from the folder with the compose file. That folder may be a v1 clone, so no code is ever loaded from it. Where a folder can't be used, as in some Portainer setups, that line can be removed and the settings entered in the compose file
- Four volumes: `data` for the outages, `settings` for the files that Netprobe writes for Prometheus and Grafana, and the two from v1
- Those files are written at every start. Prometheus and Grafana wait for them the first time. Prometheus notices a later change within 30 seconds, and Grafana notices a changed dashboard. A changed Grafana data source needs a restart of Grafana
- A mistake in `config.yml` on the first install means that Prometheus and Grafana aren't started, and `docker compose logs netprobe` says what to fix
- Prometheus asks `netprobe:5000` for the results, but keeps v1's `instance` label. A leftover v1 container can therefore never be mistaken for v2
- Results are collected every 15 seconds instead of 30, as v2 also notices short outages
- The image isn't pulled on every `docker compose up`, as it was in v1. Updating is `docker compose pull` and `docker compose up -d`
- Prometheus and Grafana have no fixed version, as in v1. An older Grafana can't be relied on to open the data of a newer one
- `tests/stack_check.py` installs v2 in an empty folder, simulates outages and checks Prometheus and Grafana. CI runs it for every pull request

How the upgrade works, settled in step 13:

- [upgrade-to-v2.md](upgrade-to-v2.md) is the guide: stop v1, keep its `compose.yml` under another name, download the new one, and start it in the same folder
- v1's Redis, speed test and presentation containers keep running if v1 isn't stopped first, and the speed test keeps using data. The guide therefore has both `docker compose down` and `--remove-orphans`, and either one is enough
- Going back works too, even to the Prometheus and Grafana versions of early 2024. But v1 deletes everything older than 30 days, and v2 everything older than a year, unless the user changes that before starting. The guide says so
- The dashboards find their data source through a hidden variable, instead of having the bundled one's ID in them. In someone's own Grafana, every panel was empty
- The address of Docker's gateway can change in an upgrade. People with Pi-hole on the same computer may have entered it as their DNS server
- Installs from before v1.2.1 have the folder's name in their volume names. The guide explains how to keep using those. That, Portainer and real folders on Linux haven't been tried
- `tests/upgrade_check.py` upgrades v1 with the versions of early 2024, goes back, and upgrades again without stopping v1 first. It checks the history, a changed password, the user's own dashboard and an edited `.env`. CI runs it for every pull request

### Settings

- One validated YAML file, `config.yml`. A mistake in it stops Netprobe with a message that says what to fix
- If there is no `config.yml`, the old `.env` is used. The two are never mixed. With neither, the defaults apply
- The old setting names also work as environment variables in the compose file, for Portainer users who can't easily add a file. They count as part of the old settings, so `config.yml` replaces them too. If a setting is in both, the compose file wins over `.env`, as in v1
- An old `.env` that worked in v1 keeps working. Score weights that don't add up to 1 give a warning, and an enabled speed test keeps its interval
- Any number of sites and DNS servers. Each DNS server can have its own port, 53 by default (#56)
- Default sites: google.com, cloudflare.com, facebook.com, microsoft.com, apple.com. They all answered pings when tested in December 2026, amazon.com didn't. Existing users keep their own list

### Measurements

On by default:

- Ping each site once a second. Loss, latency and jitter cover the last 60 seconds
- A site is down after 10 seconds without a reply, and has its own up/down metric
- Web connection time: a small secure connection to each site. If pings fail but this works, ping is being blocked and it isn't an outage
- Ping by address, such as 1.1.1.1, to tell a lost connection from failed name lookups
- DNS failures are counted separately. `DNS_Stats` still reports 5000 for a failed lookup, as in v1
- Outages: start, length and likely cause, recorded by Netprobe

How pings work, settled in step 5:

- Python sends the pings itself, without the `ping` program or a new dependency. It uses a ping socket that needs no permissions, which Docker 20.10 and later allow, and falls back to one that needs `NET_RAW`, which Docker grants by default. Only an older Docker with that permission removed can't ping, and Netprobe then reports nothing and logs why
- Tested on amd64, and on arm64 and arm/v7 through emulation only. Older Docker was simulated by turning off the first kind of socket
- A ping without a reply within 5 seconds is lost. A later reply doesn't change that, but shows that the site is up
- The 60 second window ends 5 seconds ago, so that every ping in it had its full time to be answered. Including newer ones would make loss look too low
- Nothing is reported until 20 results exist, about 25 seconds after starting. With fewer, one lost ping would look like a serious problem. The up/down state is known sooner
- Names are looked up again every 5 minutes, and every 10 seconds after a failure or while the site is down. The address only changes if the DNS server no longer lists it, or if the site is down and has another one
- If a lookup fails for a site that already has an address, that address is still pinged and its results count, as the connection may be fine. The failed lookup is kept separately for steps 6 and 9. A site that never had an address has 100% loss
- A name that the DNS server answers with 0.0.0.0, as ad blockers do, counts as not found. Pinging that address would reach Netprobe's own container
- After a pause of more than 5 seconds, such as the computer sleeping, the time in between is unknown and not an outage. Each site is neither up nor down until it replies, or doesn't for 10 seconds
- Each ping is kept in memory for 5 minutes, for steps 7 and 9

How DNS tests work, settled in step 6:

- Each server is asked for the test site's address every 10 seconds, without holding up the other servers or the pings. v1 asked about every 35 seconds, so a short DNS outage could be missed
- As in v1, a lookup fails if there is no usable answer within 5 seconds, there is no second attempt, and the result is always the latest lookup. A name that doesn't exist counts as a failure too
- Total and failed lookups are counted per server since Netprobe started. Step 7 publishes them as a new metric, and turns a failed lookup into 5000 in `DNS_Stats`
- Whether the server answered at all is kept, for step 9. A router that answers with an error can be reached, so the fault is further away
- If Netprobe's own computer refuses to do the lookup, or was asleep, nothing is reported
- Each lookup is kept in memory for 5 minutes

How the score and `/metrics` work, settled in step 7:

- Results are served on port 5000, as in v1. For the same results, the metrics and the score are the same as v1's
- The rule about fewer than half of the sites being down is applied to each lost ping, not to the whole 60 seconds. A ping is left out of the score and the `all` averages if its site was silent for 10 seconds or more while more than half of the sites were answering. So one site that goes down or comes back never dents the score, not even in its first seconds. Its own metrics still show the loss
- Shorter losses at one site count as normal packet loss
- When every site is down, the score is 0 and the `all` loss is 100% at once, as in v1. After a total outage ends, its lost pings lower the score until they are more than 60 seconds old
- Without a DNS result, for example just after the computer slept, DNS takes nothing off the score. A failed lookup does, as in v1
- New metrics: `Site_Up{target}` is 1 or 0. `DNS_Lookups_total{server}` and `DNS_Failures_total{server}` count since Netprobe started
- `Speed_Stats` came with the speed test in step 15

How web connections and blocked pings work, settled in step 8:

- Netprobe makes a secure connection to each site every 30 seconds, and every 10 seconds while the site doesn't answer pings. The first of those comes after 4 seconds of silence, so that the result is there before the site counts as down
- The connection must complete and the certificate must be valid. Docker Desktop accepts plain connections itself, even without internet, and a provider's login page can answer for any site. The image therefore needs CA certificates (step 11)
- A site that doesn't answer pings but accepts a connection isn't down, and is left out of the score and the `all` averages. If that leaves no sites, there is no score and `Ping_Blocked` is 1. The maintainer chose this over showing 0
- If the internet goes down while ping is blocked, the score goes to 0 once the web connections fail as well, which takes up to about 15 seconds
- 1.1.1.1 and 8.8.8.8 are pinged as well. They aren't part of the score, and are there for step 9 to tell a lost connection from failed name lookups
- New metrics: `Web_Up{target}`, `Web_Connection_Time{target}` in milliseconds without the name lookup, `Address_Up{target}` and `Ping_Blocked`

How outages work, settled in step 9:

- There is an outage when half or more of the sites are down, or when the user's own DNS server fails twice in a row. A DNS server that hasn't worked since Netprobe started doesn't count, as the setting is more likely wrong
- The likely cause is `connection` (nothing can be reached), `dns` (name lookups fail, but the connection works) or `sites` (most sites are down, but something else can be reached). If it changes, the most serious one counts. Step 10 splits `connection` further
- An outage starts with the last reply before it, not when it is noticed. Those shorter than 10 seconds aren't noticed
- The list is kept in `/data/outages.json`, for which the compose file needs a volume (step 11). Without one, Netprobe works but forgets the list, and says so in the log. It keeps 400 days
- Time in which nothing could be measured for a minute or more is listed as unknown, for example when Netprobe wasn't running or the computer slept. An outage that this interrupts is marked as having no known end, and what follows is a new outage without a known start
- If the power fails, the end of the last run is known to within a minute
- A Raspberry Pi has the wrong time after a power cut until the internet is back. Until the connection has worked for 10 minutes, a change of the clock also corrects what was noted since the start
- A damaged file is kept under another name, and saving never holds up the pings
- New metrics: `Internet_Up` is 0 during any outage, and `Outage_Cause{cause}` shows the likely cause. How the dashboard gets the list itself is for step 12

How the router ping works, settled in step 10:

- It is off until the user enters the router's address in `config.yml`. The old settings have no place for it
- When the connection is lost, the cause is `home` if the router doesn't answer either, and `provider` if it does. It stays `connection` without a router address, or if the router hasn't answered since Netprobe started, as some routers never answer pings. The log then says to check the address
- The cause is decided in the first seconds after the connection is lost. Restarting the router during an outage of the provider doesn't turn it into a problem at home
- New metrics: `Router_Up` and `Router_Stats{type}`, with the latency, loss and jitter to the router. They aren't part of the score, and don't exist without a router address

Optional:

- Router ping, to tell home network problems from provider problems. Off until the user enters the router's address, as Docker can't reliably find it
- Latency under load, measured during a speed test. Added only if the speed test passes its trial

Rules:

- Current metric names and labels are kept throughout v2, so history and external Grafana setups survive. New measurements get new metrics
- The score keeps the v1 formula. New measurements aren't part of it
- The measurement decisions in `CLAUDE.md` still apply, including leaving out sites that are down when they are fewer than half

Not included: traceroute hop counts, IPv6, Wi-Fi signal, modem statistics and public IP tracking.

### Speed test

- Optional and off by default, about every 6 hours when enabled
- Runs as a separate process with a timeout, so it can't disturb the probes
- A failed test is recorded as failed, never as 0
- Ping results taken during a test are marked and left out of the score
- Not part of the score by default. #71 can be an opt-in later
- LibreSpeed is the first provider to try, replacing `speedtest-cli`. Its command line tool is LGPL-3.0, so ship it as a separate program with its license
- Trial before the beta: a week on several connections, including one above 1 Gbps. If it often fails or reads well below a manual test, remove the feature and recommend Speedtest Tracker

How the speed test works, settled in step 15. Whether it stays is still open:

- It runs LibreSpeed's own program, version 1.0.15, which chooses a nearby test server itself. The image has the unmodified program with its licenses and where to find its source code. The checksums are in the `Dockerfile`, so a new version has to be entered by hand
- A test downloads and uploads for 10 seconds each. With the choice of a server that takes up to about 45 seconds, and it is stopped after 2 minutes
- It uses about 1.25 MB for every Mbps of download speed and the same for upload: 2.5 GB per test at 1 Gbps both ways
- The first test comes 2 minutes after the start. The time of the last one is kept in `/data/speed_test.json`, so restarts don't cause extra tests. It waits until the connection has worked for 2 minutes, and doesn't start during an outage. A DNS server that fails now and then only delays it
- During a test, the score and the `all` averages use the 60 seconds before it, and afterwards they leave its time out. The metrics of each site still show the effect
- Trouble that starts during a test only counts as an outage if it lasts 30 seconds or goes on after the test. It then has its real start
- Results are `Speed_Stats{direction}` in bits per second, as in v1. After a failed test they are missing, and `Speed_Test_Success` is 0. Also new: `Speed_Test_Time`, `Speed_Test_Running`, `Speed_Tests_total` and `Speed_Test_Failures_total`. None of them exist while the speed test is off
- The program's output has the user's public address, so it is never logged or kept. Sharing results with LibreSpeed is off
- The dashboard has a collapsed row for it, and marks the time of tests in the graphs

First trial, on 23 December 2026, on a 1 Gbps connection:

| Measured from | Download |
|---|---|
| Speedtest.net, in the user's browser | About 1 Gbps |
| Windows, from the LibreSpeed server in New York | 890 to 950 Mbps |
| A container on the same computer, from the same server | 190 to 220 Mbps |
| The LibreSpeed program in a container | 184 to 199 Mbps |
| From Windows to a container on it, without internet | 185 Mbps |

So the limit is the network of Docker Desktop (4.28 on Windows 10), not LibreSpeed. No program in a container can get around that. The log, `config.example.yml` and the dashboard therefore warn people with Windows or a Mac. The trial has to continue on Linux, where Docker has no such layer.

### Dashboard

Stays in Grafana, refreshes itself, and is arranged by the questions people ask:

1. Is my internet OK now? A plain status with the score
2. Where is the problem? Home network, provider, DNS and sites. Home network shows "Not set up" without a router address
3. What is it good enough for? Video calls, gaming and streaming, labelled as estimates. Streaming needs the speed test
4. What happened? A timeline of good, poor and down periods, and a list of outages with the likely cause
5. Is there a pattern? Latency by hour and day
6. Details: the v1 graphs, collapsed, with help text in tooltips

How the dashboard works, settled in step 12:

- Netprobe works out the answers itself, in `netprobe/ratings.py`, and Grafana only shows them as words. The limits are then in one place, are tested, and also work in someone's own Grafana. New metrics: `Connection_Status`, `Area_Status{area}` and `Activity_Rating{activity}`
- The connection is good with a score of 80% or more, poor below that, and down during any outage. While ping is blocked it says that it works, without a rating
- Video calls are good up to 1% loss, 150 ms latency and 30 ms jitter, and fair up to 3%, 300 ms and 50 ms. Gaming is good up to 1%, 50 ms and 15 ms, and fair up to 2%, 100 ms and 30 ms
- A poor connection is put down to the home network if the router itself is slow (above 1% loss, 20 ms or 10 ms jitter), and otherwise to the provider. Without a router address it says that it can't tell
- The list of outages is a metric, `Outage_Length{start,cause,state}`, for the latest 50. That needs no plugin, and starts and causes that are corrected later show up correctly
- The page is one column on a phone, where the table must fit without scrolling sideways and the words must fit in their tiles
- Current values always come from the last seconds. Grafana's last point on a line of 24 hours can be minutes old, and would show a healthy connection at the start of an outage
- Streaming is left out until the speed test exists (step 16)
- `tests/test_dashboard.py` checks that every query finds a metric, and that the words and limits on the page match the code

A separate provider report covers 30 days: uptime, outages and worst hours.

How the report works, settled in step 12:

- It is a second Grafana page, `/d/provider-report`, with a button on the dashboard. That opens it without Grafana's menus and in light colors, ready to print or save as a PDF
- Netprobe adds up the outages from its own list and publishes `Report_Measured_Time`, `Report_Outages{cause}`, `Report_Time_Down{cause}` and `Report_Longest_Outage{cause}`. The totals are therefore exact, even with more than the 50 outages that are listed
- `outages.json` also has the time at which Netprobe first measured anything. Uptime is the share of the measured time, so time without measurements counts neither as up nor as down, and the page shows how much was measured
- Uptime includes outages of every cause. They are split by likely cause next to it, so that problems at home aren't blamed on the provider. Without a router address, a lost connection is shown as "Can't tell"
- Worst hours and the charts by hour leave outages out, as those are listed already. They also cover the history from v1, but outages from before v2 aren't in the list or the uptime
- Each hour is shown by the time at which it starts
- When printing, Grafana puts all panels below each other and keeps their width on the screen. The report is therefore one narrow column. Only panels that have been on the screen are printed, so the button says to scroll to the end first. On A4, a chart can fall across the page break

## License and contributions

- PolyForm Noncommercial 1.0.0, which matches what the README already promises
- `CONTRIBUTING.md` says that contributions come in under that license and that the maintainer may relicense them later
- Bouni suggested much of this design in #66, and their fork (https://github.com/Bouni/netprobe) already has a single container, YAML config and LibreSpeed. Thank them on #66 and credit them in the release notes
- The fork carries the same non-commercial terms as our README. Credit anything reused from it. Its probe and score code lacks the v1.4.4 outage fixes, so don't copy that

## Repo and releases

- `master` stays on v1. v2 is built on `next`, which becomes `main` and the default branch at release. New clones then get v2, and existing users upgrade when they choose
- v1 gets security and serious bug fixes for 12 months after v2.0.0, and no new features
- Publish as `:2` and `:2.x.y`, never `:latest`
- Publish only from a version tag, after the maintainer approves
- Weekly image rebuild and Dependabot. GitHub only runs scheduled workflows from the default branch, so after the switch `main` must also rebuild v1. It also turns them off after 60 days without repo activity, so failures to run need an alert

How releases work, settled in step 14:

- [releasing.md](releasing.md) has the instructions, and the settings that the maintainer makes on GitHub
- A `v2.` tag publishes the exact version, and also `:2` if it is the newest one that isn't a beta. The release workflow on `next` can't publish v1 or `:latest`. v1 is still released from `master`, which has its own
- New versions always need the maintainer's approval. The maintainer chose to let weekly rebuilds of released versions publish without it, after the container tests
- A rebuild uses the code of the newest tag, and only replaces `:latest` and `:2`. Exact versions stay as they were
- The vulnerability scan comes after publishing a rebuild. An image with some fixes is better than last week's with none
- A failed rebuild opens an issue. A rebuild that GitHub has turned off can't report itself, so an outside monitoring service can be used for that. It is optional
- Dependabot opens weekly pull requests for `main`, and for v1 on `master` without new major versions
- Until `main` is the default branch, neither rebuilds nor Dependabot run
- v1's image and its container check have the same file names in its tags as v2's, so a rebuild treats both the same
- CI no longer tests v1 on `next`. Pull requests into `master` still do
- `tests/v1_metrics.py` has a copy of v1's score, so that the tests still compare v2 with it

## Order of work

Each step is one small pull request into `next` with its own tests, unless it says otherwise. v1.4.4 is done.

### Groundwork

1. On `master`: add `LICENSE` and `CONTRIBUTING.md`, and update the README's license section
2. Reply to Bouni on #66 and close it, once the maintainer approves the text
3. Create and protect `next`, and run CI on it

### Core

4. Settings: `config.yml` with validation, falling back to `.env`. Test with the v1 `.env` as shipped
5. Ping: one a second per site, with the 60 second window and the down state. Check first that it works in Docker on amd64, arm64 and arm/v7
6. DNS: any number of servers, custom ports and failure counts
7. Score and `/metrics`: v1 names, labels and rules, with a test that compares them with v1
8. Web connection time and ping by address
9. Outage detection and likely cause
10. Router ping

### Packaging

11. The image and the single compose file, tested with simulated outages as in v1
12. Dashboard, then the provider report
13. Upgrade from v1: test that history, logins and an edited `.env` survive, and write the guide. Include people who use bind mounts or their own Grafana
14. Release pipeline for `:2`, with weekly rebuilds of v1 and v2

### Speed test

15. LibreSpeed as a separate process, then the trial. The maintainer decides whether it stays
16. If it stays: latency under load and the streaming rating

### Release

17. Beta, published as a `:2.0.0-beta.x` tag only
18. v2.0.0: publish `:2`, make `main` the default branch, and update the README and the video's description

### After v2

19. Agents: issue triage (labels and draft replies only), bug fix PRs on request, PR review, weekly dependency PRs. None of them can merge, release or access publishing credentials

## To settle while building

- Step 15: the week of trials on Linux, with one connection above 1 Gbps. Then decide whether the speed test stays, and whether it should refuse to run on Docker Desktop
- Docker Desktop loses some lookups at 8.8.8.8: 9 of 40 in a container and none of 40 from Windows at the same time. Two in a row count as a DNS outage, and 8.8.8.8 is the default for the user's own server, so v2 reports short outages that aren't real

- Step 18: the README and the bug report form still describe v1. The upgrade guide links to `compose.yml` on `main`
- Step 17: the release workflow for v2 has never run, and neither has the weekly rebuild. The beta is the first real test of the former
- Step 18: set up the environment `rebuild` before `main` becomes the default branch, then start a rebuild by hand
- LibreSpeed's program isn't covered by Dependabot. Look for new versions before each release
