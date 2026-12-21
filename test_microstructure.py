"""5.7.9–13 research invariants. All frames and price paths are synthetic."""
from copy import deepcopy
import json
import unittest

if __package__:
    from . import microstructure as micro
    from .microbars import Bars
else:
    import microstructure as micro
    from microbars import Bars


START = 1797811200000
DAY = 86400000


def event(t, price=1000, size=30, *, cumulative=None, side=1):
    return dict(kind="tick", symbol="005930", ts=START+t, exchange_ts=START+t,
                price=price, volume=size, cumulative=size if cumulative is None else cumulative, side=side)


def quote(t, bid=1000, ask=1002, demand=30, supply=10):
    return dict(kind="book", symbol="005930", ts=START+t, exchange_ts=START+t,
                bids=[[bid,demand],[bid-1,10]], asks=[[ask,supply],[ask+1,20]])


def sample(days=1, seconds=120, *, segment=30):
    rows = []
    for day in range(days):
        for n in range(seconds):
            t = day*DAY + n*1000
            position = n%(2*segment)
            rise = position < segment
            price = 70000 + (position if rise else 2*segment-position)*100
            ask = price+100
            rows.extend([quote(t, price, ask, 100 if rise else 20, 10 if rise else 120),
                         event(t, price, 10, cumulative=(n+1)*10, side=1 if rise else -1)])
    return rows


FAST = dict(context_s=0,decision_s=1,window=2,bar="tick",size=1,latency_ms=0,
            capital=1000000,qty=5,cost_bps=0,min_hold_s=0,cooldown_s=0)


def compare(rows, config=None, action="BUY", delay=0):
    def signal(frame):
        return dict(action=action(frame) if callable(action) else action,latency_ms=delay)
    return micro.run(rows, config or FAST, predict=signal)["comparison"][-1]["train"]


class Inputs(unittest.TestCase):
    def test_defaults_validate_and_explicit_controls(self):
        cfg = micro.validate({})
        self.assertEqual(cfg, micro.DEFAULTS)
        cfg["size"] = 1
        self.assertEqual(micro.DEFAULTS["size"],5)
        for bad in (dict(bar="trade"), dict(size=True), dict(bar="minute",size=61),dict(cooldown_s=-1),
                    dict(qty=0), dict(day="any"), dict(window=1), dict(max_age_ms=0),
                    dict(horizon_s=False),dict(capital=999),dict(latency_ms="1"),dict(cost_bps=1.5)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                micro.validate(bad)

    def test_reject_crossed_inverted_and_empty_levels(self):
        for bad in (quote(0, ask=999),quote(0, demand=0),
                    dict(quote(0),asks=[]),dict(quote(0),bids=[[100,1],[100,2]]),
                    dict(quote(0),asks=[[2000,1],[1500,2]]),dict(quote(0),bids=[[100,True]]),
                    dict(quote(0),asks=[[2000+i,1] for i in range(11)])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                micro.run([bad],FAST)

    def test_reject_unknown_symbol_pricing_and_timing_inputs(self):
        for bad in ([],[quote(2),event(1)], [quote(0),dict(event(0),symbol="000660")],
                    [dict(quote(0),kind="order")],[dict(quote(0),exchange_ts=START+1000)],
                    [event(0,side=0)], [event(0,cumulative=1)], [event(0,price=-1)]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                micro.run(bad,FAST)

    def test_local_clock_forward_tolerance_does_not_reorder_input(self):
        feed = sample(seconds=5)
        out = micro.run([dict(x,exchange_ts=x["ts"]+999) for x in feed], FAST)
        self.assertEqual(out["bars"][-1]["end"],feed[-1]["ts"])
        self.assertEqual(out["summary"],micro.run(feed,FAST)["summary"])

    def test_inputs_are_not_modified_and_output_is_json_safe(self):
        rows = sample()
        clone = deepcopy(rows)
        out = micro.run(rows, FAST)
        self.assertFalse(out["order_enabled"])
        out["features"]["bids"][0][0] = 1
        self.assertEqual(rows,clone)
        self.assertEqual(out,json.loads(json.dumps(out,allow_nan=False)))


class FeatureTests(unittest.TestCase):
    def test_depth_vwap_quantity_changes_and_trade_strength(self):
        rows = [quote(0), event(0), quote(1,demand=40,supply=5),
                event(1,price=1004,size=10,cumulative=40,side=-1)]
        report = micro.run(rows,dict(FAST,qty=10))
        feat = report["features"]
        self.assertEqual((feat["bid_depth"],feat["ask_depth"]),(50,25))
        self.assertAlmostEqual(feat["obi"],1/3,6)
        self.assertEqual(feat["spread"],2)
        self.assertAlmostEqual(feat["spread_bps"],2/1001*10000,6)
        self.assertAlmostEqual(feat["microprice"],(1002*40+1000*5)/45,6)
        self.assertEqual(feat["ofi"],15)
        self.assertEqual(feat["bid_change_pct"],25)
        self.assertAlmostEqual(feat["ask_change_pct"],-100/6,6)
        self.assertEqual(feat["vwap"],1001)
        self.assertEqual(feat["strength"],300)
        self.assertAlmostEqual(feat["buy_impact_bps"],10000*.5/1002,6)
        self.assertEqual(feat["sell_impact_bps"],0)
        self.assertEqual(feat["volume_profile"],[dict(price=1000,volume=30),dict(price=1004,volume=10)])
        self.assertEqual(report["profile"]["turnover"],40040)

    def test_best_queue_price_movements_and_depth_exhaustion(self):
        feat = micro.run([quote(0), quote(1,bid=1001,ask=1004,demand=10,supply=20)],
                         dict(FAST,qty=100))["features"]
        self.assertEqual(feat["ofi"],20)
        self.assertIsNone(feat["buy_impact_bps"])
        self.assertIsNone(feat["sell_impact_bps"])
        self.assertIsNone(feat["strength"])
        self.assertIsNone(feat["vwap"])
        other = micro.run([quote(0), quote(1,bid=998,ask=1001,demand=10,supply=20)],FAST)
        self.assertEqual(other["features"]["ofi"],-50)

    def test_absence_of_two_sided_data_is_not_a_zero_return(self):
        for rows in ([event(0)], [quote(0)]):
            out = micro.run(rows,FAST)
            self.assertIsNone(out["summary"]["return_pct"])
            self.assertIsNone(out["best"])
            self.assertTrue(out["reason"])

    def test_no_phantom_volume_or_order_flow_across_gaps(self):
        rows = [quote(0), event(0),event(0),quote(10000),event(10000,cumulative=60)]
        out = micro.run(rows,FAST)
        self.assertEqual(out["profile"]["volume"],60)
        self.assertEqual(out["profile"]["duplicates"],1)
        self.assertEqual(out["profile"]["gaps"],1)
        self.assertIsNone(out["features"]["ofi"])
        self.assertEqual(out["summary"]["decisions"],0)

    def test_session_reset_and_unknown_strength(self):
        rows = [quote(0),event(0,side=-1),quote(DAY),event(DAY)]
        out = micro.run(rows,FAST)
        self.assertEqual(out["profile"]["days"],2)
        self.assertIsNone(out["features"]["strength"])
        self.assertEqual(out["features"]["volume_profile"][0]["volume"],30)
        self.assertEqual(out["summary"]["decisions"],0)

    def test_stale_data_and_missing_trades_reset_the_observation_window(self):
        rows = sample(seconds=3)
        rows += [dict(quote(4000),exchange_ts=START),event(4000,cumulative=500)]
        out = micro.run(rows,FAST)
        self.assertGreater(out["profile"]["gaps"],0)
        self.assertEqual(out["profile"]["stale"],1)
        self.assertIsNone(out["features"]["bid"])
        self.assertEqual(out["summary"]["fills"],1)
        self.assertIsNone(out["summary"]["profit"])


class BarTests(unittest.TestCase):
    def test_timed_bars_never_use_the_closing_boundary_or_partial_tail(self):
        out = micro.run(sample(seconds=11),dict(FAST,bar="second",size=5))
        self.assertEqual(len(out["bars"]),2)
        first,last = out["bars"]
        self.assertEqual((first["start"],first["end"]),(START,START+5000))
        self.assertEqual((first["high"],first["low"],first["close"],first["ticks"]),(70400,70000,70400,5))
        self.assertEqual((last["open"],last["close"],last["volume"]),(70500,70900,50))
        self.assertCountEqual([first["vwap"],last["vwap"]],[70200,70700])
        minute = micro.run(sample(seconds=121),dict(FAST,bar="minute",size=1))
        self.assertEqual([b["ticks"] for b in minute["bars"]],[60,60])

    def test_start_inside_time_bucket_drops_first_partial(self):
        rows = sample(seconds=16)[2:]
        bars = micro.run(rows,dict(FAST,bar="second",size=5))["bars"]
        self.assertEqual([b["start"] for b in bars],[START+5000,START+10000])

    def test_event_bars_conserve_volume_and_crossing_trade(self):
        for kind,size in (("tick",3),("volume",21),("value",1450000),("range",200)):
            bars = micro.run(sample(seconds=7),dict(FAST,bar=kind,size=size))["bars"]
            with self.subTest(kind=kind):
                self.assertEqual(len(bars),2)
                self.assertEqual(sum(b["ticks"] for b in bars),6)
                self.assertEqual(sum(b["volume"] for b in bars),60)
                self.assertEqual(sum(b["value"] for b in bars),sum(70000+i*100 for i in range(6))*10)
                self.assertEqual(bars[0]["end"],START+2000)
                self.assertEqual(bars[1]["start"],START+3000)

    def test_empty_bucket_does_not_carry_a_signal(self):
        bars = Bars("second",1,2)
        for t in range(4):
            bars.advance(START+1000*t)
            if t != 1:
                bars.tick(event(1000*t))
        self.assertEqual(bars.count,2)
        self.assertIsNone(bars.momentum())

    def test_decision_spacing_decoupled_from_bars_and_context(self):
        rows = sample(seconds=61)
        slow = micro.run(rows,dict(FAST,decision_s=5,context_s=20))
        fast = micro.run(rows,dict(FAST,decision_s=1))
        self.assertEqual(slow["summary"]["bars"],61)
        self.assertEqual(slow["summary"]["decisions"],5)
        self.assertEqual(fast["summary"]["decisions"],60)
        self.assertEqual(len(fast["bars"]),30)
