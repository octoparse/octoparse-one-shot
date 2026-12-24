"""Short-lived, single-use loopback session for local credential management."""

from base64 import b64encode
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Event, Lock, Thread
import time
import webbrowser

from .client import ApiError, OctoparseClient, TransportError
from .credentials import (
    API_KEYS_URL, CredentialError, clear_api_key, environment_key, load_api_key,
    normalize_key, save_api_key,
)


AUTH_LANGUAGES = ("zh", "en", "ja", "ko", "de", "fr", "it", "es")
BROWSER_START_TIMEOUT = 15


def start_background(language: str, lifetime: int, chrome: bool) -> dict:
    """Return the checked link immediately when the host buffers foreground output."""
    if environment_key():
        return {"status": "environment", "message": "Update OCTOPARSE_API_KEY in your environment."}
    command = [
        sys.executable, "-B", "-m", "octoparse_one_shot.cli", "auth-web",
        "--chrome" if chrome else "--link-only", "--language", language, "--timeout", str(lifetime),
    ]
    windows = sys.platform == "win32"
    try:
        child = subprocess.Popen(
            command, cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
            start_new_session=not windows,
        )
        Thread(target=child.wait, daemon=True).start()
        # The worker emits its first event only after an HTTP probe succeeds.
        with child.stderr as stream:
            event = json.loads(stream.readline(4096))
        if event.get("status") == "waiting_for_auth" and child.poll() is None:
            return event
    except (OSError, ValueError):
        pass
    return {"status": "unavailable", "message": "Cannot start the local authorization service."}


def _open_chrome(url: str) -> bool:
    """Use Chrome explicitly. Never fall back to the system browser."""
    if sys.platform == "win32":
        roots = ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        paths = [Path(os.environ[name]) / "Google/Chrome/Application/chrome.exe"
                 for name in roots if os.environ.get(name)]
    elif sys.platform == "darwin":
        paths = [root / "Google Chrome.app/Contents/MacOS/Google Chrome"
                 for root in (Path("/Applications"), Path.home() / "Applications")]
    else:
        paths = [Path("/usr/bin/google-chrome"), Path("/usr/bin/google-chrome-stable"),
                 Path("/opt/google/chrome/google-chrome")]
    for path in paths:
        if path.is_absolute() and path.is_file():
            return webbrowser.BackgroundBrowser(str(path)).open(url)
    return False


def _page(language: str | None, *, offline: dict | None = None) -> bytes:
    code = (language or "").strip().lower().replace("_", "-").split("-", 1)[0]
    template = Path(__file__).with_name("auth.html").read_text(encoding="utf-8")
    messages = Path(__file__).with_name("auth_locales.json").read_text(encoding="utf-8")
    icon = Path(__file__).resolve().parents[2] / "assets" / "composer-icon.png"
    logo = b64encode(icon.read_bytes()).decode("ascii") if icon.is_file() else ""
    scripts = ["auth_online.js"] if offline is None else ["auth_encrypt.js", "auth_offline.js"]
    javascript = "\n".join(Path(__file__).with_name(name).read_text(encoding="utf-8") for name in scripts)
    policy = ""
    if offline is not None:
        template = template.replace("{{session_token}}", "")
        policy = ('<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
                  'connect-src \'none\'; base-uri \'none\'; form-action \'none\'; img-src data:; '
                  'style-src \'unsafe-inline\'; script-src \'unsafe-inline\'">')
    return (template.replace("{{language}}", code if code in AUTH_LANGUAGES else "en")
            .replace("{{policy}}", policy).replace("{{actions_js}}", javascript)
            .replace("{{offline_data}}", json.dumps(offline).replace("<", r"\u003c"))
            .replace("{{messages}}", messages.replace("<", r"\u003c"))
            .replace("{{keys_url}}", API_KEYS_URL).replace("{{logo}}", logo).encode())


class _Session(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, language: str | None, lifetime: float, with_link: bool):
        self.page = _page(language)
        self.token = secrets.token_urlsafe(32)
        self.link_path = "/connect/" + secrets.token_hex(24) if with_link else None
        self.finished = Event()
        self.page_opened = Event()
        self.lock = Lock()
        self.verifying = Lock()
        self.status = None
        self.deadline = time.monotonic() + lifetime
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.host}"

    def expired(self) -> bool:
        return self.status is not None or time.monotonic() >= self.deadline

    def check_link(self) -> bool:
        """Probe the actual loopback route without reading the page or a credential."""
        if not self.link_path:
            return False
        try:
            probe = subprocess.run(
                [sys.executable, "-I", "-B", str(Path(__file__).with_name("auth_probe.py"))],
                input=json.dumps([self.server_port, self.link_path]).encode("ascii"),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6,
            )
            return probe.returncode == 0 and not self.expired()
        except (OSError, subprocess.TimeoutExpired):
            return False

    def finish(self, status: str, key: str = "") -> str:
        # Cancellation and expiry win over a late API response.
        with self.lock:
            if self.expired():
                return "expired"
            if status == "ready":
                save_api_key(key)
            elif status == "cleared":
                clear_api_key()
            self.status = status
            return status

    def verify(self, value: str) -> str:
        if not self.verifying.acquire(blocking=False):
            return "busy"
        try:
            key = normalize_key(value)
            OctoparseClient(key).check_auth()
            return self.finish("ready", key)
        except CredentialError:
            return "invalid"
        except ApiError as exc:
            return "invalid" if exc.status == 401 or exc.code == "InvalidApiKey" else "service"
        except TransportError:
            return "network"
        finally:
            self.verifying.release()

    def launch(self, browser: str, require_browser: bool = False) -> None:
        url = self.origin + (self.link_path or f"/#{self.token}")
        try:
            opened = _open_chrome(url) if browser == "chrome" else webbrowser.open_new_tab(url)
        except Exception:
            opened = False
        if not opened and (require_browser or not self.link_path):
            self.finish("unavailable")
            self.finished.set()

    def handle_error(self, request, client_address):
        # Suppress socket errors and untrusted request details on stderr.
        pass


class _Handler(BaseHTTPRequestHandler):
    server: _Session
    timeout = 5

    def log_message(self, *args):
        pass

    def _respond(self, code: int, data: bytes = b"", mime: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.command == "HEAD" and code == 200 and self.path == self.server.link_path:
            self.send_header("X-Octoparse-Setup", "1")
        self.send_header("Permissions-Policy", "clipboard-read=(), clipboard-write=()")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; connect-src 'self'; "
                         "img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        session = self.server
        if self.headers.get_all("Host") != [session.host] or session.expired():
            return self._respond(404)
        if self.path not in ("/", session.link_path):
            return self._respond(404)
        # Only the private link gets a token. Keep the path intact for other browsers.
        token = session.token.encode() if self.path == session.link_path else b""
        page = session.page.replace(b"{{session_token}}", token)
        self._respond(200, page, "text/html")

    def do_POST(self):
        session = self.server
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers:
            return self._respond(403)
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 4:
            return self._respond(400)
        # Windows can reset the connection if we close with unread request bytes.
        # Consume at most 9999 bytes and authenticate before parsing any JSON.
        size = int(lengths[0])
        body = self.rfile.read(size)
        if (self.path != "/session" or self.headers.get_all("Host") != [session.host]
                or self.headers.get_all("Origin") != [session.origin]
                or not secrets.compare_digest(self.headers.get("X-Session", "").encode(), session.token.encode())
                or self.headers.get("Content-Type") != "application/json"):
            return self._respond(403)
        if len(body) != size:
            return self._respond(400)
        if size > 8192:
            return self._respond(413)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            return self._respond(400)
        if not isinstance(payload, dict) or session.expired():
            return self._respond(400)
        action = payload.get("action")
        result = {}
        try:
            if action == "info":
                key = load_api_key()
                result["canReopen"] = session.link_path is not None
                result["suffix"] = key[-4:] if len(key) >= 12 else ""
                result["seconds"] = max(0, session.deadline - time.monotonic())
                status = "configured" if key else "empty"
            elif action == "save" and isinstance(payload.get("key"), str):
                status = session.verify(payload["key"])
            elif action == "disconnect" and payload.get("confirmed") is True:
                status = session.finish("cleared")
            elif action == "cancel":
                status = session.finish("cancelled")
            else:
                return self._respond(400)
        except (OSError, CredentialError):
            status = "storage"
        try:
            self._respond(200, json.dumps(dict(result, status=status)).encode())
            if action == "info" and status in ("configured", "empty"):
                session.page_opened.set()
        finally:
            if status in ("ready", "cleared", "cancelled"):
                session.finished.set()


def run_web(
    language: str | None = None, *, lifetime: float = 300,
    on_link: Callable[[str], None] | None = None, browser: str = "default",
    on_progress: Callable[[str], None] | None = None, require_browser: bool = False,
) -> dict[str, str]:
    if environment_key():
        return {"status": "environment", "message": "Update OCTOPARSE_API_KEY in your environment."}
    try:
        with _Session(language, lifetime, on_link is not None) as session:
            listener = Thread(target=session.serve_forever, args=(0.1,), daemon=True)
            listener.start()
            try:
                if on_link and session.link_path:
                    if not session.check_link():
                        return {"status": "unavailable", "message": "Local authorization page did not respond."}
                    if not require_browser:
                        on_link(session.origin + session.link_path)
                if browser != "none":
                    Thread(target=session.launch, args=(browser, require_browser), daemon=True).start()
                # A child probe can share the agent's network restrictions. Only the
                # browser can confirm access from the user's desktop.
                browser_deadline = time.monotonic() + BROWSER_START_TIMEOUT
                awaiting_init = require_browser
                warn_after = time.monotonic() + 12
                warned = False
                while not session.finished.wait(0.2):
                    if session.expired():
                        break
                    if not listener.is_alive():
                        return {"status": "unavailable", "message": "Local authorization server stopped."}
                    if awaiting_init:
                        if not session.page_opened.is_set():
                            if time.monotonic() >= browser_deadline:
                                session.finish("unavailable")
                                break
                            continue
                        if on_link and session.link_path:
                            on_link(session.origin + session.link_path)
                        awaiting_init = False
                    if on_progress and session.page_opened.is_set():
                        on_progress("auth_page_opened")
                        on_progress = None
                    elif on_progress and not warned and time.monotonic() >= warn_after:
                        if not session.check_link():
                            if session.status:
                                break
                            return {"status": "unavailable", "message": "Local authorization server unreachable."}
                        on_progress("awaiting_browser")
                        warned = True
            finally:
                session.shutdown()
            with session.lock:
                if session.status == "unavailable" and require_browser:
                    return {"status": "unavailable", "message": "Browser did not initialize. Run setup on the local desktop."}
                return {"status": session.status or "expired"}
    except OSError:
        return {"status": "unavailable", "message": "Cannot start the local setup page."}
