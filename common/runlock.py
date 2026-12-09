import contextlib
import fcntl
import os
import subprocess
import sys
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parents[1] / ".workflow.lock"
ACTIVE_PATH = LOCK_PATH.with_name(".workflow.active")
HELD_ENV = "EFOOTBALL_WORKFLOW_LOCK_HELD"
_held = []
_depth = [0]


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


@contextlib.contextmanager
def section(what=None):
    if _held or _depth[0]:
        _depth[0] += 1
        try:
            yield
        finally:
            _depth[0] -= 1
        return
    fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        _take(fd, f"pid {os.getpid()}: {what or 'shared file update'}")
        _depth[0] += 1
        try:
            yield
        finally:
            _depth[0] -= 1
    finally:
        os.close(fd)


def prune_if_idle():
    fd = os.open(ACTIVE_PATH, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"  {'db':<10} prune skipped: another workflow run is active", flush=True)
            return 0
        script = Path(__file__).resolve().parents[1] / "scripts" / "prune_db.py"
        return subprocess.call([sys.executable, str(script)], env={**os.environ, HELD_ENV: "1"})
    finally:
        os.close(fd)


def main(argv):
    action = argv[0]
    if action == "prune":
        raise SystemExit(prune_if_idle())
    fd = int(argv[1])
    if action == "acquire":
        _take(fd, " ".join(argv[2:]))
    elif action == "release":
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif action == "shared":
        fcntl.flock(fd, fcntl.LOCK_SH)
    else:
        raise SystemExit(f"unknown action {action}")


if __name__ == "__main__":
    main(sys.argv[1:])
