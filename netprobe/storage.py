"""Keeps small files in the data folder, which is a Docker volume, so that they survive a restart or an update.

Saving happens in its own thread, as a slow disk or SD card can take seconds and would hold up the pings.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

from netprobe.jobs import start_thread

log = logging.getLogger(__name__)

FOLDER = "/data"


class Storage:
    def __init__(self, folder=FOLDER, start=start_thread):
        self.folder, self.start = Path(folder), start
        self.lock = threading.Lock() # For the two below
        self.waiting = {} # File name: content
        self.saving = False
        self.writing = threading.Lock()
        self.protected = set() # Files that couldn't be read, and so mustn't be replaced
        self.failed = False
        self.usable = self.folder.is_dir()
        if not self.usable:
            log.warning("There is no folder %s, so the outages are forgotten when Netprobe restarts. Add a volume for it to keep them", folder)
        elif not os.path.ismount(self.folder):
            log.warning("The folder %s isn't a volume, so the outages are forgotten when the container is updated. Add a volume for it to keep them", folder)

    def load(self, name, read):
        """Returns what `read` makes of the file's content, or None without a usable file."""
        path = self.folder / name
        try:
            return read(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except OSError as error:
            log.error("%s can't be read, so it's left alone and nothing new is saved in it: %s", path, error)
            self.protected.add(name)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            aside = path.with_name(f"{name}.damaged-{int(time.time())}")
            log.error("%s is damaged, so it's kept as %s and a new one is started: %s", path, aside.name, error)
            try:
                path.replace(aside)
            except OSError:
                self.protected.add(name)
        return None

    def save(self, name, content):
        if not self.usable or name in self.protected:
            return
        with self.lock:
            self.waiting[name] = json.dumps(content, indent=1)
            if self.saving:
                return
            self.saving = True
        self.start(self.work)

    def work(self):
        while True:
            with self.lock:
                if not self.waiting:
                    self.saving = False
                    return
            self.write_waiting()

    def write_waiting(self):
        with self.writing:
            with self.lock:
                waiting, self.waiting = self.waiting, {}
            for name, text in waiting.items():
                try:
                    self.write(name, text)
                except OSError as error:
                    if not self.failed:
                        log.error("%s can't be saved: %s", self.folder / name, error)
                    self.failed = True
                else:
                    self.failed = False

    def write(self, name, text):
        # Written next to the old file first, so that a power cut can't leave half a file
        new = self.folder / f"{name}.new"
        with open(new, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        new.replace(self.folder / name)

    def close(self):
        """Saves what is still waiting before Netprobe stops."""
        if self.usable:
            self.write_waiting()
