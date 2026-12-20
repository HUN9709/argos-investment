import unittest

if __package__:
    from .baseline import propose, rank
else:
    from baseline import propose, rank


A, B, C = "005930", "000660", "035420"


def view(symbol=A, close=101, volume=120):
    return dict(ready=True, bars=[
        dict(kind="bar", market="KRX", day="2026-12-17", symbol=symbol,
             confirmed=True, occurred=f"2026-12-17T{time}:00+09:00",
             close=price, volume=amount)
        for time, price, amount in [("09:55", 100, 100), ("10:00", close, volume)]
    ])


def timed_view():
    item = dict(view(), symbol=A, at="2026-12-17T10:00:00+09:00",
                input_cutoff="2026-12-17T10:00:01.500000+09:00")
    for bar in item["bars"]:
        bar.update(collected=bar["occurred"], available=bar["occurred"])
    item["bars"][-1].update(collected="2026-12-17T10:00:01+09:00",
                            available="2026-12-17T10:00:01.5+09:00")
    return item


class BaselineTests(unittest.TestCase):
    def test_wait_changes_admission_without_moving_the_close(self):
        item = timed_view()
        self.assertEqual(rank({A:item}), [A])
        self.assertEqual(propose(item, True, 0)["target_bps"], 1000)
        for cutoff in (item["at"], "2026-12-17T10:00:01.499999+09:00",
                       "2026-12-17T10:05:00+09:00", "2026-12-17T10:00:02.0000001+09:00"):
            with self.subTest(cutoff=cutoff):
                invalid = dict(item, input_cutoff=cutoff)
                self.assertEqual(rank({A:invalid}), [])
                self.assertEqual(propose(invalid, True, 1)["intent"], "missing")
        self.assertEqual(rank({A:dict(item, at=item["input_cutoff"])}), [])

    def test_tied_cutoff_requires_proven_sequence(self):
        item = dict(timed_view(), cutoff_seq=7)
        bar = item["bars"][-1]
        self.assertEqual(rank({A:item}), [])
        for seq in (6, 7, 8, True, -1, "7"):
            with self.subTest(seq=seq):
                bar["ingest_seq"] = seq
                accepted = type(seq) is int and 0 <= seq <= 7
                self.assertEqual(rank({A:item}), [A] if accepted else [])
                self.assertEqual(propose(item, True, 0)["target_bps"], 1000 if accepted else None)
        del bar["ingest_seq"]
        bar["available"] = "2026-12-17T10:00:01.499999+09:00"
        self.assertEqual(rank({A:item}), [A])
        for seq in (True, -1, "7"):
            self.assertEqual(rank({A:dict(item, cutoff_seq=seq)}), [])

    def test_explicit_clock_requires_receipt_evidence_for_both_bars(self):
        for position in (0, 1):
            for fields in (("collected",), ("available",), ("collected","available")):
                with self.subTest(position=position, fields=fields):
                    item = timed_view()
                    for field in fields:
                        del item["bars"][position][field]
                    self.assertEqual(rank({A:item}), [])
                    self.assertEqual(propose(item, True, 1)["intent"], "missing")
        self.assertEqual(rank({A:dict(view(), cutoff_seq=1)}), [])
        for seq in (True, None, -1, "7"):
            item = timed_view()
            item["bars"][0]["ingest_seq"] = seq
            self.assertEqual(rank({A:item}), [])

    def test_bar_close_uses_instant_comparison_without_truncation(self):
        item = timed_view()
        for fraction in (".000", ".000000", ".000001", ".0000001"):
            item["bars"][-1]["occurred"] = f"2026-12-17T10:00:00{fraction}+09:00"
            self.assertEqual(rank({A:item}), [A] if fraction in (".000", ".000000") else [])

    def test_value_then_relative_then_symbol_ignores_input_order(self):
        views = {A: view(A, 110, 120), B: view(B, 120, 110), C: view(C, 101, 140)}
        self.assertEqual(rank(views), [C, B])
        self.assertEqual(rank(dict(reversed(list(views.items())))), [C, B])
        views[A] = view(A, 120, 110)
        self.assertEqual(rank(views, 3), [C, B, A])
        self.assertEqual(rank(views, 0), [])
        with self.assertRaises(ValueError):
            rank(views, True)

    def test_entry_requires_candidate_and_rising_price_and_volume(self):
        self.assertEqual(propose(view(), True, 0)["target_bps"], 1000)
        self.assertEqual(propose(view(), False, 1)["intent"], "keep")
        for stale in (view(close=100), view(volume=100), view(volume=1), view(close=99)):
            self.assertEqual(rank({A: stale}), [])
            self.assertEqual(propose(stale, True, 1)["intent"], "keep")

    def test_exit_threshold_independent_of_candidate(self):
        self.assertEqual(propose(view(close=98), False, 2)["target_bps"], 0)
        self.assertEqual(propose(view(close=97), True, 2)["intent"], "target")
        self.assertEqual(propose(view(close=98), False, 0)["intent"], "keep")
        self.assertIsNone(propose(view(close=99), False, 2)["target_bps"])

    def test_unavailable_input_is_not_a_zero_target(self):
        stale = dict(view(close=80), ready=False, reason="보충 대기")
        self.assertEqual(propose(stale, False, 1),
                         dict(intent="missing", target_bps=None, reason="보충 대기"))
        self.assertEqual(rank({A: stale}), [])
        self.assertEqual(propose(None, False, 1)["intent"], "missing")
        self.assertEqual(propose(dict(ready=True, bars=[]), False, 1)["intent"], "missing")

    def test_wrong_instrument_incomplete_or_discontinuous_pair_not_consumed(self):
        for field, raw in [("symbol", B), ("market", "NXT"), ("confirmed", False),
                           ("volume", True), ("close", 0), ("day", "2026-12-16"),
                           ("occurred", "2026-12-17T10:05:00+09:00")]:
            with self.subTest(field=field):
                broken = view()
                broken["bars"][-1][field] = raw
                self.assertEqual(rank({A: broken}), [])
                self.assertEqual(propose(broken, True, 1)["intent"], "missing")
        self.assertEqual(rank({B: view(A)}), [])

    def test_only_last_two_bars_affect_baseline(self):
        pair = view()
        pair["bars"].insert(0, dict(close=10000000))
        pair["news"] = [dict(headline="irrelevant", score=-1)]
        self.assertEqual(propose(pair, True, 3), propose(view(), True, 3))

    def test_stale_or_late_bar_cannot_affect_decision(self):
        stale = dict(view(), at="2026-12-17T10:05:00+09:00", symbol=A)
        self.assertEqual(propose(stale, True, 1)["intent"], "missing")
        late = dict(view(), at="2026-12-17T10:00:00+09:00", symbol=A)
        late["bars"][-1].update(collected=late["at"], available="2026-12-17T10:01:00+09:00")
        self.assertEqual(rank({A: late}), [])
        self.assertEqual(propose(late, True, 1)["intent"], "missing")
