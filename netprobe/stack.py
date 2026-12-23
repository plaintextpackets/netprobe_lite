"""Gives the Prometheus and Grafana containers their settings.

They are part of the image, and are written to a volume that the three containers share. That way
the compose file is the only file needed to install Netprobe.
"""

import logging
from pathlib import Path

log = logging.getLogger(__name__)

SOURCE = Path(__file__).parent / "stack_files"
FOLDER = "/etc/netprobe" # Also in compose.v2.yml and in the files themselves
EMPTY = ("alerting", "plugins") # Grafana logs an error if one of these is missing
READY = "/tmp/netprobe-ready" # Also in Dockerfile.v2


def write_files(folder=FOLDER):
    """Returns whether Prometheus and Grafana can start."""
    folder = Path(folder)
    if not folder.is_dir(): # Without the volume, the user runs their own Prometheus and Grafana
        return True
    try:
        for source in sorted(SOURCE.rglob("*")):
            target = folder / source.relative_to(SOURCE)
            if source.is_dir():
                make_folder(target)
            else:
                write(target, source.read_bytes())
        for name in EMPTY:
            make_folder(folder / "grafana/provisioning" / name)
    except OSError as error:
        log.error("The settings for Prometheus and Grafana can't be written, so they may not start or may be out of date: %s", error)
        return False
    return True


def make_folder(path):
    path.mkdir(exist_ok=True)
    path.chmod(0o755) # Prometheus and Grafana run as other users


def write(path, content):
    if path.exists() and path.read_bytes() == content:
        return
    new = path.with_name(f"{path.name}.new") # Prometheus and Grafana mustn't see half a file
    new.write_bytes(content)
    new.chmod(0o644)
    new.replace(path)


def set_ready(ready, path=READY):
    """The compose file starts Prometheus and Grafana once Netprobe is ready."""
    try:
        if ready:
            Path(path).touch()
        else:
            Path(path).unlink(missing_ok=True)
    except OSError as error:
        log.error("%s can't be changed: %s", path, error)
