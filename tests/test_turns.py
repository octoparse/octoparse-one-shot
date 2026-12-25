from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, OctoparseClient, TransportError
from octoparse_one_shot.progress import resume
from octoparse_one_shot.state import read_state, write_state
from octoparse_one_shot.turns import ProxyConfirmation
from octoparse_one_shot.workflow import refresh, send_reply, start


class TurnTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = folder / "run.state.json"
        self.spec = folder / "spec.json"
        self.output = folder / "rows.csv"
        self.spec.write_text(json.dumps(dict(schemaVersion=1, source="Example", subject="fruit",
            recordType="items", fields=["id"], scope="Japan", targetCount=4, sort="latest",
            locale="ja", outputFormat="csv")), encoding="utf-8")
        self.client = Mock(spec=OctoparseClient)
        self.client.locations.return_value = [{"code": "JP", "name": "Japan"}, {"code": "US"}]
        self.client.create_dataset.return_value = {"taskId": "task", "turnId": "first"}
        self.client.status.return_value = {"stage": "Executing",
                                           "latestTurn": {"turnId": "first", "stage": "Sent"}}
        self.client.reply.return_value = {"turnId": "second", "stage": "Sent"}
        self.begin = ["start", "--spec", str(self.spec), "--state", str(self.path),
                      "--output", str(self.output)]
        self.steer = ["steer", "--state", str(self.path)]

    def run_cli(self, *args, code=0):
        with patch("octoparse_one_shot.cli.load_api_key", return_value="fake"), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(main(list(args)), code, out.getvalue())
        return json.loads(out.getvalue())

    def begin_paid(self):
        return self.run_cli(*self.begin, "--country", "jp", "--confirm-proxy-fees", "JP")

    def test_cli_new_country_requires_matching_explicit_confirmation_before_create(self):
        for flags in ([], ["--confirm-proxy-fees", "US"]):
            result = self.run_cli(*self.begin, "--country", "JP", *flags, code=2)
            self.assertEqual(result["status"], "needs_proxy_confirmation")
            self.assertIn("additional traffic charges", result["message"])
            self.assertFalse(self.path.exists())
        self.client.create_dataset.assert_not_called()
        self.client.locations.assert_not_called()
        self.assertEqual(self.begin_paid()["proxyCountry"], "JP")
        self.assertEqual(self.client.create_dataset.call_args.kwargs["country"], "JP")

    def test_cli_language_and_target_market_do_not_select_proxy(self):
        self.run_cli(*self.begin)
        self.assertNotIn("country", self.client.create_dataset.call_args.kwargs)
        result = self.run_cli(*self.steer, "--message", "Include Japanese items")
        self.client.reply.assert_called_once_with("task", "Include Japanese items")
        self.assertEqual(result["turnId"], "first")
        self.assertEqual(result["lastTurnId"], "second")
        self.client.locations.assert_not_called()

    def test_unavailable_or_invalid_country_never_posts(self):
        for value in ("France", "FR", "日本", "12"):
            with self.assertRaises(ValueError):
                start(self.client, self.spec, self.path, self.output,
                      country=value, confirm_proxy_fees=value)
        self.client.create_dataset.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_country_persists_until_explicit_switch_or_disable(self):
        self.begin_paid()
        self.run_cli(*self.steer, "--message", "more")
        self.client.reply.assert_called_with("task", "more", country="JP")
        with self.assertRaises(ProxyConfirmation):
            send_reply(self.client, self.path, "switch", country="US")
        self.client.reply.assert_called_once()
        self.assertEqual(read_state(self.path)["proxyCountry"], "JP")
        self.run_cli(*self.steer, "--country", "US", "--confirm-proxy-fees", "US")
        self.assertEqual(self.client.reply.call_args.kwargs["country"], "US")
        result = self.run_cli(*self.steer, "--no-proxy")
        self.assertIsNone(result["proxyCountry"])
        self.assertNotIn("country", self.client.reply.call_args.kwargs)
        self.run_cli(*self.steer, "--message", "continue")
        self.client.reply.assert_called_with("task", "continue")
        self.run_cli(*self.steer, "--country", "JP", code=2)
        self.client.create_dataset.assert_called_once()

    def test_answer_reuses_country_and_starts_new_execution(self):
        self.begin_paid()
        self.client.status.return_value = {"stage": "Answered"}
        self.client.event_history.return_value = []
        refresh(self.client, self.path)
        result = self.run_cli("reply", "--state", str(self.path), "--message", "red")
        self.client.reply.assert_called_with("task", "red", country="JP")
        self.assertEqual(result["turnId"], "second")

    def test_external_disable_cannot_silently_reactivate_proxy(self):
        self.begin_paid()
        self.client.status.return_value["country"] = None
        result = self.run_cli(*self.steer, "--message", "continue", code=2)
        self.assertEqual(result["status"], "needs_proxy_confirmation")
        self.client.reply.assert_not_called()
        self.run_cli(*self.steer, "--message", "continue", "--no-proxy")
        self.client.reply.assert_called_once_with("task", "continue")

    def test_accepted_turn_waits_for_lagging_reads_without_a_second_post(self):
        self.run_cli(*self.begin)
        self.client.reply.return_value = {"turnId": "second", "stage": "Pending"}
        self.client.turns.return_value = []
        self.run_cli(*self.steer, "--message", "more")
        self.assertEqual(refresh(self.client, self.path)["status"], "running")
        self.client.turns.return_value = [{"turnId": "second", "stage": "Sent"}]
        self.assertEqual(refresh(self.client, self.path)["turnStage"], "Sent")
        self.client.reply.assert_called_once()

    def test_stale_or_finished_execution_rejected_without_post(self):
        self.run_cli(*self.begin)
        for stage in ("Completed", "Cancelled", "Answered", "Failed", "NewStage"):
            self.client.status.return_value = {"stage": stage}
            with self.assertRaises(ValueError):
                send_reply(self.client, self.path, "more", steer=True)
        self.client.reply.assert_not_called()

    def test_queued_changes_apply_after_delivery_and_affect_export(self):
        self.run_cli(*self.begin)
        self.client.reply.return_value = {"turnId": "second", "stage": "Pending"}
        result = self.run_cli(*self.steer, "--message", "add price", "--add-field", "price",
                              "--target-count", "6", "--country", "US", "--confirm-proxy-fees", "US")
        self.assertEqual((result["targetCount"], result["requestedCountry"]), (4, "US"))
        self.assertIn("6 distinct", self.client.reply.call_args.args[1])
        with self.assertRaises(ValueError):
            send_reply(self.client, self.path, "again")
        self.client.status.return_value = {"stage": "Executing", "latestTurn": {
            "turnId": "second", "stage": "Sent"}}
        active = refresh(self.client, self.path)
        self.assertEqual(active["proxyCountry"], "US")
        self.assertEqual(active["originalTargetCount"], 4)
        self.assertEqual(active["turnId"], "first")
        self.client.status.return_value = {"stage": "Completed"}
        self.client.executions.return_value = [{"dataLot": {"endedAt": "done", "lotNo": "1"}}]
        self.client.data.return_value = {"items": [{"id": i, "price": 2} for i in range(5)],
                                         "offset": 8, "restTotal": 0}
        final = refresh(self.client, self.path)
        self.assertEqual((final["status"], final["savedCount"]), ("partial", 5))
        self.assertEqual(self.output.read_text(encoding="utf-8-sig").splitlines()[0], "id,price")

    def test_failed_delivery_never_applies_paid_switch_or_resends(self):
        self.begin_paid()
        self.client.reply.return_value = {"turnId": "second", "stage": "Pending"}
        self.run_cli(*self.steer, "--country", "US", "--confirm-proxy-fees", "US")
        self.client.status.return_value = {"stage": "Executing", "latestTurn": {
            "turnId": "second", "stage": "SendFailed"}}
        result = resume(self.client, self.path, 3, 1)
        self.assertEqual(result["status"], "turn_blocked")
        self.assertEqual(result["proxyCountry"], "JP")
        with self.assertRaises(ValueError):
            send_reply(self.client, self.path, "retry")
        self.client.reply.assert_called_once()

    def test_uncertain_post_recovered_read_only_without_echo(self):
        self.run_cli(*self.begin)
        self.client.reply.side_effect = TransportError("timeout")
        result = self.run_cli(*self.steer, "--message", "private prompt", code=1)
        self.assertEqual(result["status"], "reply_unknown")
        self.assertNotIn("private prompt", self.path.read_text(encoding="utf-8"))
        self.client.turns.return_value = [{"turnId": "first"}]
        self.assertEqual(refresh(self.client, self.path)["status"], "reply_unknown")
        self.client.turns.return_value.append(
            {"turnId": "second", "prompt": "private prompt", "stage": "Sent"})
        self.assertNotIn("private prompt", str(self.run_cli("turns", "--state", str(self.path))))
        self.assertEqual(refresh(self.client, self.path)["lastTurnId"], "second")
        self.client.reply.assert_called_once()

    def test_invalid_changes_and_definitive_rejection_keep_prior_state(self):
        self.begin_paid()
        before = read_state(self.path)
        for options in ({"target_count": 0}, {"add_fields": ("id",)}, {"no_proxy": True, "country": "US"}):
            with self.assertRaises(ValueError):
                send_reply(self.client, self.path, "change", **options)
        self.client.reply.assert_not_called()
        self.client.reply.side_effect = ApiError(400, "InvalidInput", "bad")
        with self.assertRaises(ApiError):
            send_reply(self.client, self.path, "continue", no_proxy=True)
        self.assertEqual(before, read_state(self.path))

    def test_active_monitor_preserves_concurrent_changes_and_original_sse_id(self):
        self.run_cli(*self.begin)
        state = read_state(self.path)
        state["preview"] = {"seen": ["example"]}
        write_state(self.path, state)
        sent = Event()

        def events(task, cursor, *, stop):
            send_reply(self.client, self.path, "change", country="US", confirm_proxy_fees="US")
            sent.set()
            yield {"type": "TurnPromptAppended", "eventId": "101", "turnId": "first"}
            stop.wait(2)

        self.client.stream_events.side_effect = events
        self.client.event_history.return_value = []
        self.client.api_key = "fake"
        observed = []
        monitored = resume(self.client, self.path, 0.6, 1, observed.append)
        self.assertTrue(sent.is_set())
        self.assertEqual(observed[0]["type"], "TurnPromptAppended")
        self.assertEqual(monitored["lastEventId"], "101")
        self.assertEqual(monitored["proxyCountry"], "US")
        self.assertEqual(monitored["turnId"], "first")
        self.assertEqual(monitored["preview"], state["preview"])

    def test_transport_endpoints_and_payloads(self):
        client = OctoparseClient("test")
        with patch.object(client, "request") as request:
            client.locations()
            request.assert_called_with("GET", "/v2/tasks/cloud-agent/locations")
            client.turns("task")
            request.assert_called_with("GET", "/v2/tasks/task/cloud-agent/turns")
            client.create_dataset("title", "prompt", country="US")
            self.assertEqual(request.call_args.kwargs["body"]["country"], "US")
            client.reply("task", "more", country="JP")
            request.assert_called_with("POST", "/v2/tasks/task/cloud-agent/turns",
                                       body={"prompt": "more", "country": "JP"})

    def test_two_cli_processes_share_monitor_and_steering_state(self):
        self.run_cli(*self.begin)
        connected, posted = Event(), Event()
        posts = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, payload):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": payload}).encode())

            def do_GET(self):
                if self.path.endswith("/status"):
                    self.respond({"stage": "Executing", "latestTurn": {
                        "turnId": "second" if posted.is_set() else "first", "stage": "Sent"}})
                elif self.path.endswith("/locations"):
                    self.respond([{"code": "JP", "name": "Japan"}])
                elif "/events/history" in self.path:
                    self.respond([])
                elif self.path.endswith("/events"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.flush()
                    connected.set()
                    if posted.wait(6):
                        self.wfile.write(b'data: {"eventId":"123","type":"TurnPromptAppended",'
                                         b'"taskId":"task","turnId":"first"}\n\n')
                else:
                    self.send_error(404)

            def do_POST(self):
                posts.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.respond({"turnId": "second", "stage": "Pending"})
                posted.set()

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            command = [sys.executable, "-B", "-c",
                       "import os; os.environ['no_proxy']='127.0.0.1'; "
                       "from octoparse_one_shot import client, cli; "
                       f"client.BASE_URL='http://127.0.0.1:{server.server_port}'; "
                       "cli.load_api_key=lambda: 'test-only'; raise SystemExit(cli.main())"]
            monitor = subprocess.Popen(command + ["resume", "--state", str(self.path),
                                       "--interval", "1", "--timeout", "3"],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                self.assertTrue(connected.wait(6))
                switch = subprocess.run(command + self.steer + ["--country", "JP",
                                        "--confirm-proxy-fees", "JP"], capture_output=True, timeout=10)
                self.assertEqual(switch.returncode, 0, switch.stderr)
                self.assertEqual(json.loads(switch.stdout)["turnStage"], "Pending")
                out, err = monitor.communicate(timeout=10)
                self.assertEqual(monitor.returncode, 0, err)
                self.assertIn(b"TurnPromptAppended", err)
                self.assertEqual(json.loads(out)["proxyCountry"], "JP")
                saved = read_state(self.path)
                self.assertEqual((saved["turnId"], saved["lastTurnId"]), ("first", "second"))
                self.assertEqual(saved["lastEventId"], "123")
                self.assertEqual(len(posts), 1)
                self.assertEqual(posts[0][0], "/v2/tasks/task/cloud-agent/turns")
                self.assertEqual(posts[0][1]["country"], "JP")
            finally:
                if monitor.poll() is None:
                    monitor.kill()
                    monitor.communicate()
                server.shutdown()
