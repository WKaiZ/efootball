import fcntl
import os
import sys
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parents[1] / ".workflow.lock"
HELD_ENV = "EFOOTBALL_WORKFLOW_LOCK_HELD"
_held = []


def _holder(fd):
    try:
        text = os.pread(fd, 300, 0).decode("utf-8", "replace").strip()
    except OSError:
        text = ""
    return f" ({text})" if text else ""


def _take(fd, what):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"  {'lock':<10} another workflow step is running{_holder(fd)}; waiting for it to finish",
              file=sys.stderr, flush=True)
        fcntl.flock(fd, fcntl.LOCK_EX)
    os.ftruncate(fd, 0)
    os.write(fd, f"{what}\n".encode("utf-8"))


def hold(what=None):
    if os.environ.get(HELD_ENV) or _held:
        return
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o666)
    _take(fd, f"pid {os.getpid()}: {what or ' '.join(os.path.basename(a) for a in sys.argv)}")
    _held.append(fd)


def main(argv):
    action, fd = argv[0], int(argv[1])
    if action == "acquire":
        _take(fd, " ".join(argv[2:]))
    elif action == "release":
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        raise SystemExit(f"unknown action {action}")


if __name__ == "__main__":
    main(sys.argv[1:])
