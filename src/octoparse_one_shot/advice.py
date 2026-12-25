"""Local, advisory-only signals. No network requests or authority to change a proxy."""

from collections.abc import Callable
from pathlib import Path
import re

from .spec import CollectionSpec
from .state import read_state, state_lock, write_state


# Look for explicit restrictions. Generic access errors, tool output and row text
# are not evidence of a geographic restriction.
_BLOCK = re.compile(
    r"\b(?:geo|region|country|location)[ _-]?(?:block(?:ed|ing)?|restrict(?:ed|ion|ions)?|denied)\b|"
    r"\b(?:unavailable|not available|not accessible|blocked|restricted) (?:in|from) "
    r"(?:(?:your|this|the current) )?(?:country|region|location)\b|"
    r"\b(?:access|availability) (?:is )?restricted (?:by|based on) (?:ip )?(?:country|region|location)|"
    r"(?:当前|所在|该|此|您的|你的)?(?:国家|地区|区域|地理位置|地域)(?:或地区)?(?:暂时|暂|内)?"
    r"(?:不可用|无法访问|不支持访问|无法使用|访问受限|限制访问)|"
    r"(?:地理|地区|区域|地域|国家|地理位置)限制|"
    r"仅(?:限|允许).{1,14}(?:地区|国家|境内|IP)(?:的用户)?访问|"
    r"(?:お住まいの|この)(?:国|地域)では.{0,10}(?:利用でき|アクセスでき)|"
    r"(?:현재|해당|이) (?:국가|지역)에서는? .{0,12}(?:이용할 수 없|접근할 수 없)|"
    r"in (?:ihrem|diesem) land nicht verfügbar|"
    r"(?:indisponible|pas disponible) dans votre pays|"
    r"non disponibile (?:nel tuo|in questo) paese|no disponible en (?:tu|su|este) país",
    re.IGNORECASE,
)
_NEGATED = re.compile(
    r"\b(?:no|not|without|no longer|isn't|is not|no evidence of) (?:a |any )?"
    r"(?:geo|region|country|location)[ _-]?(?:block|restrict)|"
    r"\b(?:not|no longer) (?:blocked|restricted|unavailable) (?:in|from)|"
    r"\b(?:block|restriction)s? (?:have been |has been )?(?:lifted|removed)|"
    r"(?:没有|不存在|不受|未发现|无|已解除)(?:任何)?(?:地理|地区|区域|地域|国家|地理位置)限制|"
    r"限制(?:已|已经)?(?:解除|取消)",
    re.IGNORECASE,
)
_LOCAL = re.compile(
    r"(?:当地|本地|地区特定|区域特定)(?:的)?(?:价格|售价|库存|可用性|版本|内容)|"
    r"\b(?:local|region[- ]specific|country[- ]specific|localized) "
    r"(?:prices?|pricing|inventory|stock|availability|content|catalog)\b|"
    r"(?:現地|地域別)(?:の)?(?:価格|在庫)|(?:현지|지역별)\s*(?:가격|재고)|"
    r"lokale (?:preise|bestände)|prix locaux|prezzi locali|precios locales",
    re.IGNORECASE,
)
_FORBIDDEN = re.compile(
    r"^\s*403\s*$|(?<!\d)403\s*(?:forbidden|error|错误|禁止访问|拒绝访问)|"
    r"(?:http(?:/\d(?:\.\d)?)?|status(?: code)?|error|returned|received|got|"
    r"响应码|状态码|返回了?|遇到|报错|错误码?)\s*[:：=_-]?\s*403(?!\d)",
    re.IGNORECASE,
)
_CAPTCHA = re.compile(
    r"(?:re|h)?captcha|验证码|驗證碼|人机验证|人機驗證|滑块验证|"
    r"verify (?:that )?you(?: are|'re) (?:a )?human|human verification|"
    r"画像認証|ロボットではないこと|보안\s*문자|로봇이 아닙니다|"
    r"menschliche überprüfung|vérification humaine|verifica umana|verificación humana",
    re.IGNORECASE,
)
_IGNORE_CHALLENGE = re.compile(
    r"openapi\.octoparse\.com|octoparse\s*(?:api|接口)|invalidapikey|"
    r"(?:短信|邮件|邮箱|手机|登录|一次性)验证码|"
    r"(?:没有|未|无需|不需要|不再)(?:遇到|出现|触发|要求|返回|显示|检测到|收到)?\s*"
    r"(?:任何)?(?:http\s*)?(?:403|验证码|人机验证|captcha)|"
    r"(?:验证码|人机验证|403)(?:问题)?已(?:通过|解决|完成|消失)|"
    r"\b(?:no|without|no longer|did not encounter|not a)\s+(?:a |any |http )?(?:403|(?:re|h)?captcha)|"
    r"\b(?:403|captcha)(?: challenge| error)? (?:is |was |has been )?(?:resolved|solved|passed|not required)",
    re.IGNORECASE,
)


def restricted(text: object) -> bool:
    if not isinstance(text, str):
        return False
    for sentence in re.split(r"[.!?。！？\n]", text[:8192]):
        if _BLOCK.search(sentence) and not _NEGATED.search(sentence):
            return True
    return False


def access_reason(*signals: object) -> str | None:
    """Classify site notices only. Transport exceptions never enter this path."""
    for value in signals:
        if value == 403:
            return "http_403"
        if not isinstance(value, str):
            continue
        if restricted(value):
            return "regional_restriction"
        for line in re.split(r"[。！？\n]|(?<=[.!?])\s+", value[:8192]):
            if _IGNORE_CHALLENGE.search(line):
                continue
            if _CAPTCHA.search(line):
                return "captcha"
            if _FORBIDDEN.search(line):
                return "http_403"
    return None


def _notice(reason: str, market: str | None, current: str | None = None) -> dict:
    def code(value: object) -> str | None:
        return value.upper() if isinstance(value, str) and re.fullmatch("[A-Za-z]{2}", value) else None

    message = {
        "regional_restriction": "The site may limit access by region.",
        "localized_results": "Local results may vary with the visitor's IP location.",
        "http_403": "The site returned HTTP 403. Changing location may not resolve it.",
        "captcha": "The site requested a CAPTCHA. Changing location may not resolve it.",
    }[reason]
    return {
        "status": "proxy_advice", "reason": reason,
        "localViewCountry": code(market), "proxyCountry": code(current),
        "message": message + " A country proxy is optional and incurs extra traffic charges. "
                   "Keep the current network or explicitly approve a country. No change was made.",
    }


def planning_advice(spec: CollectionSpec) -> dict | None:
    if reason := access_reason(spec.scope, spec.subject):
        return _notice(reason, spec.local_view_country)
    if spec.local_view_country or any(_LOCAL.search(s) for s in (spec.scope, spec.subject, *spec.fields)):
        return _notice("localized_results", spec.local_view_country)
    return None


def report_restriction(path: Path, report: Callable[[dict], None], reason: str) -> None:
    """Deduplicate across stream reconnects, status checks and resumed commands."""
    with state_lock(path):
        state = read_state(path)
        if (state.get("proxyAdviceHandled") or state.get("pendingTurn")
                or state["status"] not in ("running", "waiting_for_user", "failed")):
            return
        notice = _notice(reason, state["spec"].get("localViewCountry"), state.get("proxyCountry"))
        state["proxyAdviceHandled"] = True
        write_state(path, state)
    report(notice)


def report_outcome(state: dict, path: Path, report: Callable[[dict], None]) -> None:
    if state["status"] == "waiting_for_user":
        reason = access_reason(state.get("agentMessage"))
    elif state["status"] == "failed":
        reason = access_reason(state.get("failureKind"))
        if not reason and state.get("siteAccessReason") in ("http_403", "captcha", "regional_restriction"):
            reason = state["siteAccessReason"]
    else:
        return
    if reason:
        report_restriction(path, report, reason)
