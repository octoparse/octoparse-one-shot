"""Local credential loading. No credential is written inside the plugin or run files."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat

from .state import write_state

API_KEYS_URL = "https://www.octoparse.com/console/open-platform/api-keys"


class CredentialError(ValueError):
    pass


def credential_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "octoparse-one-shot" / "credentials.json"


def environment_key() -> str:
    return os.environ.get("OCTOPARSE_API_KEY", "").strip()


def normalize_key(value: str) -> str:
    key = value.strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key or len(key) > 4096:
        raise CredentialError("Invalid API key format")
    return key


def load_api_key() -> str:
    env_key = environment_key()
    if env_key:
        return env_key
    path = credential_path()
    if not path.exists():
        return ""
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise CredentialError(f"credential file permissions are too broad: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CredentialError(f"cannot read credential file: {exc}") from exc
    key = data.get("apiKey") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise CredentialError("credential file has no API key")
    return key.strip()


@contextmanager
def credential_guard():
    """Serialize short commits across terminal, browser and receipt processes."""
    root = credential_path().parent
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Closing the descriptor also releases the lock after an exception or crash.
    with (root / ".auth.lock").open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def credential_revision() -> list[int]:
    try:
        info = credential_path().stat()
    except FileNotFoundError:
        return []
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]


def clear_api_key() -> None:
    with credential_guard():
        credential_path().unlink(missing_ok=True)


def save_api_key(key: str) -> Path:
    with credential_guard():
        return commit_api_key(key)


def commit_api_key(key: str) -> Path:
    """Caller holds credential_guard for the entire compare-and-save operation."""
    if not key.strip():
        raise CredentialError("API key is empty")
    path = credential_path()
    write_state(path, {"stateVersion": 1, "apiKey": key.strip()})
    return path
