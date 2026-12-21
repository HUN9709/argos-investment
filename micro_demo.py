"""Repeatable synthetic 5-day KRX sample, with six 90-second regimes per morning."""
from datetime import datetime, timezone


def rows(symbol="005930"):
    start = int(datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp()*1000)  # 09:00 KST
    result = []
    for day in range(5):
        cumulative = 0
        for second in range(90*6):
            ts = start + 86400000*day + 1000*second
            phase, offset = divmod(second, 90)
            rising = phase % 2 == 0
            step = offset if rising else 90 - offset
            bid = 70000 + (day + step//(3+day%3))*100
            ask = bid + 100
            size = 10 + (13*second + day*7)%41
            cumulative += size
            side = 1 if rising != (second%5 == 0) else -1
            demand, supply = (3, 2) if rising else (2, 3)
            depth = [45 + (second + 31*i + day)%80 for i in range(10)]
            result.append(dict(kind="book", symbol=symbol, ts=ts, exchange_ts=ts,
                               bids=[[bid-i*100, demand*n] for i,n in enumerate(depth)],
                               asks=[[ask+i*100, supply*n] for i,n in enumerate(depth)]))
            result.append(dict(kind="tick", symbol=symbol, ts=ts, exchange_ts=ts,
                               price=ask if side == 1 else bid, volume=size,
                               cumulative=cumulative, side=side))
    return result
