"""Machine-readable CLI for local coding agents."""

import argparse
from datetime import datetime, timedelta
from getpass import GetPassWarning, getpass
import json
from pathlib import Path
import sys
import warnings
from typing import Any

from .advice import planning_advice, report_outcome
from .client import ApiError, OctoparseClient, TransportError
from .credentials import (
    API_KEYS_URL, CredentialError, clear_api_key, environment_key, load_api_key,
    normalize_key, save_api_key,
)
from .export import ExportError, export_cached, export_task
from .preview import view_data
from .progress import resume
from .spec import SpecError, load_spec
from .state import StateError, read_state
from .turns import ProxyConfirmation, delivery_log, locations
from .workflow import WorkflowError, cancel, refresh, send_reply, start


PRICING_URL = "https://www.octoparse.com/pricing"


def _proxy_options(command: argparse.ArgumentParser, *, turn: bool = False) -> None:
    group = command.add_mutually_exclusive_group()
    group.add_argument("--country", metavar="CODE",
                       help="paid proxy location from locations; additional traffic charges apply")
    if turn:
        group.add_argument("--no-proxy", action="store_true",
                           help="stop using the paid proxy for subsequent requests")
    command.add_argument("--confirm-proxy-fees", metavar="CODE",
                         help="explicitly accept additional traffic charges for this task and country")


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
    places = commands.add_parser("locations", help="list available paid proxy locations")
    places.add_argument("--language", default="en")
    view = commands.add_parser("view", help="read existing task data without changing the task or monitor")
    origin = view.add_mutually_exclusive_group(required=True)
    origin.add_argument("--task-id", help="read across the task's data lots")
    origin.add_argument("--state", type=Path, help="read the current run's lot")
    view.add_argument("--lot-no", help="read only this specific data lot")
    view.add_argument("--limit", type=int, default=5, help="sample size from 1 to 10")
    view.add_argument("--offset", type=int, default=0, help="nextOffset returned by an earlier view")
    begin = commands.add_parser("start", help="create one Dataset task")
    begin.add_argument("--spec", type=Path, required=True)
    begin.add_argument("--state", type=Path, required=True)
    begin.add_argument("--output", type=Path, required=True)
    for command in (plan, begin):
        command.add_argument("--no-proxy-advice", action="store_true",
                             help="skip optional regional proxy suggestions, keeping fee checks")
    _proxy_options(begin)
    export = commands.add_parser(
        "export", help="save cached rows or a task's available data to CSV, JSONL or JSON"
    )
    source = export.add_mutually_exclusive_group(required=True)
    source.add_argument("--state", type=Path, help="export the local cache offline")
    source.add_argument("--task-id", help="read available raw rows across all lots, even after failure")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--overwrite", action="store_true")
    for name in ("status", "resume", "reply", "steer", "turns", "cancel"):
        command = commands.add_parser(name)
        command.add_argument("--state", type=Path, required=True)
        if name in ("reply", "steer"):
            command.add_argument("--message", required=name == "reply", default="")
            command.add_argument("--add-field", action="append", default=[], help="add a field to export")
            command.add_argument("--target-count", type=int, help="explicitly revise the distinct row target")
            _proxy_options(command, turn=True)
        if name == "resume":
            command.add_argument("--timeout", type=int, default=1800)
            command.add_argument("--interval", type=int, default=10)
            command.add_argument("--stream", action=argparse.BooleanOptionalAction, default=True,
                                 help="emit progress on stderr while polling status (default on)")
            command.add_argument("--preview", action="store_true",
                                 help="show the first 10 distinct rows, then only counts on stderr")
    return result


def _progress(event: dict) -> None:
    print(json.dumps(event), file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "plan":
            spec = load_spec(args.spec)
            if not args.no_proxy_advice and (notice := planning_advice(spec)):
                _progress(notice)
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
        if args.command == "export" and args.state:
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
            spec = load_spec(args.spec)
            locale = spec.locale
        elif args.command == "locations":
            locale = args.language
        elif args.command not in ("doctor", "view", "export"):
            locale = read_state(args.state)["spec"].get("locale", "zh-CN")
        client = OctoparseClient(key, locale=locale)
        if args.command == "export":
            _print(export_task(client, args.task_id, args.output, overwrite=args.overwrite))
            return 0
        if args.command == "view":
            state = read_state(args.state) if args.state else None
            _print(view_data(client, task_id=args.task_id, state=state, lot_no=args.lot_no,
                             offset=args.offset, limit=args.limit))
            return 0
        if args.command == "doctor":
            client.check_auth()
            _print({"status": "ready", "message": "API key accepted"})
            return 0
        if args.command == "start":
            notice = None if args.country or args.no_proxy_advice else planning_advice(spec)
            if notice and not args.state.exists():
                _progress(notice)
            _print(_summary(start(client, args.spec, args.state, args.output, country=args.country,
                                  confirm_proxy_fees=args.confirm_proxy_fees,
                                  skip_advice=args.no_proxy_advice or bool(notice))))
            return 0
        if args.command == "locations":
            _print({"status": "ready", "locations": locations(client),
                    "message": "Selecting a proxy country incurs additional traffic charges."})
            return 0
        if args.command == "turns":
            task = read_state(args.state).get("taskId")
            if not task:
                raise ValueError("no confirmed task ID")
            _print({"status": "ready", "taskId": task, "turns": delivery_log(client, task)})
            return 0
        if args.command == "status":
            state = refresh(client, args.state)
            report_outcome(state, args.state, _progress)
            _print(_summary(state))
            return 0
        if args.command in ("reply", "steer"):
            _print(_summary(send_reply(client, args.state, args.message, country=args.country,
                                       no_proxy=args.no_proxy, confirm_proxy_fees=args.confirm_proxy_fees,
                                       add_fields=tuple(args.add_field), target_count=args.target_count,
                                       steer=args.command == "steer")))
            return 0
        if args.command == "cancel":
            _print(_summary(cancel(client, args.state)))
            return 0
        if args.timeout < 0 or args.interval < 1:
            raise ValueError("timeout must be >= 0 and interval must be >= 1")
        state = resume(client, args.state, args.timeout, args.interval, _progress if args.stream else None,
                       preview=_progress if args.preview else None)
        _print(_summary(state))
        return 0
    except ProxyConfirmation as exc:
        _print({"status": "needs_proxy_confirmation", "country": exc.country, "message": str(exc)})
        return 2
    except (ApiError, TransportError, CredentialError, SpecError, StateError, WorkflowError, ExportError,
            ValueError, OSError) as exc:
        result: dict[str, Any] = {"status": "error", "message": str(exc)}
        if args.command in ("resume", "status", "cancel") and args.state.is_file():
            try:
                saved = read_state(args.state)
                if saved.get("exportStatus") == "interrupted":
                    result = {**_summary(saved), **result}
            except StateError:
                pass
        if args.command in ("reply", "steer") and args.state.is_file():
            try:
                if read_state(args.state)["status"] == "reply_unknown":
                    result.update(status="reply_unknown", message="Check status and turns before retrying.")
            except (StateError, KeyError):
                pass
        if isinstance(exc, ApiError):
            result.update(httpStatus=exc.status, errorCode=exc.code, requestId=exc.request_id)
            if args.command != "view" and exc.status in (400, 422):
                result["pricingUrl"] = PRICING_URL
        _print(result)
        return 1


def _summary(state: dict[str, Any]) -> dict[str, Any]:
    spec = state.get("spec", {})
    written = state.get("jsonlPath") or state.get("status") in ("complete", "partial")
    summary = {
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
        "outputPath": state.get("outputPath") if written else None,
        "jsonlPath": state.get("jsonlPath"),
        "agentMessage": state.get("agentMessage"),
        "failureKind": state.get("failureKind"),
    }
    for key in ("proxyCountry", "lastTurnId", "turnStage", "originalTargetCount",
                "exportScope", "exportStatus", "exportError"):
        if key in state:
            summary[key] = state[key]
    if "pendingTurn" in state:
        summary["requestedCountry"] = state["pendingTurn"]["country"]
    return summary


def _print(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False, default=list))


if __name__ == "__main__":
    sys.exit(main())
