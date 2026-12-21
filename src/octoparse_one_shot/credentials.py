"""Local credential loading. No credential is written inside the plugin or run files."""

import json
import os
from pathlib import Path
import stat

from .state import write_state


class CredentialError(ValueError):
    pass


def credential_path() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "octoparse-one-shot" / "credentials.json"


def load_api_key() -> str:
    env_key = os.environ.get("OCTOPARSE_API_KEY", "").strip()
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


def save_api_key(key: str) -> Path:
    if not key.strip():
        raise CredentialError("API key is empty")
    path = credential_path()
    write_state(path, {"stateVersion": 1, "apiKey": key.strip()})
    return path
