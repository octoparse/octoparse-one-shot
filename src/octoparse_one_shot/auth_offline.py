"""Short-lived local HTML setup. No loopback socket or long-lived child process."""

from datetime import datetime
import json
import os
from pathlib import Path, PurePath
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time

from .auth_web import _page
from .client import ApiError, OctoparseClient, TransportError
from .credentials import (
    commit_api_key, credential_guard, credential_path,
    credential_revision, environment_key, load_api_key, normalize_key,
)

SESSION = re.compile(r"[0-9a-f]{32}")
LIFETIME = 600
MAX_RECEIPT = 12_288
SETUP_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired)


def _unavailable(reason: str) -> dict:
    # Do not forward exception messages, local paths or credential contents.
    return {"status": "unavailable", "reason": reason,
            "message": "Local setup is unavailable in this environment."}


def _page_locations(path: PurePath) -> dict[str, str]:
    # A Windows path in a Markdown destination loses the backslash before .config.
    # A browser also needs a real file URI rather than an editor's file link.
    return {"pagePath": str(path), "pageLink": path.as_posix(), "browserUrl": path.as_uri()}


def _crypto(payload: dict) -> dict:
    # Never send private data via argv, inherited Node options, files or logs.
    node = shutil.which("node")
    if not node or not Path(node).is_absolute() or Path(node).parent == Path.cwd():
        raise OSError("Node.js 22+ required")
    env = {k: v for k, v in os.environ.items() if k.upper() in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
    result = subprocess.run(
        [node, str(Path(__file__).with_name("auth_receiver.mjs").resolve())],
        input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=20, env=env,
    )
    if result.returncode:
        raise ValueError("Cannot process receipt")
    return json.loads(result.stdout)


def _safe(info: os.stat_result) -> bool:
    return not (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _private(path: Path) -> bool:
    info = path.lstat()
    if not _safe(info) or not stat.S_ISDIR(info.st_mode):
        return False
    return os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o077)


def _root() -> Path:
    root = credential_path().parent
    if not root.is_absolute() or (os.name == "nt" and sys.version_info < (3, 13)):
        raise OSError("Private directory unavailable")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not _safe(info) or (os.name == "posix" and (info.st_mode & 0o022 or info.st_uid != os.getuid())):
        raise OSError("Unsafe configuration directory")
    return root


def _discard(folder: Path) -> None:
    for name in ("session.json", "checking.json", "setup.html"):
        (folder / name).unlink(missing_ok=True)
    try:
        folder.rmdir()
    except OSError:
        pass  # Never remove unrelated files.


def _expire_old(root: Path) -> None:
    now = time.time()
    for folder in root.glob("setup-*"):
        if not SESSION.fullmatch(folder.name[6:]):
            continue
        try:
            if _private(folder) and folder.stat().st_mtime + LIFETIME <= now:
                _discard(folder)
        except OSError:
            continue


def _downloads() -> Path:
    return Path.home() / "Downloads"


def _name(sid: str) -> str:
    return f"octoparse-{sid}.octoauth"


def setup(language: str) -> dict:
    """Desktop check-and-setup entry. A failed check never changes a credential."""
    try:
        key = load_api_key()
    except (OSError, ValueError):
        return _unavailable("credential_read")
    check = "needs_auth"
    if key:
        try:
            OctoparseClient(key).check_auth()
        except TransportError:
            check = "network"
        except ApiError as exc:
            if exc.status == 401 or exc.code == "InvalidApiKey":
                check = "invalid"
            elif exc.status >= 500 or exc.status == 408:
                check = "service"
            else:
                raise
        else:
            return {"status": "ready", "message": "API key accepted"}
    try:
        result = prepare(language, replace=bool(key))
    except SETUP_ERRORS:
        result = _unavailable("session_storage")
    return {**result, "checkStatus": check}


def prepare(language: str, replace: bool) -> dict:
    if environment_key():
        return {"status": "environment"}
    if os.name == "nt" and sys.version_info < (3, 13):
        return _unavailable("python_version")
    root = _root()
    with credential_guard():
        _expire_old(root)
        revision = credential_revision()
    if revision and not replace:
        return {"status": "configured", "message": "Run doctor or explicitly request replacement."}
    try:
        keys = _crypto({"action": "prepare"})
    except SETUP_ERRORS:
        return _unavailable("crypto_runtime")
    sid = secrets.token_hex(16)
    expires = int(time.time()) + LIFETIME
    kid = ("replace:" if revision else "setup:") + sid
    try:
        page = _page(language, offline={
            "kid": kid, "expires": expires, "filename": _name(sid),
            "publicKey": keys["publicKey"], "replace": bool(revision),
        })
    except SETUP_ERRORS:
        return _unavailable("page_assets")
    folder = root / ("setup-" + sid)
    folder.mkdir(mode=0o700)
    try:
        if not _private(folder):
            raise OSError("Cannot isolate setup")
        with (folder / "session.json").open("x", encoding="utf-8") as f:
            json.dump({"kid": kid, "expires": expires, "revision": revision,
                       "privateKey": keys["privateKey"]}, f)
        with (folder / "setup.html").open("xb") as f:
            f.write(page)
    except BaseException:
        _discard(folder)
        raise
    return {
        "status": "waiting_for_receipt", "session": sid, **_page_locations(folder / "setup.html"),
        "receiptPath": str(_downloads() / _name(sid)),
        "expiresAt": datetime.fromtimestamp(expires).astimezone().isoformat(timespec="seconds"),
    }


def _read_receipt(path: Path) -> tuple[str, os.stat_result]:
    if (path.suffix.lower() != ".octoauth" or not path.is_absolute()
            or path.drive.startswith("\\\\") or (os.name == "nt" and ":" in path.name)):
        raise ValueError("Expected an absolute receipt path")
    info = path.lstat()
    if (not _safe(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_size > MAX_RECEIPT or (os.name == "posix" and info.st_uid != os.getuid())):
        raise ValueError("Invalid receipt")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("Receipt changed")
        data = stream.read(MAX_RECEIPT + 1)
    if len(data) > MAX_RECEIPT or not re.fullmatch(rb"[\w-]+(?:\.[\w-]+){4}", data):
        raise ValueError("Invalid receipt")
    return data.decode("ascii"), info


def finish(sid: str, supplied: Path | None, cancel: bool) -> dict:
    if not SESSION.fullmatch(sid):
        return {"status": "invalid_session"}
    root = _root()
    folder = root / ("setup-" + sid)
    pending, claimed = folder / "session.json", folder / "checking.json"
    path = supplied or _downloads() / _name(sid)
    with credential_guard():
        if not folder.exists() or not _private(folder):
            return {"status": "expired"}
        if cancel:
            _discard(folder)
            return {"status": "cancelled"}
        if environment_key():
            return {"status": "environment"}
        if not pending.is_file():
            return {"status": "busy" if claimed.exists() else "expired"}
        state = json.loads(pending.read_text(encoding="utf-8"))
        if state["kid"] != ("replace:" if state["revision"] else "setup:") + sid:
            return {"status": "invalid_session"}
        if time.time() >= state["expires"]:
            _discard(folder)
            return {"status": "expired"}
        if state["revision"] != credential_revision():
            _discard(folder)
            return {"status": "changed"}
        try:
            data, info = _read_receipt(path)
        except FileNotFoundError:
            return {"status": "missing_receipt"}
        except (OSError, ValueError):
            return {"status": "invalid_receipt"}
        pending.rename(claimed)
    # The user can cancel even while the API is checking the submitted key.
    retryable = False
    decrypted = False
    try:
        try:
            result = _crypto({"action": "open", "privateKey": state["privateKey"],
                              "kid": state["kid"], "receipt": data})
            value = normalize_key(result["value"])
        except ValueError:
            return {"status": "invalid_receipt"}
        decrypted = True
        if time.time() >= state["expires"]:
            return {"status": "expired"}
        failure = None
        try:
            OctoparseClient(value).check_auth()
        except ApiError as exc:
            if exc.status == 401 or exc.code == "InvalidApiKey":
                return {"status": "invalid"}
            if exc.status < 500 and exc.status != 408:
                return {"status": "service"}
            failure = "service"
        except TransportError:
            failure = "network"
        with credential_guard():
            if not claimed.exists():
                return {"status": "cancelled"}
            if time.time() >= state["expires"]:
                return {"status": "expired"}
            if environment_key() or state["revision"] != credential_revision():
                return {"status": "changed"}
            if failure:
                # The caller can explicitly retry the same read-only verification.
                # Keep the original expiry and never schedule an automatic retry.
                claimed.rename(pending)
                retryable = True
                return {"status": failure, "retryable": True}
            commit_api_key(value)
            return {"status": "ready"}
    finally:
        if not retryable:
            if decrypted and path.name == _name(sid):
                try:
                    if os.path.samestat(info, path.lstat()):
                        path.unlink()
                except OSError:
                    pass
            with credential_guard():
                if folder.exists() and _private(folder):
                    _discard(folder)


def run(args) -> dict:
    try:
        if args.command == "auth-setup":
            return setup(args.language)
        if args.command == "auth-prepare":
            return prepare(args.language, args.replace)
        return finish(args.session, getattr(args, "receipt", None), args.command == "auth-cancel")
    except SETUP_ERRORS:
        return _unavailable("session_storage")
