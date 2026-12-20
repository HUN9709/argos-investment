"""Standalone screening of rolling five-minute windows."""
import unittest

if __package__:
    from .baseline import propose, rank
else:
    from baseline import propose, rank


SYMBOL = "980001"


def rolling():
    def bar(minute, price, volume):
        stamp = f"2022-01-03T09:{minute}:00+09:00"
        return dict(kind="bar", market="KRX", day=stamp[:10], symbol=SYMBOL, confirmed=True,
                    occurred=stamp, collected=stamp, available=stamp, close=price, volume=volume)
    at = "2022-01-03T09:16:00+09:00"
    return dict(symbol=SYMBOL, data_version="argos.regular_tape.v1", interval_minutes=1,
                at=at, input_cutoff=at, ready=True, bars=[bar(11,100,50), bar(16,120,200)])


class RegularBaseline(unittest.TestCase):
    def test_rolling_window_changes_alignment_only(self):
        view = rolling()
        self.assertEqual(rank({SYMBOL:view}), [SYMBOL])
        self.assertEqual(propose(view, True, 0)["target_bps"], 1000)
        view["bars"][-1]["volume"] = 50
        self.assertEqual(rank({SYMBOL:view}), [])
        self.assertEqual(propose(view, True, 0)["intent"], "keep")
        view["bars"][-1]["close"] = 98
        self.assertEqual(propose(view, False, 1)["target_bps"], 0)

    def test_opt_in_requires_specific_version_and_integer_one(self):
        view = rolling()
        for other in (dict(view, data_version="older"), dict(view, interval_minutes=True),
                      dict(view, interval_minutes="1"), dict(view, interval_minutes=5)):
            self.assertEqual(rank({SYMBOL:other}), [])
            self.assertEqual(propose(other, True, 0)["intent"], "missing")

    def test_reject_future_receipt_wrong_spacing_and_late_cutoff(self):
        for defect in ("future", "spacing", "late"):
            view = rolling()
            if defect == "future":
                view["bars"][-1]["available"] = "2022-01-03T09:16:00.000001+09:00"
            elif defect == "spacing":
                view["bars"][0]["occurred"] = "2022-01-03T09:10:00+09:00"
            else:
                view["input_cutoff"] = "2022-01-03T09:17:00+09:00"
            with self.subTest(defect=defect):
                self.assertEqual(rank({SYMBOL:view}), [])
                self.assertEqual(propose(view, True, 1)["intent"], "missing")
