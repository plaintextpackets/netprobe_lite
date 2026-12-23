# Changelog

## v2.0.0-beta.1

The first test version of v2. **It isn't for everyone yet:** you only get it if you follow [Try the beta](docs/upgrade-to-v2.md#try-the-beta). Please report problems in an issue.

### Added

- Pings every site once a second without breaks, so outages of 10 seconds or more are noticed
- A list of outages with their likely cause: your home network, your provider, DNS or the sites
- A new dashboard that says whether your internet is OK, where the problem is and what it's good enough for. It also works on a phone
- A report of the last 30 days that you can print for your provider
- Tells a site that blocks ping from one that is down
- `config.yml` for settings, with any number of sites and DNS servers. An `.env` from v1 keeps working
- Optionally pings your router, to tell problems at home from problems with your provider

### Changed

- The code is in the Docker image, so you only need `compose.yml`, and updates only need `docker compose pull`
- Three containers instead of six
- History is kept for a year instead of 30 days

### Fixed

- On Docker Desktop, more and more DNS lookups failed the longer it ran

### Removed

- The speed test. Docker Desktop limits the speed that a container reaches, so the results were misleading. Use one in your browser

## Unreleased

### Added

- A `LICENSE` file, the PolyForm Noncommercial License 1.0.0. Netprobe is still free for non-commercial use, and commercial use still needs permission
- A guide for contributors

## v1.4.4

**Your score may drop after upgrading.** Earlier versions ignored any site that was completely unreachable, so outages were missing from the data. They are now counted.

To upgrade, run `git pull` as well as `docker compose pull`. The fixes are in the code, not only in the Docker image.

### Fixed

- Sites that don't respond, or whose name can't be resolved, are recorded as 100% packet loss instead of being ignored
- A total outage scores 0 instead of crashing and leaving a gap in the graphs (#51)
- Packet loss is read correctly when ping also reports errors
- Results no longer expire while the connection is down
- The speedtest container no longer restarts constantly when the speed test is disabled (#53, #64)
- The presentation container no longer crashes when Redis isn't ready (#58)

### Changed

- If fewer than half of the sites are down, they are left out of the score and the averages, as the fault is most likely theirs
- Rebuilt the Docker image with up to date dependencies, which clears all known fixable high and critical vulnerabilities at the time of release (#65)

### Added

- Automated tests, image scanning and a release pipeline
