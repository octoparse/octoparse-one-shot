"""Small, private, atomic run-state files."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any


class StateError(ValueError):
    pass


@contextmanager
def state_lock(path: Path):
    """Serialize short state transactions across a monitor and a separate CLI command."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sibling because atomic replacement changes the state file's inode.
    with path.with_name(path.name + ".lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
        else:
            import fcntl
        deadline = time.monotonic() + 35
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise StateError("run state is busy; check the active command") from exc
                time.sleep(0.05)
        yield  # Closing the handle releases the lock, including on process exit.


def checkpoint(path: Path, **changes: Any) -> dict[str, Any]:
    """Never overwrite a concurrent turn with the monitor's older in-memory state."""
    with state_lock(path):
        state = read_state(path)
        state.update(changes)
        write_state(path, state)
        return state


def read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateError(f"cannot read state: {exc}") from exc
    if not isinstance(data, dict) or data.get("stateVersion") != 1:
        raise StateError("unsupported state file")
    return data


def write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(state, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
