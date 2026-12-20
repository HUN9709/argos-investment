"""Independent feed.v2 fixtures. No app, market connection or account access."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import unittest

if __package__:
    from .observation import assess, defer, evaluate
else:
    from observation import assess, defer, evaluate


A, B, C, D = "005930", "000660", "005380", "035420"
DAY = "2026-12-18"


def stamp(minutes, ms=0):
    return (datetime.fromisoformat(DAY + "T09:00:00+09:00")
            + timedelta(minutes=minutes, milliseconds=ms)).isoformat()


def account(**changes):
    return dict(dict(day=DAY, cash=10_000_000, reserved=0, available=10_000_000,
                     positions={}, sellable={}, open_orders=[], version=0), **changes)


def feed(*symbols):
    frames = []
    symbols = list(symbols or [A])
    for index, minute in enumerate((5, 10, 15)):
        for priority, symbol in enumerate(symbols):
            price = (90_300, 90_700, 91_000)[index] + 1000 * priority
            b = dict(symbol=symbol, occurred=stamp(minute), collected=stamp(minute, 50),
                     available=stamp(minute, 65), historical=False, eligible=True, version=1,
                     open=price, high=price, low=price, close=price, volume=(12, 16, 12)[index])
            frames.append(dict(symbol=symbol, day=DAY, start=stamp(minute - 5), occurred=stamp(minute),
                               deadline=stamp(minute, 2000), cutoff_seq=minute * len(symbols),
                               reason="eligible", eligible=True, bar=b))
    return dict(run_id="capture", source="normal", format="feed.v2", wait_ms=2000,
                plan=dict(active=symbols, waiting=[D], reasons={s: ["interest"] for s in symbols + [D]},
                          blocked=False, missing=[], capacity=len(symbols)),
                stats=dict(ticks=12 * len(symbols)), complete=True, verified=True,
                decisions=frames, quality={s: dict(received=dict(count=12), late=0,
                                                  confirmation=dict(count=3)) for s in symbols})


class ObservationTests(unittest.TestCase):
    def test_fixed_account_two_output_orders_and_two_keeps(self):
        report = feed(A, B)
        state = account(account_id="private", day="2026-12-17")
        original = deepcopy((report, state))
        result = evaluate(report, state)
        self.assertEqual((report, state), original)
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual((result["scheduled"], result["valid"], result["approved"]), (6, 4, 2))
        self.assertEqual(result["unobserved"], [D])
        self.assertEqual([r["action"] for r in result["rows"]], ["defer"] * 2 + ["buy"] * 2 + ["keep"] * 2)
        first, second = result["rows"][2:4]
        self.assertEqual((first["symbol"], first["fee"], first["approved"]), (B, 917, 10))
        self.assertEqual((second["requested"], second["approved"], second["fee"]), (11, 10, 907))
        self.assertIn("축소", second["reason"])
        self.assertEqual(second["cash_before"], 9_082_083)
        self.assertEqual(result["rows"][-1]["cash_before"], 10_000_000)
        self.assertIsNone(result["latency"]["p95_ms"])
        self.assertEqual(result["external_requests"], 0)
        self.assertNotIn("local_permit", result)

    def test_dropped_rank_is_a_valid_keep(self):
        result = evaluate(feed(A, B, C), account())
        one, two, dropped = result["rows"][3:6]
        self.assertEqual((one["symbol"], two["symbol"], dropped["symbol"]), (C, B, A))
        self.assertTrue(dropped["valid"])
        self.assertFalse(dropped["candidate"])
        self.assertEqual(dropped["action"], "keep")
        self.assertIn("순위 밖", dropped["reason"])

    def test_replay_and_suffix_independence(self):
        report = feed(A, B)
        before = evaluate(report, account())
        self.assertEqual(before, evaluate(json.loads(json.dumps(report, sort_keys=True)), account()))
        self.assertEqual(len({r["decision_id"] for r in before["rows"]}), 6)
        report.update(verified=False, quality={}, bars=[{"close": 9999999}], revisions=[{"volume": 1}])
        report["decisions"][-1]["bar"]["volume"] = 1000
        later = evaluate(report, account())
        self.assertEqual(before["rows"][:4], later["rows"][:4])
        self.assertNotEqual(before["rows"][4:], later["rows"][4:])
        report["decisions"][0]["cutoff_seq"] += 1
        with self.assertRaises(ValueError):
            evaluate(report, account())

    def test_historical_late_or_gap_cannot_recover_a_pair(self):
        for defect in ("gap", "historical", "late", "partial", "no_ticks", "correction_mismatch"):
            with self.subTest(defect=defect):
                report = feed()
                decision = report["decisions"][1]
                if defect == "late":
                    decision["bar"]["available"] = stamp(10, 2001)
                elif defect == "historical":
                    decision["bar"]["historical"] = True
                else:
                    decision.update(eligible=False, reason=defect)
                report.update(source="stream", bars=[decision["bar"]])
                self.assertEqual(evaluate(report, account())["valid"], 0)
                self.assertFalse(assess(report)["ready"])

    def test_skipped_window_does_not_bridge_an_old_bar(self):
        report = feed()
        del report["decisions"][1]
        self.assertEqual(evaluate(report, account())["valid"], 0)
        self.assertEqual(assess(report)["pairs"], 0)

    def test_paper_account_locked_unknown_open_or_missing_holding(self):
        for state in [account(locked=True),
                      account(open_orders=[dict(symbol=A, status="UNKNOWN", action="buy", remaining=1)]),
                      account(open_orders=[dict(symbol=A, status="OPEN", action="buy", remaining=2)]),
                      account(positions={C: 1}, sellable={C: 1})]:
            row = evaluate(feed(), state)["rows"][1]
            self.assertEqual((row["action"], row["approved"]), ("defer", 0))

    def test_unavailable_or_malformed_cost_and_balance_data_fail_closed(self):
        for state in (account(available=10_000_001), account(fee_bps=None), account(tax_bps=True),
                      account(fee_bps=9999, tax_bps=2), account(sellable={A: 1}), account(cap=11)):
            with self.assertRaises(ValueError):
                evaluate(feed(), state)

    def test_shares_capped_before_cash_and_sell_cannot_fund_buys(self):
        state = account(available=91_791, reserved=9_908_209, positions={A: 4}, sellable={A: 2})
        report = feed(A, B)
        report["decisions"][2]["bar"].update(low=88_000, close=88_000)
        result = evaluate(report, state)
        buy, sell = result["rows"][2:4]
        self.assertEqual((buy["approved"], buy["fee"]), (1, 91))
        self.assertEqual((sell["action"], sell["requested"], sell["approved"]), ("sell", 4, 2))
        self.assertEqual((sell["fee"], sell["tax"]), (176, 352))
        state.update(available=91_790, reserved=9_908_210)
        self.assertEqual(evaluate(report, state)["rows"][2]["approved"], 0)

    def test_receive_to_finish_latency_and_cutoff_backpressure(self):
        report = feed()
        report["completed_at"] = {stamp(5): stamp(5, 2050), stamp(10): stamp(10, 7000),
                                  stamp(15): stamp(15, 7001)}
        result = evaluate(report, account())
        self.assertEqual(result["rows"][1]["latency_ms"], 6950)
        self.assertEqual(result["approved"], 1)
        self.assertIn("판단 기한 초과", result["reasons"])
        self.assertEqual(result["latency"]["p95_ms"], 6951)
        for invalid in (None, stamp(10, 1999), stamp(10, 7001)):
            report["completed_at"][stamp(10)] = invalid
            self.assertEqual(evaluate(report, account())["approved"], 0)

    def test_defer_preserves_diagnostics_and_drops_local_permit(self):
        evaluation = evaluate(dict(feed(), rehearsal=True), account())
        delayed = defer(evaluation, "기한 초과")
        self.assertEqual(evaluation["approved"], 1)
        self.assertIn("local_permit", evaluation)
        self.assertNotIn("local_permit", delayed)
        self.assertEqual((delayed["valid"], delayed["approved"], delayed["deferred"]), (0, 0, 3))
        self.assertEqual(delayed["rows"][0], evaluation["rows"][0])
        self.assertEqual(delayed["reasons"]["기한 초과"], 2)
        self.assertFalse(any(r["fee"] or r["approved"] for r in delayed["rows"]))

    def test_assessment_requires_stream_evidence_completion_and_verify(self):
        report = feed(A, B)
        self.assertEqual(assess(report)["pairs"], 4)
        self.assertFalse(assess(report)["passed"])
        report["source"] = "stream"
        self.assertTrue(assess(report)["passed"])
        for change in (dict(stats=dict(ticks=0)), dict(complete=False), dict(verified=False),
                       dict(quality={}), dict(source="history"), dict(format="feed.v1")):
            self.assertFalse(assess(dict(report, **change))["passed"])
        report["quality"][A]["late"] = 2
        self.assertEqual(assess(report)["symbols"], [B])

    def test_history_and_legacy_never_generate_a_decision(self):
        for change in (dict(source="history"), dict(format="feed.v1")):
            empty = evaluate(dict(feed(), **change), account())
            self.assertEqual(empty["rows"], [])
            self.assertIsNone(empty["valid_rate"])
