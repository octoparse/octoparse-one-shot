import json
from threading import Event
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO

from octoparse_one_shot.client import ApiError, OctoparseClient, TransportError


class Response:
    status = 200

    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return json.dumps(self.data).encode()


class ClientTests(unittest.TestCase):
    @patch("octoparse_one_shot.client.time.sleep")
    @patch("octoparse_one_shot.client.urlopen", side_effect=TimeoutError)
    def test_check_has_one_short_attempt(self, open_url, sleep):
        with self.assertRaises(TransportError):
            OctoparseClient("test").check_auth()
        open_url.assert_called_once()
        self.assertEqual(open_url.call_args.kwargs["timeout"], 5)
        sleep.assert_not_called()

    @patch("octoparse_one_shot.client.AUTH_TIMEOUT", 0.1)
    @patch("octoparse_one_shot.client.urlopen")
    def test_check_deadline_includes_stalled_dns(self, open_url):
        release = Event()
        def stalled(*args, **kwargs):
            release.wait(3)
            return Response({})
        open_url.side_effect = stalled
        start = time.monotonic()
        try:
            with self.assertRaisesRegex(TransportError, "timed out"):
                OctoparseClient("test").check_auth()
            self.assertLess(time.monotonic() - start, 2)
        finally:
            release.set()

    @patch("octoparse_one_shot.client.time.sleep")
    @patch("octoparse_one_shot.client.urlopen")
    def test_collection_retry_policy_unchanged(self, open_url, sleep):
        open_url.side_effect = [TimeoutError(), TimeoutError(), Response({"data": {"stage": "running"}})]
        client = OctoparseClient("test")
        self.assertEqual(client.status("test"), {"stage": "running"})
        self.assertEqual(open_url.call_count, 3)
        self.assertEqual(open_url.call_args.kwargs["timeout"], 30)
        self.assertEqual(sleep.call_count, 2)
        open_url.reset_mock()
        open_url.side_effect = TimeoutError()
        with self.assertRaises(TransportError):
            client.create_dataset("test", "test")
        open_url.assert_called_once()

    @patch("octoparse_one_shot.client.urlopen")
    def test_create_dataset_uses_api_key_and_dataset_mode(self, open_url):
        open_url.return_value = Response({"requestId": None, "error": None, "data": {"taskId": "t1"}})
        result = OctoparseClient("secret").create_dataset("商品评论", "Find reviews")
        self.assertEqual(result["taskId"], "t1")
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_header("X-api-key"), "secret")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "https://openapi.octoparse.com/v2/tasks/cloud-agent")
        self.assertEqual(json.loads(request.data), {
            "mode": "Dataset", "title": "商品评论", "prompt": "Find reviews",
        })

    @patch("octoparse_one_shot.client.urlopen")
    def test_turn_uses_prompt(self, open_url):
        open_url.return_value = Response({"data": {"turnId": "t2"}})
        OctoparseClient("secret").reply("t1", "Shanghai")
        request = open_url.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/v2/tasks/t1/cloud-agent/turns"))
        self.assertEqual(json.loads(request.data), {"prompt": "Shanghai"})

    @patch("octoparse_one_shot.client.urlopen")
    def test_api_error_preserves_code(self, open_url):
        body = json.dumps({"error": {"code": "InvalidApiKey", "message": "bad key"}}).encode()
        open_url.side_effect = HTTPError("https://example.test", 401, "Unauthorized", {}, BytesIO(body))
        with self.assertRaises(ApiError) as caught:
            OctoparseClient("secret").check_auth()
        self.assertEqual(caught.exception.code, "InvalidApiKey")
        self.assertEqual(caught.exception.status, 401)


if __name__ == "__main__":
    unittest.main()
