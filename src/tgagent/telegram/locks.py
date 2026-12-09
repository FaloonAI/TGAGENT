"""Exclusive OS-level and in-process locks for Telegram session files (ADR-0008)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import TextIO

from tgagent.errors import AccountLockError

_IN_PROCESS_LOCK = threading.Lock()
_HELD_PATHS: set[Path] = set()


def _lock_nonblocking(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class AccountSessionLock:
    """Exclusive non-blocking lock protecting an account's MTProto session artifact."""

    def __init__(self, lock_path: Path, *, account_id: str = "default") -> None:
        self.lock_path = lock_path.expanduser().resolve()
        self.account_id = account_id
        self._handle: TextIO | None = None
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> AccountSessionLock:
        """Acquire the lock immediately or fail closed with :class:`AccountLockError`."""
        if self._acquired:
            return self

        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            with contextlib.suppress(OSError):
                self.lock_path.parent.chmod(0o700)

        with _IN_PROCESS_LOCK:
            if self.lock_path in _HELD_PATHS:
                raise AccountLockError(
                    f"Session lock already held in-process for account {self.account_id!r}: "
                    f"{self.lock_path}"
                )

            flags = os.O_CREAT | os.O_RDWR
            fd = os.open(self.lock_path, flags, 0o600)
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b" ")
                _lock_nonblocking(fd)
            except OSError as exc:
                os.close(fd)
                raise AccountLockError(
                    f"Session lock busy for account {self.account_id!r}: {self.lock_path}"
                ) from exc

            if sys.platform != "win32":
                with contextlib.suppress(OSError):
                    os.fchmod(fd, 0o600)

            handle = os.fdopen(fd, "r+", encoding="utf-8")
            metadata = {
                "account_id": self.account_id,
                "pid": os.getpid(),
                "acquired_at": datetime.now(UTC).isoformat(),
            }
            handle.seek(0)
            handle.truncate(0)
            handle.write(json.dumps(metadata))
            handle.flush()

            self._handle = handle
            self._acquired = True
            _HELD_PATHS.add(self.lock_path)
            return self

    def release(self) -> None:
        """Release the OS and in-process locks safely."""
        if not self._acquired:
            return
        with _IN_PROCESS_LOCK:
            _HELD_PATHS.discard(self.lock_path)
            handle = self._handle
            self._handle = None
            self._acquired = False
            if handle is not None:
                with contextlib.suppress(OSError):
                    _unlock_file(handle.fileno())
                with contextlib.suppress(OSError):
                    handle.close()

    def __enter__(self) -> AccountSessionLock:
        return self.acquire()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
