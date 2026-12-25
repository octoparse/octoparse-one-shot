"""Task-scoped paid proxy selection and Cloud Agent message delivery."""

from hashlib import sha256
from pathlib import Path
import re
from typing import Any

from .client import ApiError
from .spec import CollectionSpec
from .state import read_state, state_lock, write_state


class ProxyConfirmation(ValueError):
    def __init__(self, country: str):
        self.country = country
        super().__init__(
            f"Using the {country} proxy incurs additional traffic charges until switched or "
            f"disabled for this task. Obtain explicit approval before using "
            f"--country {country} --confirm-proxy-fees {country}."
        )


def _code(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]{2}", value.strip()):
        raise ValueError("country must be a two-letter code from locations")
    return value.strip().upper()


def locations(client: Any) -> list[dict]:
    entries = client.locations()
    if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
        raise ValueError("invalid proxy locations response")
    return [{"code": _code(item.get("code")), "name": item.get("name")} for item in entries]


def choose_country(client: Any, country: str | None, confirmation: str | None,
                   current: str | None = None, disable: bool = False) -> str | None:
    if disable:
        if country is not None or confirmation is not None:
            raise ValueError("cannot combine --no-proxy with a country or fee confirmation")
        return None
    if country is None:
        if confirmation is not None:
            raise ValueError("--confirm-proxy-fees requires --country")
        return _code(current) if current is not None else None
    code = _code(country)
    if confirmation is not None and _code(confirmation) != code:
        raise ProxyConfirmation(code)
    if code != current:
        if confirmation is None:
            raise ProxyConfirmation(code)
        if code not in {item["code"] for item in locations(client)}:
            raise ValueError(f"proxy location {code} is unavailable; check locations")
    return code


def _turns(client: Any, task: str) -> list[dict]:
    entries = client.turns(task)
    if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
        raise ValueError("invalid turns response")
    return entries


def delivery_log(client: Any, task: str) -> list[dict]:
    # Never echo prompts in diagnostics.
    return [{key: item.get(key) for key in ("turnId", "stage", "createdAt", "country")}
            for item in _turns(client, task)]


def _fingerprint(prompt: str) -> str:
    return sha256(prompt.encode("utf-8")).hexdigest()


def _delivered(state: dict, turn: dict) -> None:
    change = state.pop("pendingTurn")
    # SSE uses the FIRST turn of an execution, even after an appended message.
    if not change["append"]:
        state["turnId"] = turn["turnId"]
    state["lastTurnId"] = turn["turnId"]
    state["turnStage"] = "Sent"
    state["proxyCountry"] = change["country"]
    if change.get("disableProxy"):
        state["proxyAdviceHandled"] = True
    if "spec" in change:
        state.setdefault("originalTargetCount", state["spec"]["targetCount"])
        state["spec"] = change["spec"]
    state["agentMessage"] = None
    state["status"] = "running"


def reconcile(client: Any, state: dict, remote: dict) -> bool:
    """Confirm an outstanding turn with GET only. Never replay a lost POST."""
    change = state.get("pendingTurn")
    if not change:
        return True
    turn = remote.get("latestTurn") or {}
    if not isinstance(turn, dict):
        raise ValueError("invalid latest turn response")
    expected = change.get("turnId")
    if not expected or turn.get("turnId") != expected:
        entries = _turns(client, state["taskId"])
        if expected:
            matches = [t for t in entries if t.get("turnId") == expected]
        else:
            before = change.get("before")
            positions = [i for i, t in enumerate(entries) if before and t.get("turnId") == before]
            newer = entries[positions[-1] + 1:] if positions else []
            matches = [t for t in newer if isinstance(t.get("prompt"), str)
                       and _fingerprint(t["prompt"]) == change["fingerprint"]
                       and t.get("country", change["country"]) == change["country"]]
        if not matches and expected and state.get("turnStage") in ("Pending", "Sending"):
            # A successful POST can become visible a little later in the read APIs.
            state["status"] = "running"
            return False
        if len(matches) != 1 or not matches[0].get("turnId"):
            state["status"] = "reply_unknown"
            return False
        turn = matches[0]
    change["turnId"] = turn["turnId"]
    state["lastTurnId"] = turn["turnId"]
    stage = state["turnStage"] = turn.get("stage")
    if stage == "Sent":
        _delivered(state, turn)
        return True
    if stage == "Cancelled":
        state.pop("pendingTurn")
        return True
    state["status"] = "running" if stage in ("Pending", "Sending") else "turn_blocked"
    return False


def send_reply(client: Any, state_path: Path, message: str, *,
               country: str | None = None, confirm_proxy_fees: str | None = None,
               no_proxy: bool = False, add_fields: tuple[str, ...] = (),
               target_count: int | None = None, steer: bool = False) -> dict:
    with state_lock(state_path):
        state = read_state(state_path)
        if state.get("pendingTurn") or state["status"] not in ("running", "waiting_for_user"):
            raise ValueError("cannot send a turn now; check status and turns first")
        append = state["status"] == "running"
        if steer and not append:
            raise ValueError("use reply to answer the agent's question")
        if not message.strip():
            if not steer or (country is None and not no_proxy):
                raise ValueError("a non-empty message is required")
            message = "Continue the same collection using the updated network setting."
        spec = state["spec"]
        prompt = message.strip()
        if add_fields or target_count is not None:
            spec = dict(spec)
            if add_fields:
                spec["fields"] = [*spec["fields"], *(name.strip() for name in add_fields)]
                prompt += "\nAlso collect these fields: " + ", ".join(add_fields)
            if target_count is not None:
                spec["targetCount"] = target_count
                prompt += f"\nUpdated target: {target_count} distinct valid records in total."
            CollectionSpec.from_dict(spec)
        if len(prompt) > 100_000:
            raise ValueError("message exceeds the Octoparse limit of 100000 characters")
        selected = choose_country(client, country, confirm_proxy_fees, state.get("proxyCountry"), no_proxy)
        task = state["taskId"]
        remote = client.status(task)
        allowed = ("Executing", "Pending") if append else ("Answered",)
        if not isinstance(remote, dict) or remote.get("stage") not in allowed:
            raise ValueError("task stage changed; refresh status before sending a message")
        if (selected and "country" in remote and remote["country"] != selected
                and confirm_proxy_fees is None):
            # Another client may have turned the proxy off. Never silently reactivate billing.
            raise ProxyConfirmation(selected)
        latest = remote.get("latestTurn") or {}
        if not isinstance(latest, dict):
            raise ValueError("invalid latest turn response")
        if latest.get("stage") == "SendFailed":
            raise ValueError("turn queue is blocked; inspect turns before sending another message")
        change = {"append": append, "country": selected, "disableProxy": no_proxy,
                  "fingerprint": _fingerprint(prompt),
                  "before": latest.get("turnId") or state.get("lastTurnId") or state.get("turnId")}
        if spec is not state["spec"]:
            change["spec"] = spec
        prior = state.copy()
        state.pop("turnStage", None)
        state.pop("lastTurnId", None)
        state.update(status="reply_unknown", pendingTurn=change)
        write_state(state_path, state)
        try:
            result = client.reply(task, prompt, **({"country": selected} if selected else {}))
        except ApiError as exc:
            if exc.status in (400, 401, 403, 404, 422):
                write_state(state_path, prior)
            raise
        if not isinstance(result, dict) or not result.get("turnId"):
            raise ValueError("turn outcome unknown; inspect turns before retrying")
        change["turnId"] = result["turnId"]
        state["agentStage"] = remote["stage"] if append else "Pending"
        state["agentMessage"] = None
        reconcile(client, state, {"latestTurn": {"stage": "Pending", **result}})
        write_state(state_path, state)
        return state
