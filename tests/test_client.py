import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from io import BytesIO

from octoparse_one_shot.client import ApiError, OctoparseClient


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
    @patch("octoparse_one_shot.client.urlopen")
    def test_create_dataset_uses_api_key_and_dataset_mode(self, open_url):
        open_url.return_value = Response({"requestId": None, "error": None, "data": {"taskId": "t1"}})
        result = OctoparseClient("secret").create_dataset("Find reviews")
        self.assertEqual(result["taskId"], "t1")
        request = open_url.call_args.args[0]
        self.assertEqual(request.get_header("X-api-key"), "secret")
        self.assertEqual(json.loads(request.data)["mode"], "Dataset")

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
