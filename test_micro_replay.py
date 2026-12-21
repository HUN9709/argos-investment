"""Stage 5.7.11–13. Synthetic, no network, no market hours required."""
import json
import unittest

if __package__:
    from .test_microstructure import FAST, START, DAY, compare, micro, sample
else:
    from test_microstructure import FAST, START, DAY, compare, micro, sample


class ReplayTests(unittest.TestCase):
    def test_executable_quote_strictly_after_decision_and_exit_cost(self):
        out = compare(sample(seconds=2))
        self.assertEqual((out["buys"],out["unfilled"]),(0,1))
        out = compare(sample(seconds=3))
        self.assertEqual((out["buys"],out["turnover"],out["profit"]),(1,351500,-500))
        self.assertAlmostEqual(out["mdd_pct"],-.05)
        taxed = compare(sample(seconds=3),dict(FAST,cost_bps=20))
        self.assertEqual((taxed["fees"], taxed["profit"]),(352,-1203))
        self.assertEqual(taxed["turnover_pct"],35.15)

    def test_liquidity_and_daily_cash_limit(self):
        for cfg in (dict(FAST,qty=31,capital=10000000),dict(FAST,capital=351499)):
            out = compare(sample(seconds=4),cfg)
            self.assertEqual(out["buys"],0)
            self.assertGreater(out["unfilled"],0)
            self.assertTrue(out["reason"])
        rows = sample(seconds=3)
        rows[4]["asks"][0][1] = 2
        out = compare(rows)
        self.assertEqual(out["profit"],-503)
        rows[4]["bids"] = [[70200,1]]
        self.assertIsNone(compare(rows)["return_pct"])

    def test_minimum_hold_then_cooldown_start_at_fill(self):
        result = compare(sample(seconds=10),dict(FAST,min_hold_s=3,cooldown_s=2),
                         action=lambda frame:"SELL" if frame["held"] else "BUY")
        self.assertEqual((result["buys"],result["sells"],result["suppressed"]),(2,1,6))
        self.assertEqual([x["held"] for x in result["history"]],[0,5,5,5,5,0,0,0,5])
        self.assertEqual(result["profit"],1000)

    def test_latency_and_forecast_horizon(self):
        out = compare(sample(seconds=4),dict(FAST,latency_ms=500),delay=1000)
        self.assertEqual(out["turnover"],352000)
        self.assertEqual(out["history"][0]["latency_ms"],1500)
        late = compare(sample(seconds=5),dict(FAST,max_age_ms=1800),delay=1200)
        self.assertEqual(late["fills"],0)
        self.assertGreater(late["latency_expired"],0)
        expired = compare(sample(seconds=4),dict(FAST,horizon_s=1),delay=1000)
        self.assertEqual((expired["fills"],expired["latency_expired"]),(0,3))
        scored = compare(sample(seconds=8),dict(FAST,horizon_s=3))
        self.assertEqual((scored["hits"],scored["scored"],scored["accuracy_pct"]),(4,4,100))
        self.assertIsNone(compare(sample(seconds=8))["accuracy_pct"])

    def test_gap_invalidates_order_and_accuracy(self):
        rows = sample(seconds=3)
        rows[-1]["cumulative"] += 20
        out = compare(rows,dict(FAST,horizon_s=1))
        self.assertEqual((out["buys"],out["latency_expired"],out["scored"]),(0,1,0))

    def test_rewound_or_conflicting_tick_is_never_counted_twice(self):
        for key in ("price","cumulative"):
            rows = sample(seconds=3)
            corrupt = dict(rows[-1], **{key:rows[-1][key]-1})
            out = micro.run(rows+[corrupt],FAST)
            self.assertGreater(out["profile"]["gaps"],0)
            self.assertEqual(out["profile"]["volume"],30)
            self.assertIsNone(out["features"]["bid"])

    def test_no_fill_across_daily_reset(self):
        out = compare(sample(days=2,seconds=2))
        self.assertEqual((out["unfilled"],out["buys"]),(2,0))
        out = compare(sample(days=2,seconds=3))
        self.assertEqual((out["buys"],out["profit"],out["return_pct"]),(2,-1000,-.05))

    def test_no_advice_or_unrecognized_response(self):
        abstain = micro.run(sample(seconds=5),FAST,predict=lambda _:None)["comparison"][-1]["train"]
        self.assertIsNone(abstain["return_pct"])
        for response in (True, "BUY", {"action":"GO","latency_ms":0},
                         {"action":"BUY","latency_ms":False}, {"action":"BUY","latency_ms":60001},
                         {"action":"BUY","latency_ms":0,"qty":1}):
            with self.subTest(response=response), self.assertRaises(ValueError):
                micro.run(sample(seconds=4), FAST, predict=lambda _:response)

    def test_future_rows_cannot_affect_predictor_inputs_or_rule(self):
        rows = sample()
        prefix, full = [], []
        def collect(ticket):
            def probe(frame):
                ticket.append(dict(frame))
                frame.clear()
                return dict(action="HOLD",latency_ms=0)
            return probe
        micro.run(rows[:100], FAST, predict=collect(prefix))
        report = micro.run(rows, FAST, predict=collect(full))
        self.assertEqual(prefix,full[:len(prefix)])
        self.assertEqual(set(prefix[0]),set(
            "symbol ts price bid ask spread_bps obi ofi microprice momentum_bps context_bps vwap strength held".split()))
        self.assertEqual(report["summary"],micro.run(rows,FAST)["summary"])


class EvaluationTests(unittest.TestCase):
    def test_partial_model_results_are_descriptive_only(self):
        def limited(frame):
            if frame["ts"] < START+3*DAY and (frame["ts"]-START)%DAY == 2000:
                return None
            return dict(action="BUY",latency_ms=0)
        result = micro.run(sample(days=5), FAST, predict=limited)
        model = result["comparison"][-1]
        self.assertTrue(model["train"]["partial"])
        self.assertFalse(model["test"]["partial"])
        self.assertIn("선정 제외",model["train"]["reason"])
        model["train"].update(positive_days=3,return_pct=99)
        model["test"].update(return_pct=99)
        self.assertNotEqual(micro._rank(result["comparison"])[0],"model")

    def test_holdout_never_changes_selection_metrics(self):
        original = sample(days=5)
        changed = [r for r in original if r["ts"] < START+3*DAY or (r["ts"]-START)%DAY == 0]
        positive = micro.run(original,FAST)
        rejected = micro.run(changed,FAST)
        self.assertEqual(positive["split"],dict(train_days=3,test_days=2,test_start=START+3*DAY))
        self.assertIsNotNone(positive["best"])
        self.assertIsNone(rejected["best"])
        self.assertEqual([c["train"] for c in positive["comparison"]],[c["train"] for c in rejected["comparison"]])

    def test_holdout_cannot_promote_runner_up(self):
        common = dict(buys=3, days=2, active_days=2, positive_days=2, decisions=25,
                      mdd_pct=-1, turnover_pct=5)
        a = dict(id="one",label="A",train=dict(common,return_pct=.9),test=dict(common,return_pct=-.1))
        b = dict(id="two",label="B",train=dict(common,return_pct=.8),test=dict(common,return_pct=1))
        self.assertIsNone(micro._rank([a,b])[0])
        a["test"]["return_pct"] = .1
        self.assertEqual(micro._rank([a,b])[0],"one")
        a["test"]["active_days"] = 1
        self.assertIsNone(micro._rank([a,b])[0])

    def test_short_sample_or_nonpositive_candidate(self):
        for days in (1,2):
            report = micro.run(sample(days),FAST)
            self.assertIsNone(report["best"])
            self.assertIsNone(report["comparison"][0]["test"])
        report = micro.run(sample(3),dict(FAST,cost_bps=1000))
        self.assertIsNone(report["best"])
        self.assertEqual(report["split"]["test_days"],1)

    def test_standalone_demo_default_costs_and_candidate_coverage(self):
        feed = micro.demo()
        self.assertEqual(len(feed),5400)
        self.assertEqual(len(feed[0]["bids"]),10)
        self.assertEqual(micro.demo("000660")[-1]["symbol"],"000660")
        report = micro.run(feed,{})
        self.assertEqual(report["profile"]["ticks"],2700)
        self.assertEqual(report["profile"]["books"],2700)
        self.assertEqual(report["summary"]["buys"],15)
        self.assertEqual(report["summary"]["sells"],15)
        self.assertEqual(report["summary"]["fees"],21520)
        self.assertEqual(report["summary"]["profit"],-19520)
        self.assertEqual({x["bar"] for x in report["comparison"]},
                         {"second","minute","tick","volume","value","range"})
        self.assertEqual(report,json.loads(json.dumps(report,allow_nan=False)))
