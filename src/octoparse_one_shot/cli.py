"""Machine-readable CLI for local coding agents."""

import argparse
from getpass import getpass
import json
from pathlib import Path
import sys
import time
from typing import Any

from .client import ApiError, OctoparseClient, TransportError
from .credentials import CredentialError, credential_path, load_api_key, save_api_key
from .export import ExportError, export_cached
from .spec import SpecError, load_spec
from .state import StateError, read_state
from .workflow import WorkflowError, cancel, refresh, send_reply, start


API_KEYS_URL = "https://www.octoparse.com/console/account-center/api-keys"
PRICING_URL = "https://www.octoparse.com/pricing"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="octoparse-one-shot")
    commands = result.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="validate a collection specification")
    plan.add_argument("--spec", type=Path, required=True)
    commands.add_parser("doctor", help="verify an API key with a read-only request")
    commands.add_parser("auth-import", help="prompt for, verify, and store an API key locally")
    commands.add_parser("auth-clear", help="remove the locally stored API key")
    begin = commands.add_parser("start", help="create one Dataset task")
    begin.add_argument("--spec", type=Path, required=True)
    begin.add_argument("--state", type=Path, required=True)
    begin.add_argument("--output", type=Path, required=True)
    export = commands.add_parser(
        "export", help="write cached run data to a CSV, JSONL, or JSON file"
    )
    export.add_argument("--state", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--overwrite", action="store_true")
    for name in ("status", "resume", "reply", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("--state", type=Path, required=True)
        if name == "reply":
            command.add_argument("--message", required=True)
        if name == "resume":
            command.add_argument("--timeout", type=int, default=1800)
            command.add_argument("--interval", type=int, default=10)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "plan":
            spec = load_spec(args.spec)
            _print({
                "status": "ready", "source": spec.source, "subject": spec.subject,
                "targetCount": spec.target_count, "fields": spec.fields,
                "assumptions": spec.assumptions,
            })
            return 0
        if args.command == "auth-import":
            if not sys.stdin.isatty():
                raise CredentialError("auth-import requires an interactive terminal")
            key = getpass("Octoparse API key (input hidden): ").strip()
            if not key:
                raise CredentialError("API key is empty")
            OctoparseClient(key).check_auth()
            path = save_api_key(key)
            _print({"status": "ready", "message": "API key verified and stored locally", "path": str(path)})
            return 0
        if args.command == "auth-clear":
            credential_path().unlink(missing_ok=True)
            _print({"status": "cleared", "message": "Local credential file removed"})
            return 0
        if args.command == "export":
            _print(export_cached(args.state, args.output, overwrite=args.overwrite))
            return 0
        key = load_api_key()
        if not key.strip():
            _print({
                "status": "needs_auth", "message": "Set OCTOPARSE_API_KEY locally and retry.",
                "apiKeysUrl": API_KEYS_URL,
            })
            return 2
        locale = "zh-CN"
        if args.command == "start":
            locale = load_spec(args.spec).locale
        elif args.command != "doctor":
            locale = read_state(args.state)["spec"].get("locale", "zh-CN")
        client = OctoparseClient(key, locale=locale)
        if args.command == "doctor":
            client.check_auth()
            _print({"status": "ready", "message": "API key accepted"})
            return 0
        if args.command == "start":
            _print(_summary(start(client, args.spec, args.state, args.output)))
            return 0
        if args.command == "status":
            _print(_summary(refresh(client, args.state)))
            return 0
        if args.command == "reply":
            _print(_summary(send_reply(client, args.state, args.message)))
            return 0
        if args.command == "cancel":
            _print(_summary(cancel(client, args.state)))
            return 0
        if args.timeout < 0 or args.interval < 1:
            raise ValueError("timeout must be >= 0 and interval must be >= 1")
        deadline = time.monotonic() + args.timeout
        while True:
            state = refresh(client, args.state)
            if state["status"] in (
                "complete", "partial", "empty", "failed", "cancelled", "waiting_for_user"
            ) or time.monotonic() >= deadline:
                _print(_summary(state))
                return 0
            time.sleep(min(args.interval, max(0, deadline - time.monotonic())))
    except (ApiError, TransportError, CredentialError, SpecError, StateError, WorkflowError, ExportError, ValueError) as exc:
        result: dict[str, Any] = {"status": "error", "message": str(exc)}
        if isinstance(exc, ApiError):
            result.update(httpStatus=exc.status, errorCode=exc.code, requestId=exc.request_id)
            if exc.status in (400, 422):
                result["pricingUrl"] = PRICING_URL
        _print(result)
        return 1


def _summary(state: dict[str, Any]) -> dict[str, Any]:
    spec = state.get("spec", {})
    return {
        "status": state.get("status"),
        "agentStage": state.get("agentStage"),
        "taskId": state.get("taskId"),
        "turnId": state.get("turnId"),
        "lotNo": state.get("lotNo"),
        "targetCount": spec.get("targetCount"),
        "rawCount": state.get("rawCount"),
        "uniqueCount": state.get("uniqueCount"),
        "savedCount": state.get("savedCount"),
        "missingFields": state.get("missingFields"),
        "outputPath": state.get("outputPath") if state.get("status") in ("complete", "partial") else None,
        "jsonlPath": state.get("jsonlPath"),
        "agentMessage": state.get("agentMessage"),
        "failureKind": state.get("failureKind"),
    }


def _print(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False, default=list))


if __name__ == "__main__":
    sys.exit(main())
