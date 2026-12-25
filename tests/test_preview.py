from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, TransportError
from octoparse_one_shot.preview import _read
from octoparse_one_shot.progress import resume
from octoparse_one_shot.state import read_state, write_state


def page(offset, *rows):
    return {"offset": offset, "restTotal": 0, "items": list(rows)}


class Dataset:
    api_key = "fake-secret"

    def __init__(self):
        self.lot = "lot1"
        self.requests = []
        self.stage = "Running"
        self.closed = False
        self.pages = {}
        self.saved = [{"id": 1, "name": "梨"}, {"id": 2, "name": "桃"}]

    def status(self, task):
        return {"stage": self.stage}

    def executions(self, task):
        lot = {"lotNo": self.lot}
        if self.closed:
            lot["endedAt"] = "2026-01-01T00:00:00Z"
        return {"executions": [{"dataLot": {"lotNo": "old"}}, {"dataLot": lot}]}

    def data(self, task, lot, offset, size=500):
        self.requests.append((task, lot, offset))
        if self.closed:
            return page(901, *self.saved)
        return self.pages.get(offset, page(offset))


class PreviewTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "run.state.json"
        self.spec = dict(schemaVersion=1, source="example", subject="fruit", recordType="rows",
                         scope="public", sort="latest", fields=["id", "name"], dedupeKeys=["id"],
                         outputFormat="csv", targetCount=15)
        write_state(self.path, dict(stateVersion=1, taskId="task", status="running",
                                    outputPath=str(root / "rows.csv"), spec=self.spec))
        self.api = Dataset()
        self.rows = []

    def test_live_pages_then_waiting_lot_then_independent_final_export(self):
        self.api.pages[0] = dict(page(72, self.api.saved[0]), total=1)
        self.api.pages[72] = dict(page(89, *self.api.saved), total=3)
        self.api.saved.insert(1, self.api.saved[0])

        def show(update):
            self.rows.append(update)
            if len(self.rows) == 1:
                self.api.stage = "Completed"
            else:
                self.api.closed = True

        result = resume(self.api, self.path, 3, 0.04, preview=show)
        self.assertEqual([item["rows"] for item in self.rows], [
            [{"id": "1", "name": "梨"}], [{"id": "2", "name": "桃"}]])
        self.assertEqual([item["rawTotal"] for item in self.rows], [1, 3])
        self.assertEqual(self.api.requests[:2], [("task", "lot1", 0), ("task", "lot1", 72)])
        self.assertEqual(self.api.requests[-1], ("task", "lot1", 0))
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["rawCount"], result["savedCount"]), (3, 2))
        self.assertEqual(result["spec"]["targetCount"], 15)
        self.assertEqual(result["nextOffset"], 901)
        self.assertEqual(result["preview"]["offset"], 89)
        self.assertNotIn("梨", self.path.read_text(encoding="utf-8"))

    def test_resume_checkpoints_and_silent_empty_polls(self):
        self.api.pages[0] = page(71, self.api.saved[0])
        result = resume(self.api, self.path, 0.25, 0.05, preview=self.rows.append)
        self.assertEqual(result["status"], "running")
        self.assertEqual(len(self.rows), 1)
        self.assertNotIn("rawTotal", self.rows[0])
        self.assertNotIn("lotNo", result)
        self.assertNotIn("nextOffset", result)
        self.assertFalse(self.path.with_name(self.path.name + ".pages").exists())
        self.api.requests.clear()
        self.api.pages[71] = page(96, *self.api.saved)
        resume(self.api, self.path, 0.25, 0.05, preview=self.rows.append)
        self.assertEqual(self.api.requests[0], ("task", "lot1", 71))
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(self.rows[1]["rows"], [{"id": "2", "name": "桃"}])
        self.assertEqual(self.rows[1]["rowsRead"], 3)

    def test_lot_change_resets_offset_but_keeps_displayed_rows(self):
        self.api.pages[0] = page(9, self.api.saved[0])
        previous, _ = _read(self.api, "task", self.spec, {}, Event())
        self.api.lot = "lot2"
        current, update = _read(self.api, "task", self.spec, previous, Event())
        self.assertEqual(self.api.requests[-1], ("task", "lot2", 0))
        self.assertEqual(current["read"], 1)
        self.assertEqual(update["rows"], [])
        self.assertEqual(update["shownCount"], 1)

    def test_first_ten_in_order_then_changed_totals_only(self):
        self.api.pages[0] = dict(page(21, *({"id": i} for i in range(14))), total=14)
        checkpoint, first = _read(self.api, "task", self.spec, {}, Event())
        self.assertEqual([r["id"] for r in first["rows"]], [str(i) for i in range(10)])
        self.assertEqual(first["rawTotal"], 14)
        self.api.pages[21] = dict(page(22, {"id": 14, "name": "hidden"}), total=25)
        with patch.object(self.api, "data", wraps=self.api.data) as data:
            checkpoint, update = _read(self.api, "task", self.spec, checkpoint, Event())
            data.assert_called_once_with("task", "lot1", 21, size=1)
        self.assertEqual((update["rows"], update["rawTotal"], update["shownCount"]), ([], 25, 10))
        self.assertNotIn("hidden", str(update))
        self.api.pages[22] = dict(page(24, {"id": 15}), total=25)
        checkpoint, unchanged = _read(self.api, "task", self.spec, checkpoint, Event())
        self.assertIsNone(unchanged)
        self.assertEqual(checkpoint["offset"], 24)
        self.api.pages[24] = dict(page(24), total=31)
        checkpoint, increased = _read(self.api, "task", self.spec, checkpoint, Event())
        self.assertEqual((increased["rows"], increased["rawTotal"]), ([], 31))
        self.assertIsNone(_read(self.api, "task", self.spec, checkpoint, Event()))
        self.api.lot = "lot2"
        _, next_lot = _read(self.api, "task", self.spec, checkpoint, Event())
        self.assertEqual(next_lot["rows"], [])

    def test_seven_plus_three_then_counts_across_resumes_and_export(self):
        self.api.saved = [{"id": i, "name": str(i)} for i in range(19)]
        self.api.pages[0] = page(20, *self.api.saved[:7])
        resume(self.api, self.path, 0.25, 0.04, preview=self.rows.append)
        self.api.pages[20] = page(40, *self.api.saved[6:12])
        self.api.pages[40] = page(51, *self.api.saved[12:16])
        resume(self.api, self.path, 0.4, 0.04, preview=self.rows.append)
        self.api.stage = "Completed"
        self.api.closed = True
        result = resume(self.api, self.path, 1, 0.04, preview=self.rows.append)
        self.assertEqual([len(item["rows"]) for item in self.rows], [7, 3, 0])
        self.assertEqual([item["rowsRead"] for item in self.rows], [7, 13, 17])
        self.assertEqual([row["id"] for item in self.rows for row in item["rows"]],
                         [str(i) for i in range(10)])
        self.assertEqual(result["savedCount"], 15)
        self.assertEqual(result["rawCount"], 19)
        self.assertEqual(len(result["preview"]["seen"]), 10)

    def test_final_export_fills_only_unused_slots_from_the_start(self):
        self.api.saved = [{"id": i, "name": str(i)} for i in range(15)]
        self.api.pages[0] = page(17, *self.api.saved[:8])
        resume(self.api, self.path, 0.25, 0.04, preview=self.rows.append)
        self.api.stage = "Completed"
        self.api.closed = True
        resume(self.api, self.path, 1, 0.04, preview=self.rows.append)
        self.assertEqual([item["source"] for item in self.rows], ["data", "export"])
        self.assertEqual([r["id"] for r in self.rows[1]["rows"]], ["8", "9"])
        self.assertEqual(self.rows[1]["shownCount"], 10)

    def test_limits_redaction_and_requested_fields_only(self):
        self.spec["fields"] = ["id", "password", "密钥", "name", "value", "url", "notes", "extra"]
        self.api.pages[0] = page(9, *[
            {"id": i, "name": "x\n\x1b" + "果" * 200, "value": "fake-secret",
             "url": "https://example.test/?token=hidden", "notes": {"hidden": "nested"},
             "password": "hidden", "密钥": "hidden", "other": "hidden", "extra": "hidden"}
            for i in range(12)])
        checkpoint, update = _read(self.api, "task", self.spec, {}, Event())
        self.assertEqual([item["id"] for item in update["rows"]], [str(i) for i in range(10)])
        self.assertEqual(len(update["rows"][0]), 5)
        self.assertEqual(len(update["rows"][0]["name"]), 96)
        self.assertNotRegex(str(update), r"fake-secret|hidden|nested|\\n|\\x1b")
        self.assertNotIn("果", str(checkpoint))

    def test_no_lot_or_bad_page_does_not_advance(self):
        for items in ([], [{"dataLot": {"lotNo": "old"}}, {}],
                      [{"dataLot": {"lotNo": "closed", "endedAt": "2026-01-01"}}],
                      [{"result": "Superseded", "dataLot": {"lotNo": "old"}}]):
            with patch.object(self.api, "executions", return_value=items):
                self.assertIsNone(_read(self.api, "task", self.spec, {}, Event()))
        self.assertEqual(self.api.requests, [])
        for malformed in (page(0, {"id": 1}), page(True, {"id": 1}), page(1, "bad"), page(7)):
            self.api.pages[0] = malformed
            self.assertIsNone(_read(self.api, "task", self.spec, {}, Event()))

    def test_preview_failures_leave_status_checks_and_recovery_active(self):
        entries = self.api.executions("task")
        self.api.pages[0] = page(8, self.api.saved[0])
        attempts = iter([ApiError(403, "denied", "private"), TransportError("down"), entries])

        def poll(task):
            outcome = next(attempts, entries)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with patch.object(self.api, "executions", side_effect=poll):
            result = resume(self.api, self.path, 0.4, 0.04, preview=self.rows.append)
        self.assertEqual(result["status"], "running")
        self.assertEqual(len(self.rows), 1)

    def test_slow_preview_cannot_hold_up_cancellation(self):
        started, release = Event(), Event()

        def slow(task):
            started.set()
            release.wait(3)
            return []

        def status(task):
            return {"stage": "Cancelled" if started.is_set() else "Running"}

        try:
            with patch.object(self.api, "executions", side_effect=slow), \
                    patch.object(self.api, "status", side_effect=status):
                result = resume(self.api, self.path, 1, 0.04, preview=self.rows.append)
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(self.rows, [])
        finally:
            release.set()

    def test_fast_export_cli_preview_only_on_stderr_once(self):
        self.api.stage = "Completed"
        self.api.closed = True
        for first in (True, False):
            with patch.dict(os.environ, {"OCTOPARSE_API_KEY": "test"}), \
                    patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.api), \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                self.assertEqual(main(["resume", "--state", str(self.path), "--preview"]), 0)
            summary = json.loads(out.getvalue())
            self.assertEqual(summary["savedCount"], 2)
            self.assertNotIn("rows", summary)
            self.assertNotIn("preview", summary)
            if first:
                sample = json.loads(err.getvalue())
                self.assertEqual(sample["source"], "export")
                self.assertEqual(sample["rows"][0]["name"], "梨")
            else:
                self.assertEqual(err.getvalue(), "")

    def test_no_preview_by_default(self):
        resume(self.api, self.path, 0.08, 0.04, self.rows.append)
        self.assertEqual(self.api.requests, [])
        self.assertNotIn("preview", read_state(self.path))
