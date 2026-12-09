#!/usr/bin/env python
"""Container entrypoint: prepare the data directory, then drop privileges.

Exists because of two facts about managed platforms that a plain ``USER`` line in
a Dockerfile cannot satisfy:

1. **A platform-attached volume arrives owned by root.** Railway, Fly and friends
   mount the volume after the image is built, so the ``chown`` baked into the
   image applies to an empty directory that the mount then hides. A container
   that starts as a non-root user simply cannot write to it. The fix is to start
   as root, take ownership of the mount, and *then* become the unprivileged user
   — which is what this script does, in that order.

2. **There is no terminal to log in from.** Telegram sign-in is interactive: it
   needs a code from another device, and there is nowhere to type one. So the
   session is created once on a machine that does have a terminal and delivered
   here as ``TGAGENT_SESSION_B64``. This script materialises it into the volume
   on first boot, after which the volume is the source of truth and the variable
   is ignored.

Written in Python rather than shell because the image already has a Python and
does not have ``gosu`` — and because ``os.setuid`` is a more honest way to drop
privileges than hoping the right helper binary is installed.

It is a no-op when already running unprivileged, so it is safe to use as the
entrypoint everywhere, not only on a platform that needs it.
"""

from __future__ import annotations

import base64
import binascii
import os
import stat
import sys
from pathlib import Path
from typing import Any

try:
    import pwd as _pwd
except ImportError:  # pragma: no cover - Windows unit test hosts
    _pwd: Any = None

RUN_AS = os.environ.get("TGAGENT_RUN_AS", "tgagent")
DATA_DIR = Path(os.environ.get("TGAGENT_DATA_DIR", "/data"))
SESSION_B64_VAR = "TGAGENT_SESSION_B64"
SESSION_ENC_VAR = "TGAGENT_SESSION_ENC"
ALLOW_LEGACY_B64_VAR = "TGAGENT_ALLOW_LEGACY_SESSION_B64"

#: Every Telethon session is a SQLite database. Checking the magic catches the
#: single most likely mistake — a truncated or re-wrapped copy-paste — at boot,
#: with a clear message, instead of as a confusing Telethon error later.
SQLITE_MAGIC = b"SQLite format 3\x00"


def log(message: str) -> None:
    # stderr, unbuffered: this runs before the application's logging exists, and
    # a platform's log viewer should show it interleaved correctly regardless.
    print(f"entrypoint: {message}", file=sys.stderr, flush=True)


def die(message: str) -> None:
    log(f"error: {message}")
    raise SystemExit(1)


def resolve_account() -> tuple[int, int] | None:
    """The uid/gid to run as, or ``None`` to stay as we are."""
    if RUN_AS in ("", "root", "0"):
        return None
    if _pwd is None:
        die("pwd module is required to resolve non-root user on POSIX")
    try:
        entry = _pwd.getpwnam(RUN_AS)
    except KeyError:
        die(f"no such user {RUN_AS!r} in the image")
    return entry.pw_uid, entry.pw_gid


def take_ownership(path: Path, uid: int, gid: int) -> None:
    """Make *path* usable by the unprivileged user.

    The recursive walk runs only when the directory itself was owned by someone
    else, which is the first-boot case on a fresh platform volume. On every later
    boot the top-level owner is already correct and the walk is skipped — worth
    caring about, because the tree can hold a lot of downloaded media and a
    recursive chown of it on every restart is pure latency.
    """
    path.mkdir(parents=True, exist_ok=True)
    info = path.stat()
    already_ours = info.st_uid == uid and info.st_gid == gid

    os.chown(path, uid, gid)
    # 0700: the directory holds the session file, which is a live credential.
    path.chmod(stat.S_IRWXU)

    if already_ours:
        return

    log(f"taking ownership of {path} (first boot on this volume)")
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            target = Path(root) / name
            try:
                os.chown(target, uid, gid, follow_symlinks=False)
            except OSError as exc:  # pragma: no cover - platform-specific
                log(f"warning: could not chown {target}: {exc}")


def install_session(session_dir: Path) -> None:
    """Write the session from the environment, if one was supplied and none exists."""
    enc_value = os.environ.get(SESSION_ENC_VAR, "").strip()
    b64_value = os.environ.get(SESSION_B64_VAR, "").strip()
    if not enc_value and not b64_value:
        return

    session_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        session_dir.chmod(stat.S_IRWXU)
    name = os.environ.get("TGAGENT_TELEGRAM__SESSION_NAME", "tgagent")
    destination = session_dir / f"{name}.session"

    if destination.exists():
        # The volume wins. Overwriting a working session with a stale variable
        # would log the account out of the session it is actually using.
        log(f"{destination.name} already present; ignoring session env")
        return

    if enc_value:
        from tgagent.errors import CryptoError
        from tgagent.security.keystore import MasterKeyStore
        from tgagent.security.session_vault import import_encrypted_session_env

        try:
            master_key = MasterKeyStore().load_key()
            raw = import_encrypted_session_env(enc_value, master_key=master_key)
        except CryptoError as exc:
            die(f"failed to decrypt {SESSION_ENC_VAR}: {exc}")
        source_label = SESSION_ENC_VAR
    else:
        allow_legacy = os.environ.get(ALLOW_LEGACY_B64_VAR, "1").strip().lower()
        if allow_legacy in {"0", "false", "no", "off"}:
            die(
                f"deprecated plaintext {SESSION_B64_VAR} is disabled "
                f"({ALLOW_LEGACY_B64_VAR}=0); provide {SESSION_ENC_VAR} instead."
            )
        log(
            f"warning: deprecated plaintext {SESSION_B64_VAR} in use; "
            f"migrate to encrypted {SESSION_ENC_VAR}"
        )
        try:
            raw = base64.b64decode(b64_value, validate=True)
        except (binascii.Error, ValueError) as exc:
            die(
                f"{SESSION_B64_VAR} is not valid base64 ({exc}). Regenerate it with "
                f"`tgagent session-export` and paste the whole single line."
            )

        if not raw.startswith(SQLITE_MAGIC):
            die(
                f"{SESSION_B64_VAR} did not decode to a Telethon session (a SQLite "
                f"database). It was probably truncated in transit — regenerate it with "
                f"`tgagent session-export` and check the value is complete."
            )
        source_label = SESSION_B64_VAR

    # Written 0600 from the start: never briefly world-readable.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    handle = os.open(destination, flags, 0o600)
    try:
        os.write(handle, raw)
    finally:
        os.close(handle)
    log(f"installed session from {source_label} ({len(raw)} bytes)")


def drop_privileges(uid: int, gid: int) -> None:
    os.setgroups([])  # no inherited supplementary groups
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() != uid or os.geteuid() != uid:  # pragma: no cover - defensive
        die("failed to drop privileges")
    log(f"running as {RUN_AS} ({uid}:{gid})")


def _ensure_non_root_data_dir(data_dir: Path) -> None:
    """Verify the non-root process can write to *data_dir*, failing closed if not."""
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        die(
            f"cannot prepare data directory {data_dir} as non-root user: {exc}. "
            f"Ensure the mounted volume is writable by uid {os.geteuid() if hasattr(os, 'geteuid') else 'tgagent'}."
        )
    if not os.access(data_dir, os.W_OK | os.X_OK):
        die(
            f"data directory {data_dir} is not writable by uid "
            f"{os.geteuid() if hasattr(os, 'geteuid') else 'tgagent'}. "
            "Fix volume ownership (e.g. chown 10001:10001) before starting."
        )


def main(argv: list[str]) -> int:
    command = argv or ["tgagent", "serve"]
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    account = resolve_account() if is_root else None

    if is_root and account is not None:
        uid, gid = account
        take_ownership(DATA_DIR, uid, gid)
        install_session(DATA_DIR / "sessions")
        # chown once more: install_session may have created the directory as root.
        take_ownership(DATA_DIR, uid, gid)
        drop_privileges(uid, gid)
    else:
        # Unprivileged already — standard `USER tgagent`, `docker run --user`, or
        # compose `cap_drop: ALL`. Verify `/data` is writable rather than ignoring
        # permission failures until SQLite fails later.
        _ensure_non_root_data_dir(DATA_DIR)
        install_session(DATA_DIR / "sessions")

    os.execvp(command[0], command)  # noqa: S606 - the image's own entrypoint


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
