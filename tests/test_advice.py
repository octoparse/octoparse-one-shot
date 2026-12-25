from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from octoparse_one_shot.advice import access_reason, planning_advice, restricted
from octoparse_one_shot.cli import main
from octoparse_one_shot.client import ApiError, OctoparseClient
from octoparse_one_shot.progress import resume
from octoparse_one_shot.spec import CollectionSpec, SpecError
from octoparse_one_shot.state import read_state


class AdviceTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.spec = folder / "spec.json"
        self.payload = dict(schemaVersion=1, source="example.jp", subject="Japan",
                            scope="public listings", sort="latest", targetCount=30,
                            fields=["price", "stock"], recordType="products", locale="ja")
        self.state = folder / "run.state.json"
        self.start = ["start", "--spec", str(self.spec), "--state", str(self.state),
                      "--output", str(folder / "output.jsonl")]
        self.client = Mock(spec=OctoparseClient)
        self.client.create_dataset.return_value = {"taskId": "example", "turnId": "one"}
        self.client.status.return_value = {"stage": "Executing"}
        self.client.event_history.return_value = []
        self.client.api_key = "never-show-this"

    def cli(self, *args, code=0):
        self.spec.write_text(json.dumps(self.payload), encoding="utf-8")
        with patch("octoparse_one_shot.cli.load_api_key", return_value="fake"), \
                patch("octoparse_one_shot.cli.OctoparseClient", return_value=self.client), \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main(list(args)), code, out.getvalue())
        return json.loads(out.getvalue()), [json.loads(line) for line in err.getvalue().splitlines()]

    def test_market_name_language_domain_and_price_alone_stay_quiet(self):
        result, hints = self.cli("plan", "--spec", str(self.spec))
        self.assertEqual(result["status"], "ready")
        self.assertFalse(hints)
        self.assertFalse(self.client.mock_calls)

    def test_local_view_is_only_a_hint_and_never_selects_a_paid_country(self):
        self.payload["localViewCountry"] = "jp"
        result, hints = self.cli("plan", "--spec", str(self.spec))
        self.assertEqual(result["status"], "ready")
        self.assertNotIn("proxyCountry", result)
        self.assertEqual(len(hints), 1)
        self.assertEqual(hints[0]["localViewCountry"], "JP")
        self.assertIn("extra traffic charges", hints[0]["message"])
        self.assertFalse(self.client.mock_calls)
        _, notices = self.cli(*self.start)
        self.assertEqual(notices[0]["reason"], "localized_results")
        self.assertNotIn("country", self.client.create_dataset.call_args.kwargs)
        self.client.locations.assert_not_called()

    def test_invalid_market_cannot_supply_command_flags(self):
        with self.assertRaises(SpecError):
            CollectionSpec.from_dict(dict(self.payload, localViewCountry="JP --confirm-proxy-fees JP"))

    def test_explicit_local_prices_and_restrictions_detected(self):
        for text in ("美国当地价格", "local inventory", "regional list of country-specific prices",
                     "現地の価格", "현지 가격", "precios locales", "prix locaux", "prezzi locali",
                     "lokale Preise"):
            spec = CollectionSpec.from_dict(dict(self.payload, scope=text))
            self.assertEqual(planning_advice(spec)["reason"], "localized_results", text)
        for text in ("网站有地区限制", "Unavailable in your country", "GeoRestricted",
                     "この地域では利用できません", "해당 지역에서는 이용할 수 없습니다",
                     "In Ihrem Land nicht verfügbar", "Indisponible dans votre pays",
                     "Non disponibile nel tuo paese", "No disponible en tu país"):
            self.assertTrue(restricted(text), text)

    def test_ambiguous_and_negative_signals_stay_quiet(self):
        for text in ("timeout", "DataNotFound", "AccessDenied",
                     "No regional prices", "no geo-blocking", "not blocked in your country",
                     "没有地区限制", "地区限制已解除", "unavailable", None,
                     "The page has 403 products", "4030 rows", "没有遇到验证码", "验证码已通过",
                     "请输入短信验证码", "No CAPTCHA required", "CAPTCHA has been solved",
                     "Octoparse API returned HTTP 403", "openapi.octoparse.com: 403 Forbidden"):
            self.assertIsNone(access_reason(text), text)

    def test_site_challenges_trigger_distinct_advice_without_assuming_geoblocking(self):
        for reason, signals in (
            ("http_403", ["403", "HTTP 403", "403 Forbidden", "目标网站返回了403", "Http403"]),
            ("captcha", ["CAPTCHA", "hCaptcha", "reCAPTCHA", "遇到验证码", "需要人机验证",
                         "Verify you are human", "画像認証", "보안 문자"]),
        ):
            for text in signals:
                with self.subTest(text=text):
                    hint = planning_advice(CollectionSpec.from_dict(dict(self.payload, scope=text)))
                    self.assertEqual(hint["reason"], reason)
                    self.assertIn("may not resolve", hint["message"])
                    self.assertIn("extra traffic charges", hint["message"])
                    self.assertFalse(restricted(text))

    def test_live_403_then_captcha_deduplicates_without_changing_proxy(self):
        self.cli(*self.start)
        self.client.status.side_effect = [{"stage": "Executing"}, {"stage": "Failed", "failureKind": "Captcha"}]
        self.client.stream_events.return_value = iter([
            {"eventId": "1", "type": "MessageCompleted", "data": {"text": "网站返回 403，private"}},
            {"eventId": "2", "type": "TurnFailed", "data": {"failureMessage": "CAPTCHA required"}},
        ])
        result, events = self.cli("resume", "--state", str(self.state))
        self.assertEqual(result["status"], "failed")
        self.assertEqual([a["reason"] for a in events if a["status"] == "proxy_advice"], ["http_403"])
        self.assertNotIn("private", str(events))
        self.assertNotIn("proxyCountry", read_state(self.state))
        self.client.reply.assert_not_called()

    def test_failed_task_with_captcha_detail_preserves_failure_without_raw_detail(self):
        self.cli(*self.start)
        self.client.status.return_value = {"stage": "Failed", "failureKind": "AccessDenied",
                                           "failureMessage": "private 人机验证"}
        result, notices = self.cli("status", "--state", str(self.state))
        self.assertEqual(result["failureKind"], "AccessDenied")
        self.assertEqual(notices[0]["reason"], "captcha")
        self.assertNotIn("private", self.state.read_text(encoding="utf-8"))
        self.assertFalse(self.cli("status", "--state", str(self.state))[1])

    def test_cloud_agent_question_about_captcha_preserves_waiting_status(self):
        self.cli(*self.start)
        self.client.status.return_value = {"stage": "Answered"}
        self.client.event_history.return_value = [{"type": "MessageCompleted",
                                                    "data": {"text": "网站要求验证码，怎么办？"}}]
        result, notices = self.cli("status", "--state", str(self.state))
        self.assertEqual(result["status"], "waiting_for_user")
        self.assertEqual(notices[0]["reason"], "captcha")
        self.client.reply.assert_not_called()

    def test_service_403_is_not_a_target_challenge(self):
        self.cli(*self.start)
        self.client.status.side_effect = ApiError(403, "Unauthorized", "403 Forbidden")
        result, notices = self.cli("status", "--state", str(self.state), code=1)
        self.assertEqual(result["httpStatus"], 403)
        self.assertFalse(notices)
        self.client.status.side_effect = [{"stage": "Executing"}, {"stage": "Cancelled"}]
        self.client.stream_events.side_effect = ApiError(403, "StreamUnavailable", "Forbidden")
        _, events = self.cli("resume", "--state", str(self.state))
        self.assertEqual(events, [{"status": "polling", "reason": "stream_unavailable"}])

    def test_opt_out_persists_and_cannot_skip_billing_confirmation(self):
        self.payload["scope"] = "美国当地库存"
        self.assertFalse(self.cli("plan", "--spec", str(self.spec), "--no-proxy-advice")[1])
        result, _ = self.cli(*self.start, "--country", "US", "--no-proxy-advice", code=2)
        self.assertEqual(result["status"], "needs_proxy_confirmation")
        self.client.create_dataset.assert_not_called()
        self.assertFalse(self.cli(*self.start, "--no-proxy-advice")[1])
        self.client.status.return_value = {"stage": "Failed", "failureKind": "GeoBlocked"}
        self.assertFalse(self.cli("status", "--state", str(self.state))[1])

    def test_live_notice_once_across_status_and_resume_without_raw_text(self):
        self.cli(*self.start)
        self.client.status.side_effect = [{"stage": "Executing"},
                                          {"stage": "Failed", "failureKind": "GeoBlocked"}]
        self.client.stream_events.return_value = iter([
            {"eventId": str(n), "turnId": "one", "type": "MessageCompleted",
             "data": {"content": [{"type": "text", "text": "Geo-blocked. private text"}]}}
            for n in (1, 2)
        ] + [{"eventId": "3", "type": "TurnFailed", "turnId": "one"}])
        updates = []
        result = resume(self.client, self.state, 2, 5, updates.append)
        self.assertEqual(result["status"], "failed")
        self.assertEqual([u["status"] for u in updates].count("proxy_advice"), 1)
        self.assertNotIn("private text", str(updates))
        self.assertNotIn("private text", self.state.read_text(encoding="utf-8"))
        self.client.status.side_effect = None
        self.client.status.return_value = {"stage": "Failed", "failureKind": "GeoBlocked"}
        self.assertFalse(self.cli("status", "--state", str(self.state))[1])
        self.client.reply.assert_not_called()
        self.assertEqual(read_state(self.state)["lastEventId"], "3")

    def test_answered_without_stream_and_existing_proxy(self):
        self.client.locations.return_value = [{"code": "JP", "name": "Japan"}]
        self.cli(*self.start, "--country", "JP", "--confirm-proxy-fees", "JP")
        self.client.status.return_value = {"stage": "Answered"}
        self.client.event_history.return_value = [{"type": "MessageCompleted",
                                                    "data": {"text": "当前地区无法访问，请问怎么办？"}}]
        result, notices = self.cli("status", "--state", str(self.state))
        self.assertEqual(result["status"], "waiting_for_user")
        self.assertEqual(notices[0]["proxyCountry"], "JP")
        self.assertEqual(notices[0]["reason"], "regional_restriction")
        self.assertFalse(self.cli("resume", "--state", str(self.state))[1])
        self.client.reply.assert_not_called()

    def test_ignore_other_turns_and_tool_output(self):
        self.cli(*self.start)
        self.client.status.side_effect = [{"stage": "Executing"}, {"stage": "Cancelled"}]
        self.client.stream_events.return_value = iter([
            {"eventId": "1", "turnId": "old", "type": "MessageCompleted", "data": {"text": "GeoBlocked"}},
            {"eventId": "2", "type": "ToolCompleted", "data": {"text": "GeoBlocked"}},
            {"eventId": "3", "type": "TurnCancelled"}])
        result, notices = self.cli("resume", "--state", str(self.state))
        self.assertEqual(result["status"], "cancelled")
        self.assertNotIn("proxy_advice", str(notices))
