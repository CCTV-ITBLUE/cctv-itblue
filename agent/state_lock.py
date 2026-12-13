"""Exclusive ownership of a probe state directory."""

import sys


class ProbeBusy(RuntimeError):
    """Another process (or another open probe) holds this state directory."""


if sys.platform == "win32":
    import msvcrt

    def _lock_file(stream):
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock_file(stream):
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _lock_file(stream):
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_file(stream):
        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class DirectoryLock:
    """Exclusive, non-blocking lock on a state directory for the lifetime of the probe.

    The operating system drops it when the process ends, however it ends, so a crash never
    leaves a stale lock behind. The lock file itself is never removed and carries no data.
    """

    def __init__(self, path):
        self._stream = open(path, "ab")  # held until release()
        try:
            _lock_file(self._stream)
        except OSError:
            self._stream.close()
            self._stream = None
            raise ProbeBusy("The probe state directory is in use by another probe") from None

    def release(self):
        stream, self._stream = self._stream, None
        if stream is None:
            return
        try:
            _unlock_file(stream)
        except OSError:
            pass  # closing the handle releases the lock anyway
        finally:
            stream.close()
