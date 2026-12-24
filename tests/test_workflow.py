import json
from pathlib import Path
import tempfile
import unittest

from octoparse_one_shot.spec import CollectionSpec, SpecError
from octoparse_one_shot.state import read_state
from octoparse_one_shot.workflow import WorkflowError, refresh, send_reply, start


SPEC = {
    "schemaVersion": 1,
    "source": "Example shop",
    "subject": "Example product",
    "recordType": "reviews",
    "scope": "public product reviews",
    "sort": "newest first",
    "targetCount": 2,
    "fields": ["id", "text"],
    "dedupeKeys": ["id"],
    "outputFormat": "csv",
}


class FakeClient:
    def __init__(self):
        self.creates = 0
        self.replies = []
        self.stage = "Completed"
        self.pages = [
            {"offset": 2, "restTotal": 1, "data": [{"id": "a", "text": "hello"}, {"id": "a", "text": "same"}]},
            {"offset": 3, "restTotal": 0, "data": [{"id": "b", "text": "=2+2"}]},
        ]
        self.offsets = []

    def create_dataset(self, title, prompt):
        self.title = title
        self.prompt = prompt
        self.creates += 1
        return {"taskId": "task-1", "turnId": "turn-1"}

    def status(self, task_id):
        return {"stage": self.stage}

    def executions(self, task_id):
        return [{"dataLot": {"lotNo": "9007199254740999", "endedAt": "2026-01-01T00:00:00Z"}}]

    def data(self, task_id, lot_no, offset):
        self.offsets.append(offset)
        return self.pages[len(self.offsets) - 1]

    def event_history(self, task_id):
        return [{"type": "TurnStarted"}, {"type": "MessageCompleted", "payload": {"text": "Which region?"}}]

    def reply(self, task_id, message):
        self.replies.append(message)
        return {"turnId": "turn-2"}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.spec_path = self.root / "spec.json"
        self.spec_path.write_text(json.dumps(SPEC), encoding="utf-8")
        self.state_path = self.root / "run.state.json"
        self.output_path = self.root / "reviews.csv"
        self.client = FakeClient()

    def test_complete_export_follows_server_offsets_and_deduplicates(self):
        start(self.client, self.spec_path, self.state_path, self.output_path)
        result = refresh(self.client, self.state_path)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["savedCount"], 2)
        self.assertEqual(result["rawCount"], 3)
        self.assertEqual(self.client.offsets, [0, 2])
        self.assertEqual(result["lotNo"], "9007199254740999")
        self.assertIn("'=2+2", self.output_path.read_text(encoding="utf-8-sig"))
        self.assertIn('"text": "=2+2"', self.output_path.with_suffix(".jsonl").read_text())
        refresh(self.client, self.state_path)
        self.assertEqual(self.client.offsets, [0, 2])
        with self.assertRaises(WorkflowError):
            start(self.client, self.spec_path, self.state_path, self.output_path)
        self.assertEqual(self.client.creates, 1)

    def test_agent_question_and_reply(self):
        self.client.stage = "Answered"
        start(self.client, self.spec_path, self.state_path, self.output_path)
        waiting = refresh(self.client, self.state_path)
        self.assertEqual(waiting["status"], "waiting_for_user")
        self.assertEqual(waiting["agentMessage"], "Which region?")
        replied = send_reply(self.client, self.state_path, "Shanghai")
        self.assertEqual(replied["status"], "running")
        self.assertEqual(self.client.replies, ["Shanghai"])

    def test_partial_result_is_not_reported_as_complete(self):
        self.client.pages = [{"offset": 1, "restTotal": 0, "data": [{"id": "a", "text": "hi"}]}]
        start(self.client, self.spec_path, self.state_path, self.output_path)
        self.assertEqual(refresh(self.client, self.state_path)["status"], "partial")

    def test_title_limit_preserves_full_prompt(self):
        subject = "商品" * 150
        self.spec_path.write_text(json.dumps(dict(SPEC, subject=subject)), encoding="utf-8")
        start(self.client, self.spec_path, self.state_path, self.output_path)
        self.assertEqual(self.client.title, subject[:256])
        self.assertIn(subject, self.client.prompt)
        self.assertIn("Target: 2 distinct valid records", self.client.prompt)

    def test_oversized_prompt_stops_before_creating_state(self):
        self.spec_path.write_text(json.dumps(dict(SPEC, scope="x" * 100000)), encoding="utf-8")
        with self.assertRaisesRegex(WorkflowError, "100000"):
            start(self.client, self.spec_path, self.state_path, self.output_path)
        self.assertFalse(self.state_path.exists())
        self.assertEqual(self.client.creates, 0)

    def test_unknown_creation_outcome_prevents_duplicate_post(self):
        def fail(title, prompt):
            raise TimeoutError("lost response")

        self.client.create_dataset = fail
        with self.assertRaises(TimeoutError):
            start(self.client, self.spec_path, self.state_path, self.output_path)
        self.assertEqual(read_state(self.state_path)["status"], "creation_unknown")
        with self.assertRaises(WorkflowError):
            refresh(self.client, self.state_path)

    def test_unresolved_questions_block_collection(self):
        bad = dict(SPEC, openQuestions=["Which product?"])
        with self.assertRaises(SpecError):
            CollectionSpec.from_dict(bad)

    def test_download_recovers_from_interrupted_page(self):
        start(self.client, self.spec_path, self.state_path, self.output_path)
        original_data = self.client.data
        interrupted = False

        def flaky(task_id, lot_no, offset):
            nonlocal interrupted
            if offset == 2 and not interrupted:
                interrupted = True
                raise TimeoutError("temporary failure")
            return original_data(task_id, lot_no, offset)

        self.client.data = flaky
        with self.assertRaises(TimeoutError):
            refresh(self.client, self.state_path)
        checkpoint = read_state(self.state_path)
        self.assertEqual(checkpoint["pageIndex"], 1)
        self.assertEqual(checkpoint["nextOffset"], 2)
        self.assertEqual(refresh(self.client, self.state_path)["status"], "complete")
        self.assertEqual(self.client.creates, 1)


if __name__ == "__main__":
    unittest.main()
