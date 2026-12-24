"""Machine-readable CLI for local coding agents."""

import argparse
from datetime import datetime, timedelta
from getpass import GetPassWarning, getpass
import json
from pathlib import Path
import sys
import warnings
from typing import Any

from .client import ApiError, OctoparseClient, TransportError
from .credentials import (
    API_KEYS_URL, CredentialError, clear_api_key, environment_key, load_api_key,
    normalize_key, save_api_key,
)
from .export import ExportError, export_cached
from .progress import resume
from .spec import SpecError, load_spec
from .state import StateError, read_state
from .workflow import WorkflowError, cancel, refresh, send_reply, start


PRICING_URL = "https://www.octoparse.com/pricing"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="octoparse-one-shot")
    commands = result.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="validate a collection specification")
    plan.add_argument("--spec", type=Path, required=True)
    commands.add_parser("doctor", help="verify an API key with a read-only request")
    setup = commands.add_parser("auth-setup", help="check once and offer offline setup if needed")
    setup.add_argument("--language", default="en")
    prepare = commands.add_parser("auth-prepare", help="create a private offline setup page")
    prepare.add_argument("--language", default="en")
    prepare.add_argument("--replace", action="store_true", help="allow replacing an existing key")
    # Accept older agent invocations without reintroducing a network prerequisite.
    prepare.add_argument("--check-network", action="store_true", help=argparse.SUPPRESS)
    finish = commands.add_parser("auth-finish", help="verify a local encrypted receipt")
    finish.add_argument("--session", required=True)
    finish.add_argument("--receipt", type=Path, help="absolute path if saved outside Downloads")
    commands.add_parser("auth-cancel", help="discard a pending setup").add_argument("--session", required=True)
    web = commands.add_parser("auth-web", help="open the local API key manager in a browser")
    web.add_argument("--language", default="en", help="request language code, defaults to English")
    web.add_argument("--timeout", type=int, default=300, help="link lifetime in seconds (30 to 900)")
    web.add_argument("--background", action="store_true", help="return the checked link immediately")
    web.add_argument("--watch", action="store_true", help="stay attached and report browser progress on stderr")
    web.add_argument("--require-browser", action="store_true",
                     help="publish the link only after the launched browser initializes")
    links = web.add_mutually_exclusive_group()
    links.add_argument("--chat-link", action="store_true", help="also emit a temporary setup link on stderr")
    links.add_argument("--link-only", action="store_true", help="emit the link without launching a browser")
    links.add_argument("--chrome", action="store_true", help="open in Google Chrome and emit the same chat link")
    auth = commands.add_parser("auth-import", help="verify and store an API key locally")
    auth.add_argument("--language", default="en")
    auth.add_argument("--stdin", action="store_true", help="read one key from a private input pipe")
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
            command.add_argument("--stream", action=argparse.BooleanOptionalAction, default=True,
                                 help="emit progress on stderr while polling status (default on)")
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
        if args.command in {"auth-setup", "auth-prepare", "auth-finish", "auth-cancel"}:
            from .auth_offline import run

            result = run(args)
            _print(result)
            success = {"auth-setup": ("ready", "waiting_for_receipt"), "auth-prepare": ("waiting_for_receipt",),
                       "auth-finish": ("ready",), "auth-cancel": ("cancelled",)}
            return 0 if result["status"] in success[args.command] else 2
        if args.command == "auth-web":
            from .auth_web import run_web, start_background

            if not 30 <= args.timeout <= 900:
                raise ValueError("auth-web timeout must be between 30 and 900 seconds")
            if args.watch and (args.background or not (args.link_only or args.chrome or args.chat_link)):
                raise ValueError("--watch requires foreground mode and a link option")
            if args.require_browser and not (args.watch and (args.chrome or args.chat_link)):
                raise ValueError("--require-browser requires --watch and --chrome or --chat-link")
            if args.background:
                if not (args.link_only or args.chrome):
                    raise ValueError("--background requires --link-only or --chrome")
                result = start_background(args.language, args.timeout, args.chrome)
                _print(result)
                return 0 if result["status"] == "waiting_for_auth" else 2
            expires_at = datetime.now().astimezone() + timedelta(seconds=args.timeout)

            def publish_link(url: str) -> None:
                event = {"status": "waiting_for_auth", "authUrl": url, "expiresIn": args.timeout,
                         "expiresAt": expires_at.isoformat(timespec="seconds")}
                print(json.dumps(event), file=sys.stderr, flush=True)

            def progress(status: str) -> None:
                print(json.dumps({"status": status}), file=sys.stderr, flush=True)

            result = run_web(
                args.language, lifetime=args.timeout,
                on_link=publish_link if args.chat_link or args.link_only or args.chrome else None,
                browser="chrome" if args.chrome else "none" if args.link_only else "default",
                on_progress=progress if args.watch else None,
                require_browser=args.require_browser,
            )
            _print(result)
            return 0 if result["status"] in ("ready", "cleared") else 2
        if args.command == "auth-import":
            if environment_key():
                raise CredentialError("Update OCTOPARSE_API_KEY in your environment instead")
            if sys.stdin.isatty():
                messages = json.loads(Path(__file__).with_name("auth_locales.json").read_text(encoding="utf-8"))
                code = args.language.strip().lower().replace("_", "-").split("-", 1)[0]
                prompt = messages.get(code, messages["en"])["terminal"]
                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("error", GetPassWarning)
                        key = getpass(prompt + " ").strip()
                except (GetPassWarning, OSError, EOFError, KeyboardInterrupt):
                    raise CredentialError("Hidden input unavailable or cancelled") from None
            elif args.stdin:
                key = sys.stdin.readline(4100)
                if len(key) >= 4100:
                    raise CredentialError("Invalid API key format")
            else:
                raise CredentialError("auth-import requires an interactive terminal")
            if not key:
                raise CredentialError("API key is empty")
            key = normalize_key(key)
            try:
                OctoparseClient(key).check_auth()
            except ApiError as exc:
                raise ApiError(exc.status, exc.code, "API key verification failed", exc.request_id) from None
            except TransportError:
                raise CredentialError("Could not connect to Octoparse") from None
            try:
                path = save_api_key(key)
            except OSError:
                raise CredentialError("Cannot save the API key locally") from None
            _print({"status": "ready", "message": "API key verified and stored locally", "path": str(path)})
            return 0
        if args.command == "auth-clear":
            if environment_key():
                raise CredentialError("Update OCTOPARSE_API_KEY in your environment instead")
            clear_api_key()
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
        def report(event: dict) -> None:
            print(json.dumps(event), file=sys.stderr, flush=True)

        state = resume(client, args.state, args.timeout, args.interval, report if args.stream else None)
        _print(_summary(state))
        return 0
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
