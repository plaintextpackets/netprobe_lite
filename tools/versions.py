"""Decides which names an image gets on Docker Hub. Used by the workflows release.yml and rebuild.yml.

    python tools/versions.py release v2.1.0   # The names for a new version
    python tools/versions.py newest 1         # The newest v1 tag, or nothing if there is none
"""
import re
import subprocess
import sys

STABLE = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
RELEASE = re.compile(r"v2\.\d+\.\d+(-beta\.\d+)?")


def newest(major, tags):
    """The highest released version, without betas."""
    versions = [tuple(map(int, match.groups())) for match in map(STABLE.fullmatch, tags) if match]
    versions = [version for version in versions if version[0] == major]
    return "v{}.{}.{}".format(*max(versions)) if versions else ""


def names(tag, tags):
    """Never "latest": existing v1 installs pull that automatically and mount v1 code over it."""
    if not RELEASE.fullmatch(tag):
        raise SystemExit(f"{tag} can't be released. Use a tag such as v2.1.0 or v2.1.0-beta.1.")
    exact = tag.removeprefix("v")
    is_newest = newest(2, [*tags, tag]) == tag # A late fix for an older version mustn't replace a newer one
    return [exact, "2"] if is_newest else [exact]


def main(command, value):
    # From GitHub, as the local copy may be older
    lines = subprocess.check_output(["git", "ls-remote", "--tags", "--refs", "origin"], text=True).splitlines()
    tags = [line.split("refs/tags/")[1] for line in lines]
    if command == "newest":
        print(newest(int(value), tags))
    elif command == "release":
        print("\n".join(f"plaintextpackets/netprobe:{name}" for name in names(value, tags)))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(*sys.argv[1:])
