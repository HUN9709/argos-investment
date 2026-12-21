"""Use only completed, aligned windows for both the rule and Q adapters."""
from datetime import datetime, timedelta
from decimal import Decimal
import unittest

import policy_signal as signals


def rows(n):
    begin = datetime.fromisoformat("2026-12-18T09:00:00+09:00")
    return [(begin+timedelta(minutes=i), 90000+10*i, i) for i in range(1,n+1)]


class SignalTests(unittest.TestCase):
    def test_aligned_completed_tape_and_three_distinct_minutes(self):
        steps = list(signals.windows(rows(16),5))
        self.assertEqual([len(s.bars) for s in steps], [0]*4+[1]+[0]*4+[2]+[0]*4+[3,0])
        view = signals.q_view(steps[14],"005930")
        self.assertEqual([b["volume"] for b in view["bars"]],[15,40,65])
        self.assertEqual([b["close"] for b in view["minutes"]],[90130,90140,90150])
        self.assertEqual(view["bars"][-1]["occurred"],view["at"])
        self.assertEqual(signals.rule(steps[9],0)["target_bps"],1000)

    def test_partial_open_and_discontinuity_require_new_warmup(self):
        tape = rows(20)
        steps = list(signals.windows(tape[2:11]+tape[12:],5))
        self.assertEqual([s.at.minute for s in steps if s.bars], [10,20])
        self.assertEqual(len(steps[-1].bars),1)
        self.assertFalse(steps[9].continuous)

    def test_us_fractional_prices_preserve_exit_boundary(self):
        tape = [(at,Decimal(p),3) for (at,_,_),p in zip(rows(2),["2.50","2.45"])]
        last = list(signals.windows(tape,1))[-1]
        self.assertEqual(signals.rule(last,2)["target_bps"],0)
        self.assertEqual(signals.rule(last,0)["intent"],"keep")

    def test_reject_non_monotone_and_unsupported_interval(self):
        for tape,period in ((rows(2)*2,5), (rows(2),True), (rows(2),2)):
            with self.assertRaises(ValueError):
                list(signals.windows(tape,period))
