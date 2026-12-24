from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from io import StringIO
import json
import os
from pathlib import Path
from queue import Queue
import re
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from octoparse_one_shot.auth_web import AUTH_LANGUAGES, _page, run_web
from octoparse_one_shot.auth_probe import reachable
from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, TransportError
from octoparse_one_shot.credentials import API_KEYS_URL, load_api_key, save_api_key


class AuthTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": folder, "OCTOPARSE_API_KEY": ""}))
        self.check = self.enterContext(patch("octoparse_one_shot.client.OctoparseClient.check_auth"))
        self.browser = self.enterContext(patch("webbrowser.open_new_tab"))
        self.pool = self.enterContext(ThreadPoolExecutor(2))

    def launch(self):
        urls = Queue()
        self.browser.side_effect = lambda url: urls.put(url) or True
        self.result = self.pool.submit(run_web, "zh", lifetime=5)
        url = urlsplit(urls.get(timeout=3))
        self.assertEqual(url.hostname, "127.0.0.1")
        self.host = url.netloc
        self.token = url.fragment
        self.assertTrue(self.token)

    def request(self, payload=None, **overrides):
        conn = HTTPConnection(self.host, timeout=3)
        try:
            if payload is None:
                conn.request("GET", "/")
            else:
                headers = {"Origin": "http://" + self.host, "Content-Type": "application/json",
                           "X-Session": self.token, **overrides}
                conn.request("POST", "/session", json.dumps(payload), headers)
            response = conn.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("Permissions-Policy"), "clipboard-read=(), clipboard-write=()")
            return response.status, response.read()
        finally:
            conn.close()

    def post(self, action, **values):
        code, data = self.request(dict(values, action=action))
        self.assertEqual(code, 200)
        return json.loads(data)

    def test_setup_and_single_use(self):
        self.launch()
        code, page = self.request()
        self.assertEqual(code, 200)
        self.assertIn(API_KEYS_URL.encode(), page)
        self.assertNotIn(self.token.encode(), page)
        self.assertNotIn(b"navigator.clipboard", page)
        self.assertNotIn(b"clipboardData", page)
        self.assertNotIn(b'addEventListener("paste"', page)
        self.assertNotIn(b"execCommand", page)
        self.assertEqual(self.post("info")["status"], "empty")
        self.assertEqual(self.post("save", key="  fake-first  "), {"status": "ready"})
        self.assertEqual(self.result.result(), {"status": "ready"})
        self.check.assert_called_once_with()
        self.assertEqual(load_api_key(), "fake-first")
        with self.assertRaises(OSError):
            self.post("info")

    def test_translation_coverage(self):
        path = Path(__file__).resolve().parents[1] / "src/octoparse_one_shot/auth_locales.json"
        translations = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(translations), set(AUTH_LANGUAGES))
        for code, copy in translations.items():
            self.assertEqual(copy.keys(), translations["en"].keys(), code)
            self.assertTrue(all(text.strip() for text in copy.values()), code)

    def test_request_language_or_english_independent_of_browser(self):
        for code in AUTH_LANGUAGES:
            self.assertIn(f'language.value = "{code}"'.encode(), _page(code))
        for value, expected in [("zh-Hant", "zh"), ("DE_de", "de"), ("es-MX", "es"),
                                ("pt-BR", "en"), ("", "en"), (None, "en")]:
            html = _page(value)
            self.assertIn(f'language.value = "{expected}"'.encode(), html)
            self.assertNotIn(b"navigator.language", html)

    def test_replacement_is_verified_and_masked(self):
        save_api_key("previous-test-key-1234")
        self.launch()
        info = self.post("info")
        self.assertEqual(info["suffix"], "1234")
        self.assertNotIn("previous-test", str(info))
        self.check.side_effect = [ApiError(401, "InvalidApiKey", "sensitive"),
                                  TransportError("sensitive"), None]
        for error in ("invalid", "network"):
            self.assertEqual(self.post("save", key="fake-new"), {"status": error})
            self.assertEqual(load_api_key(), "previous-test-key-1234")
        self.assertEqual(self.post("save", key="fake-new")["status"], "ready")
        self.assertEqual(self.result.result()["status"], "ready")
        self.assertEqual(load_api_key(), "fake-new")

    def test_rejects_untrusted_requests_and_requires_disconnect_confirmation(self):
        save_api_key("old-test")
        self.launch()
        payload = {"action": "disconnect", "confirmed": True}
        for headers in ({"Origin": "https://example.org"}, {"Host": "example.org"},
                        {"X-Session": "bogus"}, {"Content-Type": "text/plain"}):
            self.assertEqual(self.request(payload, **headers)[0], 403)
        self.assertEqual(self.request({"action": "disconnect"})[0], 400)
        self.assertEqual(self.request({"action": "save", "key": "x"*8200})[0], 413)
        self.assertEqual(self.post("save", key="x\r\ny")["status"], "invalid")
        self.assertEqual(load_api_key(), "old-test")
        self.assertEqual(self.post("disconnect", confirmed=True)["status"], "cleared")
        self.assertEqual(self.result.result()["status"], "cleared")
        self.assertEqual(load_api_key(), "")
        self.check.assert_not_called()

    def test_cancel_during_check_and_duplicate_submit(self):
        save_api_key("old-test")
        self.launch()
        started, release = Event(), Event()
        self.check.side_effect = lambda: (started.set(), release.wait(3))
        pending = self.pool.submit(self.post, "save", key="new-test")
        self.assertTrue(started.wait(2))
        self.assertEqual(self.post("save", key="other-test")["status"], "busy")
        self.assertEqual(self.post("cancel")["status"], "cancelled")
        release.set()
        self.assertEqual(pending.result()["status"], "expired")
        self.assertEqual(self.result.result()["status"], "cancelled")
        self.assertEqual(load_api_key(), "old-test")
        self.check.assert_called_once()

    def test_timeout_and_launch_failure(self):
        save_api_key("old-test")
        self.browser.return_value = True
        self.assertEqual(run_web(lifetime=0.05)["status"], "expired")
        self.browser.return_value = False
        self.assertEqual(run_web()["status"], "unavailable")
        self.assertEqual(load_api_key(), "old-test")

    def follow_link(self, link):
        url = urlsplit(link)
        self.assertEqual(url.hostname, "127.0.0.1")
        self.assertRegex(url.path, r"^/connect/[a-f0-9]{48}$")
        self.assertFalse(url.fragment or url.query)
        self.host = url.netloc
        conn = HTTPConnection(self.host, timeout=3)
        try:
            conn.request("GET", url.path)
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIsNone(response.getheader("Location"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            page = response.read()
            self.token = re.search(rb'id="session-token" content="([^"]+)"', page)[1].decode()
            self.assertTrue(self.token)
            self.assertNotIn(self.token, link)
        finally:
            conn.close()

    def test_link_survives_failed_browser_launch_and_reopens(self):
        self.browser.return_value = False
        links = Queue()
        future = self.pool.submit(run_web, "zh", lifetime=5, on_link=links.put)
        link = links.get(timeout=3)
        self.follow_link(link)
        self.assertTrue(self.post("info")["canReopen"])
        self.follow_link(link)
        self.assertEqual(self.post("cancel")["status"], "cancelled")
        self.assertEqual(future.result()["status"], "cancelled")
        self.browser.assert_called_once()
        with self.assertRaises(OSError):
            self.follow_link(link)

    def test_chrome_and_chat_open_the_same_reusable_page(self):
        links, launched = Queue(), Queue()
        with patch("octoparse_one_shot.auth_web._open_chrome", side_effect=launched.put):
            future = self.pool.submit(run_web, "zh", lifetime=5, on_link=links.put, browser="chrome")
            link = links.get(timeout=3)
            self.assertEqual(launched.get(timeout=3), link)
            self.follow_link(link)
            self.assertEqual(self.post("info")["status"], "empty")
            token = self.token
            self.follow_link(link)
            self.assertEqual(self.token, token)
            self.assertNotIn(token.encode(), self.request()[1])
            self.assertEqual(self.post("cancel")["status"], "cancelled")
            self.assertEqual(future.result()["status"], "cancelled")
        self.browser.assert_not_called()

    def test_foreground_watches_for_browser_before_confirming_page_loaded(self):
        links, progress = Queue(), Queue()
        future = self.pool.submit(run_web, "zh", lifetime=8, on_link=links.put,
                                  browser="none", on_progress=progress.put)
        link = links.get(timeout=5)
        url = urlsplit(link)
        self.assertTrue(reachable(url.port, url.path))
        self.assertFalse(reachable(url.port, "/connect/" + "0"*48))
        self.assertFalse(reachable(url.port, "/"))
        self.follow_link(link)
        self.assertTrue(progress.empty())
        self.assertEqual(self.post("info")["status"], "empty")
        self.assertEqual(progress.get(timeout=2), "auth_page_opened")
        self.assertFalse(future.done())
        self.assertEqual(self.post("cancel")["status"], "cancelled")
        self.assertEqual(future.result()["status"], "cancelled")
        self.assertFalse(reachable(url.port, url.path))
        self.check.assert_not_called()

    def test_desktop_link_waits_for_authenticated_browser_initialization(self):
        launched, links, progress = Queue(), Queue(), Queue()
        with patch("octoparse_one_shot.auth_web._open_chrome",
                   side_effect=lambda url: launched.put(url) or True):
            future = self.pool.submit(run_web, "zh", lifetime=8, on_link=links.put,
                                      browser="chrome", on_progress=progress.put, require_browser=True)
            url = launched.get(timeout=4)
            self.follow_link(url)
            self.assertTrue(links.empty())
            self.assertEqual(self.request({"action": "info"}, **{"X-Session": "wrong"})[0], 403)
            self.assertTrue(links.empty())
            self.assertEqual(self.post("info")["status"], "empty")
            self.assertEqual(links.get(timeout=2), url)
            self.assertEqual(progress.get(timeout=2), "auth_page_opened")
            self.follow_link(url)
            self.assertEqual(self.post("cancel")["status"], "cancelled")
            self.assertEqual(future.result(timeout=2)["status"], "cancelled")
            self.assertTrue(links.empty())

    def test_desktop_suppresses_link_when_only_child_probe_can_connect(self):
        for launched in (True, False):
            events, output = StringIO(), StringIO()
            with self.subTest(launched=launched), \
                    patch("octoparse_one_shot.auth_web._open_chrome", return_value=launched) as chrome, \
                    patch("octoparse_one_shot.auth_web.BROWSER_START_TIMEOUT", 0.3), \
                    redirect_stdout(output), redirect_stderr(events):
                self.assertEqual(main(["auth-web", "--watch", "--chrome", "--require-browser"]), 2)
                self.assertEqual(json.loads(output.getvalue())["status"], "unavailable")
                self.assertEqual(events.getvalue(), "")
                url = urlsplit(chrome.call_args.args[0])
                self.assertFalse(reachable(url.port, url.path))
        self.check.assert_not_called()

    def test_require_browser_rejects_link_only_and_unwatched_modes(self):
        for args in (["--watch", "--link-only"], ["--chrome"], ["--background", "--chrome"]):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["auth-web", "--require-browser", *args]), 1)
                self.assertEqual(json.loads(output.getvalue())["status"], "error")

    def test_watch_rejects_background_worker(self):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["auth-web", "--watch", "--background", "--chrome"]), 1)
        self.assertEqual(json.loads(output.getvalue())["status"], "error")
        self.browser.assert_not_called()

    def test_failed_external_probe_prevents_launch(self):
        links = Queue()
        with patch("octoparse_one_shot.auth_web.subprocess.run") as run:
            run.return_value.returncode = 1
            result = run_web("zh", on_link=links.put)
        self.assertEqual(result["status"], "unavailable")
        self.assertTrue(links.empty())
        self.browser.assert_not_called()

    def test_link_only_cli_emits_link_before_completion_and_preserves_stdout(self):
        published = Event()

        class Events(StringIO):
            def flush(self):
                published.set()

        output, events = StringIO(), Events()
        with patch("octoparse_one_shot.auth_web.run_web",
                   side_effect=lambda *a, **kw: run_web(*a, **dict(kw, lifetime=5))), \
                redirect_stdout(output), redirect_stderr(events):
            future = self.pool.submit(main, ["auth-web", "--link-only", "--language", "fr"])
            self.assertTrue(published.wait(3))
            event = json.loads(events.getvalue())
            self.assertEqual(event["status"], "waiting_for_auth")
            self.assertEqual(event["expiresIn"], 300)
            self.assertRegex(event["expiresAt"], r"T\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
            self.assertEqual(output.getvalue(), "")
            self.follow_link(event["authUrl"])
            self.assertEqual(self.post("save", key="test-only-key")["status"], "ready")
            self.assertEqual(future.result(), 0)
        self.browser.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {"status": "ready"})
        self.assertNotIn("test-only-key", events.getvalue())

    def test_unreachable_link_is_not_published(self):
        events = StringIO()
        output = StringIO()
        with patch("octoparse_one_shot.auth_web._Session.check_link", return_value=False), \
                redirect_stdout(output), redirect_stderr(events):
            self.assertEqual(main(["auth-web", "--chrome"]), 2)
        self.assertEqual(json.loads(output.getvalue())["status"], "unavailable")
        self.assertEqual(events.getvalue(), "")
        self.browser.assert_not_called()

    def test_background_link_works_after_launcher_exits(self):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["auth-web", "--background", "--link-only", "--timeout", "30"]), 0)
        event = json.loads(output.getvalue())
        self.assertEqual(event["status"], "waiting_for_auth")
        self.assertEqual(event["expiresIn"], 30)
        self.follow_link(event["authUrl"])
        self.assertEqual(self.post("info")["status"], "empty")
        self.assertEqual(self.post("cancel")["status"], "cancelled")

    def test_environment_precedence(self):
        with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "env-test"}):
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(["auth-web"]), 2)
            self.assertEqual(json.loads(output.getvalue())["status"], "environment")
            self.assertNotIn("env-test", output.getvalue())
        self.browser.assert_not_called()

    def test_private_pipe_verifies_before_replacing_and_does_not_echo(self):
        save_api_key("old-test")
        self.check.side_effect = [ApiError(401, "InvalidApiKey", "fake-secret"), None]
        for exit_code, stored in ((1, "old-test"), (0, "fake-secret")):
            output = StringIO()
            with patch("sys.stdin", StringIO("fake-secret\n")), redirect_stdout(output):
                self.assertEqual(main(["auth-import", "--stdin"]), exit_code)
            self.assertNotIn("fake-secret", output.getvalue())
            self.assertEqual(load_api_key(), stored)
