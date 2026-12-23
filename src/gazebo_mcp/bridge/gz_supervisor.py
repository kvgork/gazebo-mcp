"""Run one command and guarantee its process group dies with whoever started us.

``python -I .../gz_supervisor.py --log <file> -- <command...>``

Run by file path, so that starting it imports nothing from the package.

The starter holds the write end of our stdin pipe. When that end closes (the
starter asked us to stop, or died in any way, SIGKILL included) or we get
SIGTERM, the whole process group gets SIGINT, then SIGTERM, then SIGKILL.

Stdlib only.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import sys
import time

POLL_S = 0.2
SIGINT_WAIT_S = 5.0
SIGTERM_WAIT_S = 3.0

_USAGE = "usage: gz_supervisor --log <file> -- <command...>"


def _group_has_others(child: subprocess.Popen) -> bool:
    """True while a live process other than us is left in our process group."""
    if child.poll() is None:
        return True
    # The command may have left processes of its own behind.
    me, group = os.getpid(), os.getpgrp()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return False
    for entry in entries:
        if not entry.isdigit() or int(entry) == me:
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as stat:
                # "pid (comm) state ppid pgrp ..."; comm may contain spaces.
                fields = stat.read().rsplit(b")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(fields[2]) == group and fields[0] not in (b"Z", b"X"):
            return True
    return False


def _stop_group(child: subprocess.Popen) -> None:
    """SIGINT, SIGTERM, SIGKILL our own group. The last one takes us along."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    for signum, wait in ((signal.SIGINT, SIGINT_WAIT_S), (signal.SIGTERM, SIGTERM_WAIT_S)):
        os.killpg(0, signum)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if not _group_has_others(child):
                return
            time.sleep(0.05)
    os.killpg(0, signal.SIGKILL)


def _stdin_closed(timeout: float) -> bool:
    """Wait up to ``timeout`` for EOF on stdin. Any data sent is discarded."""
    try:
        readable, _, _ = select.select([0], [], [], timeout)
        return bool(readable) and not os.read(0, 4096)
    except OSError:
        return True


def _exit_code(returncode: int) -> int:
    return returncode if returncode >= 0 else 128 - returncode


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[0] != "--log" or argv[2] != "--":
        print(_USAGE, file=sys.stderr)
        return 2
    log_path, command = argv[1], argv[3:]

    # killpg(0, ...) must never reach whoever started us.
    if os.getpgrp() != os.getpid():
        os.setpgid(0, 0)

    stop_requested: list[int] = []
    # Handlers, not SIG_IGN: exec resets them to the default in the child.
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda received, _frame: stop_requested.append(received))

    with open(log_path, "ab") as log:
        try:
            child = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
            )
        except OSError as exc:
            log.write(f"gz_supervisor: cannot start {command[0]}: {exc}\n".encode())
            return 127

    while child.poll() is None:
        if stop_requested or _stdin_closed(POLL_S):
            break
    # Also reached when the command exits by itself and leaves processes behind.
    if _group_has_others(child):
        _stop_group(child)
    return _exit_code(child.wait())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
