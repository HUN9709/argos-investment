"""Acceptance cases for the provider-independent selection contract."""
from datetime import datetime, timedelta
import json
import unittest

from selection import eligible, normalize, review


def instant(seconds=0):
    return (datetime.fromisoformat("2026-12-17T10:00:00+09:00") +
            timedelta(seconds=seconds)).isoformat()


EVENT = dict(event_id="sample-1", symbol="005930", source="fixture", kind="news",
             title="모의 사건", occurred=instant(-12), collected=instant(-10), available=instant(-1))
RECIPE = dict(provider="openai", model="gpt-demo", version=3, prompt_id="p1",
              calibration_id="cal-v1", horizon_seconds=300, ttl_seconds=300,
              candidate_ttl_seconds=600)
RAW = '{"eligible":true,"score":-0.8,"reason":"가상 사건"}'
TRADE = dict(symbol="005930", as_of=instant(), horizon_seconds=300, calibration_id="cal-v1",
             score=0.6, expires_at=instant(300), available_at=instant())
BUY = dict(intent="target", target_bps=1000, reason="기준선")


def result(raw=RAW, **kwargs):
    return normalize(EVENT, RECIPE, raw, instant(), **kwargs)


class Normalization(unittest.TestCase):
    def test_only_visible_from_actual_fractional_receipt_until_expiry(self):
        at = "2026-12-17T10:00:00.96+09:00"
        signal = result(available=at)
        self.assertEqual(signal["available_at"], at)
        self.assertFalse(eligible(signal, instant()))
        self.assertFalse(eligible(signal, instant(.959999)))
        self.assertTrue(eligible(signal, instant(.96)))
        self.assertTrue(eligible(signal, instant(599.999999)))
        self.assertFalse(eligible(signal, instant(600)))
        self.assertEqual(result(available=instant(299.999999))["status"], "ok")
        self.assertEqual(result(available=instant(300))["status"], "abstain")

    def test_fractional_timestamps_cannot_hide_future_evidence(self):
        for invalid in (instant(.000001), "2026-12-17T10:00:00.0000001+09:00",
                        "2026-12-17T10:00:00.+09:00", "2026-12-17T01:00:00.25Z"):
            with self.subTest(invalid=invalid):
                signal = normalize(dict(EVENT, available=invalid), RECIPE, RAW, instant())
                self.assertEqual(signal["status"], "abstain")

    def test_common_contract_for_both_providers(self):
        for provider, model in (("openai", "gpt-demo"), ("anthropic", "claude-demo")):
            recipe = dict(RECIPE, provider=provider, model=model, private="do-not-copy")
            signal = normalize(EVENT, recipe, RAW, instant(), available=instant(2))
            self.assertEqual(signal["status"], "ok")
            self.assertEqual((signal["contract"], signal["candidate_contract"]),
                             ("signal.v1", "candidates.v1"))
            self.assertEqual((signal["symbol"], signal["event_id"]), ("005930", "sample-1"))
            for key in ("provider", "model", "prompt_id", "calibration_id"):
                self.assertEqual(signal[key], recipe[key])
            self.assertEqual(signal["recipe_version"], 3)
            self.assertTrue(signal["eligible"])
            self.assertEqual(signal["score"], -0.8)
            self.assertEqual((signal["available_at"], signal["expires_at"],
                              signal["candidate_expires_at"]), (instant(2), instant(300), instant(600)))
            self.assertNotIn("do-not-copy", json.dumps(signal, allow_nan=False))

    def test_candidate_flag_independent_of_score_sign(self):
        excluded = result('{"eligible":false,"score":1,"reason":"제외"}')
        self.assertEqual(excluded["status"], "ok")
        self.assertFalse(eligible(excluded, instant()))
        self.assertTrue(eligible(result(), instant()))
        self.assertEqual(result(RAW.replace("-0.8", "0"))["score"], 0.0)

    def test_malformed_result_fails_closed(self):
        malformed = [None, {"eligible": True}, [], b"{}", "[]", "null", "x" * 4097,
                     RAW.replace("true", "1"), RAW.replace("가상 사건", "  "),
                     RAW.replace("가상 사건", "\\u0000"), RAW.replace("가상 사건", "\\ud800"),
                     RAW[:-1] + ',"symbol":"000660"}', RAW[:-1] + ',"eligible":false}',
                     RAW + RAW, "SECRET", "[" * 1500 + "]" * 1500]
        malformed.extend(RAW.replace("-0.8", token) for token in
                         ('"-0.8"', "null", "true", "false", "NaN", "Infinity", "1e100000",
                          "1e-200", "0.12345678901", "-1.00000000001", "2"))
        for raw in malformed:
            with self.subTest(raw=repr(raw)[:60]):
                signal = result(raw)
                self.assertEqual((signal["status"], signal["score"], signal["eligible"]),
                                 ("abstain", None, False))
                self.assertNotIn("SECRET", json.dumps(signal))
                self.assertFalse(review(signal, BUY, TRADE, instant())["passed"])

    def test_no_fallback_or_reflection_of_provider_errors(self):
        for error in ("timeout", "format", "SECRET"):
            signal = result(error=error)
            self.assertEqual(signal["provider"], "openai")
            self.assertEqual(signal["status"], "abstain")
            self.assertFalse(eligible(signal, instant()))
            self.assertNotIn("SECRET", signal["reason"])

    def test_event_chronology_and_expired_response(self):
        for change in (dict(symbol="123"), dict(event_id=""), dict(source=None),
                       dict(occurred=instant()), dict(available=instant(1)),
                       dict(collected=instant(-15)), dict(available=instant(-11)),
                       dict(collected="2026-12-17T01:00:00+00:00")):
            s = normalize(dict(EVENT, **change), RECIPE, RAW, instant())
            self.assertEqual(s["status"], "abstain")
        for t in (instant(-1), instant(300), instant(601), instant().replace("T", " ")):
            self.assertEqual(result(available=t)["status"], "abstain")
        self.assertEqual(result(available=instant(299))["status"], "ok")

    def test_recipe_fields_and_invalid_durations(self):
        for update in (dict(provider="other"), dict(model=""), dict(version=True),
                       dict(prompt_id=None), dict(calibration_id=" "), dict(ttl_seconds=0),
                       dict(horizon_seconds=False), dict(candidate_ttl_seconds=1.5),
                       dict(horizon_seconds=10**50)):
            self.assertEqual(normalize(EVENT, dict(RECIPE, **update), RAW, instant())["status"],
                             "abstain")

    def test_membership_rechecked_at_read_boundaries(self):
        s = result(available=instant(2))
        for t in (0, 1, 600, 601):
            self.assertFalse(eligible(s, instant(t)))
        for t in (2, 299, 300, 599):
            self.assertTrue(eligible(s, instant(t)))
        for change in (dict(available_at=None), dict(candidate_expires_at=instant(601)),
                       dict(candidate_contract="invalid"), dict(eligible=1), dict(status="abstain")):
            self.assertFalse(eligible(dict(s, **change), instant(5)))


class Review(unittest.TestCase):
    def weighted(self, weight, *, signal=None, proposal=BUY, trade=TRADE, now=instant(), **kwargs):
        return review(signal if signal is not None else result(), proposal, trade, now,
                      mode="weighted", weight=weight, **kwargs)

    def test_weighted_compares_actual_instants_to_the_microsecond(self):
        at = "2026-12-17T10:00:00.96+09:00"
        signal = normalize(EVENT, RECIPE, RAW, at)
        trade = dict(TRADE, as_of=instant(.96), available_at=instant(1))
        self.assertTrue(self.weighted(20, signal=signal, trade=trade, now=instant(1))["passed"])
        shifted = dict(trade, as_of=instant(.960001))
        self.assertFalse(self.weighted(20, signal=signal, trade=shifted, now=instant(1))["passed"])
        self.assertTrue(review(signal, BUY, shifted, instant(1))["passed"])

    def test_fixed_comparison_and_no_target_change(self):
        proposal = dict(BUY)
        self.assertTrue(review(result(), proposal, TRADE, instant())["passed"])
        for weight, expected_score, expected_pass in ((30, 0.18, False), (20, 0.32, True)):
            outcome = self.weighted(weight, proposal=proposal)
            self.assertEqual(outcome["score"], expected_score)
            self.assertEqual(outcome["passed"], expected_pass)
            self.assertEqual(set(outcome), {"passed", "reason", "score"})
        self.assertEqual(proposal, BUY)

    def test_exact_threshold_without_preliminary_rounding(self):
        for score, accepted in ((0.1999999999, False), (0.2, True), (0.2000000001, True)):
            value = self.weighted(100, signal=dict(result(), score=score))
            self.assertEqual(value["passed"], accepted)
            self.assertEqual(value["score"], score)
        under = self.weighted(1, signal=dict(result(), score=0.1999999999),
                              trade=dict(TRADE, score=0.2))
        self.assertFalse(under["passed"])
        self.assertEqual(under["score"], 0.199999999999)

    def test_no_weight_converts_hold_missing_or_invalid_to_buy(self):
        positive = dict(result(), score=1)
        for weight in (0, 20, 100):
            for proposal in (None, {}, dict(intent="keep", target_bps=1000),
                             dict(intent="missing"), dict(BUY, target_bps=True),
                             dict(BUY, target_bps=10001), dict(BUY, target_bps=-1)):
                self.assertFalse(self.weighted(weight, proposal=proposal, signal=positive)["passed"])
            for score in (0, -0.3, None, True, float("inf"), float("nan"), 0.12345678901):
                self.assertFalse(self.weighted(weight, trade=dict(TRADE, score=score),
                                               signal=positive)["passed"])

    def test_reduction_is_separate_but_not_exempt_from_risk(self):
        reduce = dict(BUY, target_bps=0)
        for proposal in (BUY, reduce):
            for invalid in (False, 1, None):
                self.assertFalse(self.weighted(0, proposal=proposal, within_limits=invalid)["passed"])
        self.assertTrue(review(None, reduce, TRADE, instant(), mode="weighted")["passed"])
        self.assertFalse(self.weighted(100, proposal=reduce, now=instant(300))["passed"])

    def test_zero_weight_omits_direction_but_still_needs_membership(self):
        s = result()
        del s["score"]
        self.assertTrue(self.weighted(0, signal=s)["passed"])
        self.assertFalse(self.weighted(1, signal=s)["passed"])
        self.assertFalse(self.weighted(0, signal=dict(s, eligible=False))["passed"])
        self.assertFalse(self.weighted(0, signal=result(error="timeout"))["passed"])

    def test_trading_proposal_and_direction_alignment(self):
        for changes in (dict(as_of=instant(-1)), dict(symbol="000660"),
                        dict(horizon_seconds=600), dict(calibration_id="different"),
                        dict(available_at=instant(1)), dict(expires_at=instant())):
            self.assertFalse(self.weighted(20, trade=dict(TRADE, **changes))["passed"])
        self.assertFalse(self.weighted(20, proposal=dict(BUY, symbol="000660"))["passed"])
        for changes in (dict(expires_at=instant(999)), dict(forecast_end=instant(600)),
                        dict(forecast_start=instant(-1)), dict(status="abstain"),
                        dict(score=True), dict(score=0.00000000001)):
            self.assertFalse(self.weighted(20, signal=dict(result(), **changes))["passed"])

    def test_signal_and_candidate_have_separate_deadlines(self):
        s = normalize(EVENT, dict(RECIPE, ttl_seconds=60), RAW, instant())
        self.assertTrue(self.weighted(20, signal=s, now=instant(59))["passed"])
        self.assertFalse(self.weighted(20, signal=s, now=instant(60))["passed"])
        self.assertTrue(review(s, BUY, TRADE, instant(60))["passed"])
        self.assertTrue(self.weighted(0, signal=s, now=instant(60))["passed"])
        short = normalize(EVENT, dict(RECIPE, candidate_ttl_seconds=30), RAW, instant())
        self.assertFalse(review(short, BUY, TRADE, instant(30))["passed"])
        self.assertFalse(self.weighted(20, signal=short, now=instant(30))["passed"])

    def test_invalid_policy_never_defaults_to_sequential(self):
        for weight in (-1, 101, 30.5, False, "20"):
            self.assertFalse(self.weighted(weight)["passed"])
        self.assertFalse(review(result(), BUY, TRADE, instant(), mode="auto")["passed"])
