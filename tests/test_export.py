import csv
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from octoparse_one_shot.cli import main
from octoparse_one_shot.export import ExportError, export_cached
from octoparse_one_shot.state import write_state


SPEC = {
    "schemaVersion": 1,
    "source": "Example shop",
    "subject": "Example product",
    "recordType": "reviews",
    "scope": "public reviews",
    "sort": "newest first",
    "targetCount": 2,
    "fields": ["id", "text"],
    "dedupeKeys": ["id"],
    "outputFormat": "csv",
}


class ExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state_path = self.root / "run.state.json"
        self.pages_dir = self.root / "run.state.json.pages"
        self.pages_dir.mkdir()
        self.state = {
            "stateVersion": 1,
            "status": "complete",
            "taskId": "task-1",
            "spec": SPEC,
            "downloadComplete": True,
            "pageIndex": 2,
        }
        write_state(self.state_path, self.state)
        (self.pages_dir / "00000000.json").write_text(
            json.dumps([
                {"id": "a", "text": "first", "extra": 1},
                {"id": "a", "text": "duplicate"},
            ]),
            encoding="utf-8",
        )
        (self.pages_dir / "00000001.json").write_text(
            json.dumps([{"id": "b", "text": "=2+2", "extra": 2}]), encoding="utf-8"
        )

    def test_cli_exports_all_formats_without_credentials_or_state_changes(self):
        original_state = self.state_path.read_bytes()
        with patch("octoparse_one_shot.cli.load_api_key", side_effect=AssertionError("auth used")):
            for suffix in ("json", "jsonl", "csv"):
                output = self.root / f"reviews.{suffix}"
                stdout = StringIO()
                with redirect_stdout(stdout):
                    code = main([
                        "export", "--state", str(self.state_path), "--output", str(output)
                    ])
                self.assertEqual(code, 0)
                summary = json.loads(stdout.getvalue())
                self.assertEqual(summary["status"], "exported")
                self.assertEqual(summary["collectionStatus"], "complete")
                self.assertEqual(summary["rawCount"], 3)
                self.assertEqual(summary["uniqueCount"], 2)
                self.assertEqual(summary["savedCount"], 2)
                self.assertEqual(summary["outputPath"], str(output.resolve()))
        self.assertEqual(self.state_path.read_bytes(), original_state)
        json_rows = json.loads((self.root / "reviews.json").read_text())
        self.assertEqual(json_rows[1]["text"], "=2+2")
        jsonl_rows = [
            json.loads(line) for line in (self.root / "reviews.jsonl").read_text().splitlines()
        ]
        self.assertEqual(jsonl_rows[0]["extra"], 1)
        with (self.root / "reviews.csv").open(encoding="utf-8-sig", newline="") as stream:
            csv_rows = list(csv.DictReader(stream))
        self.assertEqual(csv_rows[1]["text"], "'=2+2")

    def test_rejects_incomplete_cache_missing_page_and_implicit_overwrite(self):
        output = self.root / "reviews.json"
        self.state["downloadComplete"] = False
        write_state(self.state_path, self.state)
        with self.assertRaisesRegex(ExportError, "incomplete"):
            export_cached(self.state_path, output)
        self.assertFalse(output.exists())

        self.state["downloadComplete"] = True
        write_state(self.state_path, self.state)
        (self.pages_dir / "00000001.json").unlink()
        with self.assertRaisesRegex(ExportError, "cannot read cached page"):
            export_cached(self.state_path, output)
        self.assertFalse(output.exists())

        (self.pages_dir / "00000001.json").write_text("[]", encoding="utf-8")
        export_cached(self.state_path, output)
        original = output.read_bytes()
        with self.assertRaisesRegex(ExportError, "already exists"):
            export_cached(self.state_path, output)
        self.assertEqual(output.read_bytes(), original)
        with self.assertRaisesRegex(ExportError, "run state"):
            export_cached(self.state_path, self.state_path, overwrite=True)


if __name__ == "__main__":
    unittest.main()
