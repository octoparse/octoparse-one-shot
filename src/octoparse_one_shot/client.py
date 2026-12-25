"""Narrow Octoparse API v2 transport with no third-party dependencies."""

from collections.abc import Iterator
from concurrent.futures import Future, TimeoutError as FutureTimeout
from http.client import HTTPException
import json
from threading import Event, Thread
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen

from .events import parse_events, valid_id

BASE_URL = "https://openapi.octoparse.com"
AUTH_TIMEOUT = 5


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, request_id: str | None = None):
        super().__init__(f"Octoparse {status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.request_id = request_id


class TransportError(RuntimeError):
    pass


class OctoparseClient:
    def __init__(self, api_key: str, *, locale: str = "zh-CN"):
        if not api_key.strip():
            raise ValueError("OCTOPARSE_API_KEY is empty")
        self.api_key = api_key.strip()
        self.locale = locale

    def request(
        self, method: str, path: str, *, body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None, timeout: float = 30, retry_get: bool = True,
    ) -> Any:
        url = BASE_URL + path
        if params:
            url += "?" + urlencode(params)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {
            "x-api-key": self.api_key,
            "Accept": "application/json",
            "Accept-Language": self.locale,
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(url, data=payload, headers=headers, method=method)
        attempts = 3 if method == "GET" and retry_get else 1
        for attempt in range(attempts):
            try:
                with urlopen(request, timeout=timeout) as response:
                    raw = response.read()
                    status = response.status
            except HTTPError as exc:
                raw = exc.read()
                status = exc.code
            except (URLError, TimeoutError, OSError) as exc:
                if attempt + 1 < attempts:
                    time.sleep(2**attempt)
                    continue
                raise TransportError(f"Octoparse connection failed: {exc}") from exc
            if status in (500, 502, 504) and attempt + 1 < attempts:
                time.sleep(2**attempt)
                continue
            try:
                result = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                raise ApiError(status, "InvalidResponse", "non-JSON response") from None
            if not isinstance(result, dict):
                raise ApiError(status, "InvalidResponse", "response is not an object")
            error = result.get("error")
            if status >= 400 or (isinstance(error, dict) and error.get("code")):
                details = error if isinstance(error, dict) else {}
                raise ApiError(
                    status,
                    str(details.get("code") or "HttpError"),
                    str(details.get("message") or "request failed").replace(self.api_key, "[redacted]"),
                    result.get("requestId"),
                )
            return result.get("data", result)
        raise AssertionError("unreachable")

    def check_auth(self) -> None:
        # A socket timeout alone does not bound DNS resolution or a slow response.
        # Only the read-only GET runs here. The caller owns all credential writes.
        checked: Future[None] = Future()

        def probe() -> None:
            try:
                self.request("GET", "/v2/tasks", params={"pageSize": 1},
                             timeout=AUTH_TIMEOUT, retry_get=False)
            except Exception as exc:
                checked.set_exception(exc)
            else:
                checked.set_result(None)

        Thread(target=probe, daemon=True).start()
        try:
            checked.result(timeout=AUTH_TIMEOUT)
        except FutureTimeout:
            raise TransportError("Octoparse connection check timed out") from None
        except (OSError, HTTPException):
            raise TransportError("Octoparse connection check failed") from None

    def locations(self) -> Any:
        return self.request("GET", "/v2/tasks/cloud-agent/locations")

    def turns(self, task_id: str) -> Any:
        return self.request("GET", f"/v2/tasks/{_segment(task_id)}/cloud-agent/turns")

    def create_dataset(self, title: str, prompt: str, *, country: str | None = None) -> dict[str, Any]:
        body = {"mode": "Dataset", "title": title, "prompt": prompt}
        if country:
            body["country"] = country
        return self.request(
            "POST", "/v2/tasks/cloud-agent", body=body,
        )

    def status(self, task_id: str) -> dict[str, Any]:
        return self.request("GET", f"/v2/tasks/{_segment(task_id)}/cloud-agent/status")

    def executions(self, task_id: str) -> Any:
        return self.request("GET", f"/v2/tasks/{_segment(task_id)}/cloud-agent/executions")

    def event_history(self, task_id: str, *, after: str | None = None) -> Any:
        params = {"limit": 2000}
        if after:
            params["after"] = after
        return self.request("GET", f"/v2/tasks/{_segment(task_id)}/cloud-agent/events/history",
                            params=params)

    def stream_events(self, task_id: str, last_event_id: str | None = None,
                      *, stop: Event | None = None) -> Iterator[dict]:
        """One connection. The progress reader owns reconnects and checkpoints."""
        url = BASE_URL + f"/v2/tasks/{_segment(task_id)}/cloud-agent/events"
        request = Request(url, headers={"Accept": "text/event-stream", "Accept-Language": self.locale})
        request.add_unredirected_header("x-api-key", self.api_key)
        if last_event_id:
            if not valid_id(last_event_id):
                raise ValueError("Invalid event cursor")
            request.add_unredirected_header("Last-Event-ID", last_event_id)
        try:
            # Heartbeats are expected every ten seconds.
            with urlopen(request, timeout=25) as response:
                mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
                if mime != "text/event-stream":
                    raise TransportError("Unexpected event stream response")
                yield from parse_events(response, stop)
        except HTTPError as exc:
            exc.close()
            raise ApiError(exc.code, "StreamUnavailable", "Event stream unavailable") from None
        except (OSError, HTTPException, ValueError):
            raise TransportError("Event stream interrupted") from None

    def reply(self, task_id: str, message: str, *, country: str | None = None) -> Any:
        body = {"prompt": message}
        if country:
            body["country"] = country
        return self.request(
            "POST", f"/v2/tasks/{_segment(task_id)}/cloud-agent/turns", body=body
        )

    def cancel(self, task_id: str) -> Any:
        return self.request("POST", f"/v2/tasks/{_segment(task_id)}/cloud-agent/cancel")

    def data(self, task_id: str, lot_no: str | None, offset: int, size: int = 500) -> dict[str, Any]:
        params = {"offset": offset, "size": size}
        if lot_no is not None:
            if not str(lot_no).strip():
                raise ValueError("invalid data lot")
            params["lotNo"] = lot_no
        return self.request(
            "GET", f"/v2/tasks/{_segment(task_id)}/data",
            params=params,
        )


def _segment(value: str) -> str:
    if not value or "/" in value:
        raise ValueError("invalid task identifier")
    return quote(value, safe="")
