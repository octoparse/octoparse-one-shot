import csv
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, OctoparseClient, TransportError
from octoparse_one_shot.export import ExportError, export_cached, export_task
from octoparse_one_shot.preview import view_data
from octoparse_one_shot.progress import resume
from octoparse_one_shot.state import read_state, write_state
from octoparse_one_shot.workflow import refresh


def page(*rows, offset=0, rest=0):
    return {"data": list(rows), "offset": offset, "restTotal": rest}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "run.state.json"
        self.output = root / "rows.csv"
        self.spec = dict(schemaVersion=1, source="shop", subject="fruit", recordType="items",
                         scope="public", sort="latest", fields=["id", "name"], dedupeKeys=["id"],
                         outputFormat="csv", targetCount=2)
        self.state = dict(stateVersion=1, status="running", spec=self.spec, taskId="t",
                          outputPath=str(self.output), preview={"lotNo": "old", "offset": 50,
                                                                "seen": [], "read": 1})
        write_state(self.path, self.state)
        self.client = Mock(spec=OctoparseClient)
        self.client.status.return_value = {"stage": "Failed", "failureKind": "CloudTimeout"}
        self.first = {"id": 1, "name": "pear"}
        self.second = {"id": 2, "name": "apple"}
        self.client.data.return_value = page(self.first)

    def cli(self, *args, code=0):
        with patch("octoparse_one_shot.cli.load_api_key", return_value="fake"), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(main(list(args)), code, out.getvalue())
        return json.loads(out.getvalue())

    def test_failure_keeps_remote_outcome_and_exports_even_at_target(self):
        self.client.data.side_effect = [page(self.first, self.first, offset=39, rest=1),
                                        page(self.second, offset=61)]
        result = self.cli("resume", "--state", str(self.path))
        self.assertEqual((result["status"], result["agentStage"], result["failureKind"]),
                         ("failed", "Failed", "CloudTimeout"))
        self.assertEqual((result["exportStatus"], result["rawCount"], result["uniqueCount"],
                          result["savedCount"], result["targetCount"]), ("exported", 3, 2, 2, 2))
        self.assertEqual(result["outputPath"], str(self.output))
        self.assertEqual(len(Path(result["jsonlPath"]).read_text().splitlines()), 2)
        self.assertIn("apple", self.output.read_text(encoding="utf-8-sig"))
        self.assertEqual(self.cli("status", "--state", str(self.path)), result)
        self.assertEqual(self.client.mock_calls, [call.status("t"), call.data("t", None, 0),
                                                  call.data("t", None, 39)])
        copy = export_cached(self.path, self.output.with_suffix(".json"))
        self.assertEqual(copy["collectionStatus"], "failed")

    def test_cancel_exports_without_waiting_for_a_closed_lot(self):
        self.client.status.return_value = {"stage": "Cancelled"}
        result = self.cli("cancel", "--state", str(self.path))
        self.client.cancel.assert_called_once_with("t")
        self.assertEqual((result["status"], result["savedCount"]), ("cancelled", 1))
        self.assertTrue(self.output.is_file())
        self.client.executions.assert_not_called()

    def test_older_failed_state_can_recover_and_preview_once(self):
        write_state(self.path, dict(self.state, status="failed", agentStage="Failed"))
        samples = []
        for _ in range(2):
            resume(self.client, self.path, 0, 1, preview=samples.append)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]["rows"][0]["name"], "pear")
        self.assertEqual(view_data(self.client, state=read_state(self.path))["rowsRead"], 1)
        self.client.executions.assert_not_called()
        self.client.status.assert_not_called()

    def test_failed_no_rows_or_unavailable_does_not_claim_a_file_and_can_retry(self):
        self.client.data.side_effect = [ApiError(503, "Offline", "private"), page(), page(self.first)]
        for expected in ("unavailable", "empty"):
            result = self.cli("resume", "--state", str(self.path))
            self.assertEqual((result["status"], result["exportStatus"]), ("failed", expected))
            self.assertIsNone(result["outputPath"])
            self.assertFalse(self.output.exists())
            self.assertNotIn("private", self.path.read_text())
        result = refresh(self.client, self.path)
        self.assertEqual(result["savedCount"], 1)
        self.assertNotIn("exportError", result)

    def test_interrupted_recovery_delivers_first_page_and_resumes_at_checkpoint(self):
        self.client.data.side_effect = [page(self.first, offset=37, rest=1), TransportError("down"),
                                        page(self.second)]
        first = self.cli("resume", "--state", str(self.path))
        self.assertEqual((first["status"], first["exportStatus"], first["savedCount"]),
                         ("failed", "interrupted", 1))
        self.assertTrue(Path(first["outputPath"]).is_file())
        self.assertFalse(read_state(self.path)["downloadComplete"])
        last = self.cli("resume", "--state", str(self.path))
        self.assertEqual((last["status"], last["exportStatus"], last["savedCount"]),
                         ("failed", "exported", 2))
        self.assertEqual(self.client.data.call_args_list, [call("t", None, n) for n in (0, 37, 37)])

    def test_interrupted_completed_lot_writes_rows_before_returning_error(self):
        self.client.status.return_value = {"stage": "Completed"}
        self.client.executions.return_value = [{"dataLot": {"lotNo": "lot", "endedAt": "now"}}]
        self.client.data.side_effect = [page(self.first, offset=37, rest=1), TransportError("down"),
                                        page(self.second)]
        first = self.cli("resume", "--state", str(self.path), code=1)
        self.assertEqual((first["exportStatus"], first["savedCount"]), ("interrupted", 1))
        self.assertTrue(Path(first["outputPath"]).is_file())
        last = self.cli("resume", "--state", str(self.path))
        self.assertEqual((last["status"], last["savedCount"]), ("complete", 2))
        self.assertNotIn("exportError", last)

    def test_missing_or_empty_final_lot_checks_task_data(self):
        self.client.status.return_value = {"stage": "Completed"}
        for lot in (None, {"endedAt": "now"}, {"endedAt": "now", "lotNo": "last"}):
            write_state(self.path, self.state)
            self.client.executions.return_value = [{"dataLot": lot}]
            self.client.data.side_effect = lambda task, number, cursor: page() if number else page(self.first)
            result = refresh(self.client, self.path)
            self.assertEqual((result["status"], result["savedCount"]), ("partial", 1))
            self.assertEqual(result["exportScope"], "task")

    def test_raw_snapshot_without_state_keeps_duplicates_and_source_columns(self):
        self.client.data.side_effect = [page(self.first, self.first, offset=13, rest=1),
                                        page({"company_name": "test", "=formula": "=unsafe"})]
        before = self.path.read_bytes()
        result = self.cli("export", "--task-id", "t", "--output", str(self.output))
        self.assertEqual(result["savedCount"], 3)
        with self.output.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[-1]["name"], "")
        self.assertEqual(rows[-1]["'=formula"], "'=unsafe")
        self.assertEqual(before, self.path.read_bytes())
        with self.assertRaises(ExportError):
            export_task(self.client, "t", self.output)
        self.assertEqual(self.client.mock_calls, [call.data("t", None, 0), call.data("t", None, 13)])

    def test_raw_snapshot_empty_and_interrupted(self):
        self.client.data.side_effect = [page(), page(self.first, offset=13, rest=1), TransportError("down")]
        self.assertEqual(export_task(self.client, "t", self.output)["status"], "empty")
        self.assertFalse(self.output.exists())
        result = export_task(self.client, "t", self.output)
        self.assertEqual((result["exportStatus"], result["savedCount"]), ("interrupted", 1))
        self.assertTrue(self.output.exists())
