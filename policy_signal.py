"""Build aligned observation windows from local exchange minute *end* times."""
from collections import deque
from datetime import datetime, timedelta
from decimal import Decimal
from typing import NamedTuple

if __package__:
    from .baseline import EXIT_BPS, TARGET_BPS
else:
    from baseline import EXIT_BPS, TARGET_BPS


MINUTE = timedelta(minutes=1)
INTERVALS = (1, 5, 15)


class Step(NamedTuple):
    at: datetime
    close: int | Decimal
    volume: int
    continuous: bool
    bars: tuple
    minutes: tuple


def windows(rows, interval):
    """Expose only past observations. Never span a missing minute or a session change."""
    if type(interval) is not int or interval not in INTERVALS:
        raise ValueError("판단 주기는 1분, 5분, 15분 중에서 선택하세요.")
    previous = None
    minutes, bars = deque(maxlen=max(interval, 3)), deque(maxlen=3)
    for at, close, volume in rows:
        if (at.tzinfo is None or at.second or at.microsecond or previous and at <= previous
                or close <= 0 or type(volume) is not int or volume < 0):
            raise ValueError("마감 1분봉 시각, 가격과 거래량을 확인하세요.")
        continuous = previous is not None and previous.date() == at.date() and at - previous == MINUTE
        if not continuous:
            minutes.clear()
            bars.clear()
        previous = at
        minutes.append((at, close, volume))
        due = at.minute % interval == 0 and len(minutes) >= interval
        if due:
            bars.append((at, close, volume if interval == 1 else sum(row[2] for row in minutes)))
        yield Step(at, close, volume, continuous, tuple(bars) if due else (), tuple(minutes)[-3:] if due else ())


def rule(step, held):
    """Price-volume baseline for both markets, with explicit long-only exit semantics."""
    if len(step.bars) < 2 or type(held) is not int or held < 0:
        raise ValueError("완성된 연속 봉과 현재 보유 수량이 필요합니다.")
    (_, old, v0), (_, current, v1) = step.bars[-2:]
    if held and current * 10000 <= old * (10000 - EXIT_BPS):
        return dict(intent="target", target_bps=0, reason="직전 봉 대비 2% 이상 하락 · 보유분 청산")
    if current > old and v1 > v0:
        return dict(intent="target", target_bps=TARGET_BPS, reason="종가·거래량 동반 상승 · 목표 비중 10%")
    return dict(intent="keep", target_bps=None, reason="종가·거래량 동반 상승 조건 미충족")


def q_view(step, code):
    """Use the three closed 5m and three 1m inputs required by the KRX Studio model."""
    def bar(row):
        stamp, close, volume = row
        end = stamp.isoformat()
        return dict(kind="bar", market="KRX", symbol=code, day=end[:10], occurred=end,
                    collected=end, available=end, confirmed=True, close=close, volume=volume)
    return dict(symbol=code, at=step.at.isoformat(), ready=True, input_cutoff=step.at.isoformat(),
                bars=[bar(row) for row in step.bars], minutes=[bar(row) for row in step.minutes])
