# Changelog

## Unreleased

### Fixed

- On Docker Desktop, more and more DNS lookups failed the longer it ran, which lowered the score although the connection was fine. To get this fix, run `git pull` and then `docker compose restart`.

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
