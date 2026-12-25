from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, OctoparseClient, TransportError
from octoparse_one_shot.events import MAX_FRAME, history, latest_message, parse_events
from octoparse_one_shot.progress import resume
from octoparse_one_shot.state import read_state, write_state


def event(number, kind, **data):
    return {"eventId": f"1234567890000-{number:06}", "taskId": "t", "turnId": "r",
            "type": kind, "data": data}


class Stream(BytesIO):
    status = 200
    headers = {"Content-Type": "text/event-stream; charset=utf-8"}


class EventTests(unittest.TestCase):
    def test_parser_heartbeats_multiline_utf8_and_truncation(self):
        raw = ('\ufeff: ping\r\n\r\nid: 10\r\nevent: ToolStarted\r\ndata: {"taskId":"t",\r\n'
               'data: "data":{"tool_name":"浏览"}}\r\n\r\n'
               'data: invalid\n\n: ping\n\ndata: []\n\n'
               'data: {"eventId":"11","type":"TurnCompleted"}\n\n'
               'data: {"eventId":"12","type":"TurnFailed"}\n')
        records = list(parse_events(BytesIO(raw.encode())))
        self.assertEqual(records, [
            {"eventId": "10", "type": "ToolStarted", "taskId": "t", "data": {"tool_name": "浏览"}},
            {"eventId": "11", "type": "TurnCompleted"},
        ])

    def test_frame_limit(self):
        with self.assertRaises(ValueError):
            list(parse_events(BytesIO(b"x" * (MAX_FRAME + 1))))

    @patch("octoparse_one_shot.client.urlopen")
    def test_stream_request_and_last_id(self, open_url):
        body = b"data: " + json.dumps(event(2, "TurnStarted")).encode() + b"\n\n"
        open_url.return_value = Stream(body)
        client = OctoparseClient("test-only-key", locale="ja")
        self.assertEqual(list(client.stream_events("a b", "cursor-1")), [event(2, "TurnStarted")])
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://openapi.octoparse.com/v2/tasks/a%20b/cloud-agent/events")
        self.assertEqual(request.get_header("X-api-key"), "test-only-key")
        self.assertEqual(request.get_header("Accept"), "text/event-stream")
        self.assertEqual(request.get_header("Last-event-id"), "cursor-1")
        self.assertTrue(open_url.return_value.closed)
        with self.assertRaises(ValueError):
            list(client.stream_events("t", "bad\r\nheader"))
        open_url.assert_called_once()

    @patch("octoparse_one_shot.client.urlopen")
    def test_stream_errors(self, open_url):
        client = OctoparseClient("test-only-key")
        response = Stream(b"{}")
        response.headers = {"Content-Type": "application/json"}
        open_url.return_value = response
        with self.assertRaises(TransportError):
            list(client.stream_events("t"))
        open_url.side_effect = HTTPError("https://example.test", 404, "not found", {}, BytesIO(b"secret"))
        with self.assertRaises(ApiError) as caught:
            list(client.stream_events("t"))
        self.assertEqual(caught.exception.status, 404)
        self.assertNotIn("secret", str(caught.exception))

    @patch("octoparse_one_shot.client.urlopen")
    def test_history_pagination_and_answer_blocks(self, open_url):
        def response(events, cursor):
            return Stream(json.dumps({"data": {"events": events, "nextCursor": cursor}}).encode())
        open_url.side_effect = [
            response([event(1, "MessageCompleted", text="older"), event(2, "TurnStarted")], "02"),
            response([event(3, "MessageCompleted", content=[
                {"type": "text", "text": "Which city?"}, {"type": "tool_use", "text": "hidden"}]),
                event(4, "MessageCompleted", content=[])], "04"),
            response([], "04"),
        ]
        self.assertEqual(latest_message(history(OctoparseClient("test"), "t")), "Which city?")
        self.assertEqual(open_url.call_count, 3)
        self.assertIn("after=02", open_url.call_args_list[1].args[0].full_url)


class Agent:
    api_key = "fake-secret"

    def __init__(self):
        self.stages = iter(["Running", "Completed"])
        self.calls = []
        self.events = []
        self.past = []

    def status(self, task):
        return {"stage": next(self.stages)}

    def event_history(self, task, after=None):
        return self.past

    def stream_events(self, task, cursor, *, stop):
        self.calls.append(cursor)
        yield from self.events

    def executions(self, task):
        return []


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.json"
        self.state = {"stateVersion": 1, "taskId": "t", "turnId": "r", "status": "running",
                      "spec": {"targetCount": 15, "locale": "en"}}
        write_state(self.file, self.state)
        self.client = Agent()
        self.updates = []

    def test_resume_merges_history_deduplicates_and_checks_turn_outcome(self):
        self.client.stages = iter(["Running", "Answered"])
        self.client.past = [event(1, "TurnStarted", prompt="never print"),
                            event(2, "MessageCompleted", content=[{"type": "text", "text": "Location?"}])]
        self.client.events = [
            *self.client.past,
            dict(event(12, "TurnFailed"), taskId="other"),
            event(3, "ToolStarted", tool_name="open_page", input="private"),
            event(3, "ToolStarted", tool_name="open_page"),
            event(4, "MessageDelta", text="fake-secret"),
            event(5, "ToolCompleted", tool_name="open_page", output="never print"),
            event(6, "TurnCompleted"),
        ]
        result = resume(self.client, self.file, 4, 10, self.updates.append)
        self.assertEqual(result["status"], "waiting_for_user")
        self.assertEqual(result["agentMessage"], "Location?")
        self.assertEqual(self.client.calls, [event(2, "")["eventId"]])
        self.assertEqual([x["type"] for x in self.updates],
                         ["TurnStarted", "MessageCompleted", "ToolStarted", "ToolCompleted", "TurnCompleted"])
        self.assertEqual(self.updates[2]["toolName"], "open_page")
        self.assertEqual(self.updates[0]["source"], "history")
        self.assertEqual(self.updates[2]["source"], "stream")
        self.assertNotRegex(str(self.updates), "never print|private|fake-secret|Location")
        self.assertEqual(read_state(self.file)["lastEventId"], event(6, "")["eventId"])

    def test_reconnect_with_checkpoint_and_reconcile_unknown_stage(self):
        self.state["lastEventId"] = event(1, "")["eventId"]
        write_state(self.file, self.state)
        self.client.stages = iter(["OtherStage", "StillWorking", "Failed"])
        def stream(task, cursor, *, stop):
            self.client.calls.append(cursor)
            yield event(2, "ToolStarted", tool_name="browser")
            if len(self.client.calls) == 1:
                raise TransportError("no connection")
            yield event(3, "TurnFailed")
        self.client.stream_events = stream
        result = resume(self.client, self.file, 5, 15, self.updates.append)
        self.assertEqual(self.client.calls, [event(i, "")["eventId"] for i in (1, 2)])
        self.assertEqual(result["status"], "failed")
        self.assertEqual([x["status"] for x in self.updates], ["progress", "polling", "progress"])

    def test_unsupported_stream_falls_back_to_polling(self):
        self.client.stages = iter(["Running", "Running", "Cancelled"])
        def unsupported(*args, **kwargs):
            raise ApiError(404, "StreamUnavailable", "do not echo")
        self.client.stream_events = unsupported
        result = resume(self.client, self.file, 2, 0.1, self.updates.append)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.updates, [{"status": "polling", "reason": "stream_unavailable"}])

    def test_stalled_reader_does_not_block_poll_or_timeout(self):
        stopped = Event()
        def silent(task, cursor, *, stop):
            if stop.wait(3):
                stopped.set()
            return iter(())
        self.client.stream_events = silent
        self.client.stages = iter(["Unrecognized", "Unrecognized"])
        start = time.monotonic()
        result = resume(self.client, self.file, 0.2, 15, self.updates.append)
        self.assertLess(time.monotonic() - start, 2)
        self.assertTrue(stopped.wait(1))
        self.assertEqual(result["agentStage"], "Unrecognized")
        self.assertEqual(result["status"], "running")

    def test_real_http_reports_before_eof_then_exports_from_confirmed_status(self):
        # Hold the response open until the foreground has received the first event.
        seen, sample_seen, done, release = Event(), Event(), Event(), Event()
        samples = []
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                requests.append(path)
                if path.endswith("/events"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    self.wfile.write(b": ping\n\ndata: " + json.dumps(
                        event(1, "ToolStarted", tool_name="browse")).encode() + b"\n\n")
                    self.wfile.flush()
                    if seen.wait(3) and sample_seen.wait(3):
                        done.set()
                        self.wfile.write(b"data: " + json.dumps(event(2, "TurnCompleted")).encode() + b"\n\n")
                        self.wfile.flush()
                        release.wait(4)
                    return
                if path.endswith("/status"):
                    result = {"stage": "Completed" if done.is_set() else "Running"}
                elif path.endswith("/events/history"):
                    result = {"events": []}
                elif path.endswith("/executions"):
                    lot = {"lotNo": "1"}
                    if done.is_set():
                        lot["endedAt"] = "2026-01-01T00:00:00Z"
                    result = [{"dataLot": lot}]
                elif path.endswith("/data"):
                    result = {"offset": 1, "restTotal": 0, "data": [{"id": "one"}]}
                else:
                    return self.send_error(404)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": result}).encode())

        def record(update):
            self.updates.append(update)
            if update.get("type") == "ToolStarted":
                seen.set()

        def preview(update):
            samples.append(update)
            sample_seen.set()

        output = self.file.with_name("rows.csv")
        self.state["spec"].update(schemaVersion=1, source="Example", subject="Item", recordType="rows",
                                  scope="public", sort="latest", fields=["id"], dedupeKeys=["id"],
                                  outputFormat="csv")
        self.state["outputPath"] = str(output)
        write_state(self.file, self.state)
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, \
                patch("octoparse_one_shot.client.BASE_URL", f"http://127.0.0.1:{server.server_port}"), \
                patch.dict(os.environ, {"no_proxy": "127.0.0.1"}):
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                result = resume(OctoparseClient("test-only-key"), self.file, 6, 20, record,
                                preview=preview)
            finally:
                release.set()
                server.shutdown()
        self.assertEqual([x["type"] for x in self.updates], ["ToolStarted", "TurnCompleted"])
        self.assertEqual([x["source"] for x in samples], ["data"])
        self.assertEqual(samples[0]["rows"], [{"id": "one"}])
        self.assertEqual(requests.count("/v2/tasks/t/data"), 2)
        self.assertEqual(requests.count("/v2/tasks/t/cloud-agent/status"), 2)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["spec"]["targetCount"], 15)
        self.assertEqual(result["savedCount"], 1)
        self.assertTrue(output.exists())

    def test_cli_stdout_is_one_summary_and_progress_goes_to_stderr(self):
        self.client.events = [event(1, "ToolStarted", tool_name="navigate"), event(2, "TurnCancelled")]
        self.client.stages = iter(["Running", "Cancelled"])
        out, err = StringIO(), StringIO()
        with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "test"}), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["resume", "--state", str(self.file)]), 0)
        summary = json.loads(out.getvalue())
        self.assertEqual(summary["status"], "cancelled")
        self.assertEqual(summary["targetCount"], 15)
        self.assertNotIn("lastEventId", summary)
        self.assertEqual([json.loads(line)["type"] for line in err.getvalue().splitlines()],
                         ["ToolStarted", "TurnCancelled"])

    def test_cli_repeated_waits_can_exit_zero_while_task_is_pending(self):
        self.client.stages = iter(["Running", "Completed", "Completed"])
        lots = iter([[], [{"dataLot": None}]])
        self.client.executions = lambda task: next(lots)
        with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "test"}), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client):
            for expected in ("running", "waiting_for_data_lot", "empty"):
                with redirect_stdout(StringIO()) as out:
                    self.assertEqual(main(["resume", "--state", str(self.file), "--timeout", "0"]), 0)
                summary = json.loads(out.getvalue())
                self.assertEqual(summary["status"], expected)
                self.assertEqual(summary["taskId"], "t")
                self.assertEqual(summary["targetCount"], 15)

    def test_cli_no_stream_and_already_complete_do_not_connect(self):
        self.client.stages = iter(["Running", "Cancelled"])
        out, err = StringIO(), StringIO()
        with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "test"}), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(main(["resume", "--state", str(self.file), "--no-stream", "--interval", "1"]), 0)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.client.calls, [])
        result = resume(self.client, self.file, 3, 1, self.updates.append)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.client.calls, [])
