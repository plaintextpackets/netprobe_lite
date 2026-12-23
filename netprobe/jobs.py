"""Runs something again and again in its own thread, so that waiting for it doesn't hold up anything else."""

import errno
import math
import queue
import ssl
import threading


class NotPossible(Exception):
    """This computer itself refuses, which says nothing about the connection or the server."""


REFUSED = {errno.EPERM, errno.EACCES, errno.EMFILE, errno.ENFILE, errno.ENOMEM}


def reason_for(error):
    """A short text for the log. Raises NotPossible if the error is this computer's own."""
    reason = getattr(error, "strerror", None) or str(error) or type(error).__name__
    # The numbers of SSL errors have another meaning. A wrong certificate has the same one as EPERM
    if isinstance(error, OSError) and not isinstance(error, ssl.SSLError) and error.errno in REFUSED:
        raise NotPossible(reason)
    return reason


def start_thread(work):
    threading.Thread(target=work, daemon=True).start() # Daemon, so that a hanging one can't delay stopping


class Job:
    """work() must return its result and not raise an error. It never runs twice at the same time."""

    def __init__(self, work, interval, first, start=start_thread):
        self.work, self.interval, self.next_run, self.start = work, interval, first, start
        self.started = None # Of the run that hasn't finished yet
        self.last_run = -math.inf
        self.results = queue.SimpleQueue()

    def step(self, now):
        """Starts the next run if it's due. Returns when the last run started and its result, once, or None."""
        finished = None
        while not self.results.empty():
            started, result = self.results.get()
            if started == self.started: # Otherwise it was forgotten
                self.started, finished = None, (started, result)
        if self.started is None and now >= self.next_run:
            # The next whole interval, so that a delay doesn't add up and isn't made up for
            self.next_run += self.interval * (math.floor((now - self.next_run) / self.interval) + 1)
            self.started = self.last_run = now
            self.start(lambda: self.results.put((now, self.work())))
        return finished

    def forget(self):
        """Ignores the run that hasn't finished, for example because the computer slept in the meantime."""
        self.started = None
