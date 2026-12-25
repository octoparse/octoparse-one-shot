from contextlib import redirect_stdout
import csv
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, OctoparseClient
from octoparse_one_shot.export import export_cached, source_key
from octoparse_one_shot.preview import _sample
from octoparse_one_shot.state import write_state


class ViewTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "run.state.json"
        self.spec = dict(schemaVersion=1, source="example", subject="shops", recordType="listings",
                         scope="public", sort="latest", targetCount=20, dedupeKeys=["name"],
                         fields=["name", "address", "website", "email"], outputFormat="csv")
        self.state = dict(stateVersion=1, taskId="demo", status="running", spec=self.spec,
                          preview={"seen": [str(i) for i in range(10)], "offset": 125, "read": 80})
        self.api = Mock(spec=OctoparseClient)
        self.api.api_key = "test-only-key"
        self.row = {"company_name": "Sample", "address": "Street", "official_website": "example.test",
                    "public_contact_email": "office@example.test", "google_maps_listing_url": "maps.test"}
        self.api.data.return_value = {"items": [self.row], "total": 80, "offset": 29, "restTotal": 79}

    def view(self, *args, code=0, key="test-only-key"):
        with patch("octoparse_one_shot.cli.load_api_key", return_value=key), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.api), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["view", *args]), code, out.getvalue())
        return json.loads(out.getvalue())

    def test_id_only_no_state_or_other_commands(self):
        result = self.view("--task-id", "demo")
        self.api.data.assert_called_once_with("demo", None, 0, size=5)
        self.assertEqual(len(self.api.method_calls), 1)
        self.assertEqual(result["scope"], "task")
        self.assertEqual(result["rows"], [self.row])
        self.assertEqual((result["rawTotal"], result["nextOffset"]), (80, 29))
        self.assertFalse(self.path.exists())

    def test_running_lot_ignores_auto_limit_and_preserves_state(self):
        write_state(self.path, self.state)
        before = self.path.read_bytes()
        self.api.executions.return_value = [{"dataLot": {"lotNo": "old"}}, {"dataLot": {"lotNo": "new"}}]
        result = self.view("--state", str(self.path))
        self.api.data.assert_called_once_with("demo", "new", 0, size=5)
        self.assertEqual(result["rows"], [self.row])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.api.reply.assert_not_called()
        self.api.create_dataset.assert_not_called()

    def test_new_execution_without_rows_never_shows_an_older_lot(self):
        write_state(self.path, self.state)
        self.api.executions.return_value = [{"dataLot": {"lotNo": "old"}}, {}]
        self.assertEqual(self.view("--state", str(self.path))["status"], "no_data_yet")
        self.api.data.assert_not_called()

    def test_explicit_lot_and_offset(self):
        self.view("--task-id", "demo", "--lot-no", "12", "--offset", "27", "--limit", "2")
        self.api.data.assert_called_once_with("demo", "12", 27, size=2)

    def test_empty_redacted_and_nested_fields(self):
        self.api.data.return_value = {"items": [], "offset": 0, "total": 0}
        self.assertEqual(self.view("--task-id", "demo")["status"], "no_rows")
        self.api.data.return_value = {"items": [{"password": "private", "notes": "test-only-key",
                                                 "account": {"token": "secret", "title": "Example"},
                                                 "phones": ["123", "456"], "empty": ""}]}
        result = self.view("--task-id", "demo")
        self.assertEqual(result["rows"], [{"account.title": "Example", "phones": "123, 456"}])
        self.assertNotIn("test-only-key", str(result))
        self.api.data.return_value = {"items": [{"password": "private"}]}
        redacted = self.view("--task-id", "demo")
        self.assertEqual((redacted["rowsRead"], redacted["rows"]), (1, []))

    def test_bounds_credentials_and_account_errors(self):
        for args in (("--limit", "11"), ("--offset", "-1"), ("--lot-no", "")):
            self.view("--task-id", "demo", *args, code=1)
        self.assertEqual(self.view("--task-id", "demo", code=2, key="")["status"], "needs_auth")
        self.api.data.assert_not_called()
        self.api.data.side_effect = ApiError(400, "TaskNotBelongToYou", "Not found")
        result = self.view("--task-id", "demo", code=1)
        self.assertEqual(result["errorCode"], "TaskNotBelongToYou")
        self.assertNotIn("pricingUrl", result)

    def test_transport_omits_unspecified_lot(self):
        with patch("octoparse_one_shot.client.urlopen") as opened:
            response = opened.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"data":{"items":[]}}'
            OctoparseClient("fake").data("demo", None, 0, size=5)
            req = opened.call_args.args[0]
            self.assertEqual(req.get_method(), "GET")
            url = urlsplit(req.full_url)
            self.assertEqual(url.path, "/v2/tasks/demo/data")
            self.assertEqual(parse_qs(url.query), {"size": ["5"], "offset": ["0"]})

    def test_live_and_csv_use_same_unambiguous_fields_jsonl_keeps_source_keys(self):
        sample = _sample([self.row], self.spec, {}, "test-only-key")
        self.assertEqual(sample[0], dict(name="Sample", address="Street", website="example.test",
                                         email="office@example.test"))
        self.state.update(status="partial", pageIndex=1, downloadComplete=True)
        write_state(self.path, self.state)
        pages = self.root / "run.state.json.pages"
        pages.mkdir()
        (pages / "00000000.json").write_text(json.dumps([self.row]), encoding="utf-8")
        result = export_cached(self.path, self.root / "demo.csv")
        self.assertEqual(result["missingFields"], [])
        with (self.root / "demo.csv").open(encoding="utf-8-sig") as stream:
            self.assertEqual(list(csv.DictReader(stream)), sample)
        export_cached(self.path, self.root / "demo.jsonl")
        self.assertEqual(json.loads((self.root / "demo.jsonl").read_text()), self.row)

    def test_exact_wins_conflicting_aliases_stay_unresolved(self):
        self.assertEqual(source_key(self.row, "Company Name"), "company_name")
        self.assertEqual(source_key(self.row, "官网"), "official_website")
        self.assertEqual(source_key(dict(self.row, email="x"), "email"), "email")
        self.assertIsNone(source_key(dict(self.row, contact_email="x"), "email"))
        self.assertIsNone(source_key({"email": "x"}, "public_contact_email"))
