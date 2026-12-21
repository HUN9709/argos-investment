"""Causal event bars and level-book features. Only normalized, local KRX observations."""
from collections import Counter, deque
from itertools import groupby
import math
import re


KINDS = {"second": 3600, "minute": 60, "tick": 100_000, "volume": 10**9,
         "value": 10**12, "range": 10**8}
DEFAULTS = dict(bar="second", size=5, window=3, decision_s=5, min_hold_s=10, cooldown_s=5,
                horizon_s=20, latency_ms=300, cost_bps=20, qty=10, capital=10_000_000,
                max_age_ms=3000, context_s=30)
_RANGES = dict(window=(2, 500), decision_s=(1, 3600), min_hold_s=(0, 86400),
               cooldown_s=(0, 86400), horizon_s=(1, 86400), latency_ms=(0, 60000),
               cost_bps=(0, 1000), qty=(1, 10000), capital=(1000, 10**12),
               max_age_ms=(100, 60000), context_s=(0, 3600))
_KST = 9 * 3600_000
_DAY = 24 * 3600_000


def _require(value):
    if not value:
        raise ValueError("호가와 체결의 종목·순서·가격·수량을 확인하세요.")


def integer(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def validate(config):
    """Canonical independent sampling, signal, fill and evaluation controls."""
    if type(config) is not dict or not config.keys() <= DEFAULTS.keys():
        raise ValueError("등록되지 않은 호가 연구 설정입니다.")
    cfg = {**DEFAULTS, **config}
    if (type(cfg["bar"]) is not str or cfg["bar"] not in KINDS
            or not integer(cfg["size"], 1, KINDS[cfg["bar"]])
            or any(not integer(cfg[k], lo, hi) for k, (lo, hi) in _RANGES.items())):
        raise ValueError("봉의 종류·크기와 연구 설정 범위를 확인하세요.")
    return cfg


def _levels(rows, sign):
    _require(type(rows) is list and 1 <= len(rows) <= 10)
    previous = None
    for level in rows:
        _require(type(level) in (list, tuple) and len(level) == 2)
        price, qty = level
        _require(integer(price, 1, 10**10) and integer(qty, 1, 10**12)
                 and (previous is None or (price - previous) * sign > 0))
        previous = price


def sessions(rows):
    """Return a single symbol's Korean trading days, ordered by the time data became usable."""
    _require(type(rows) in (list, tuple) and rows)
    symbol = previous = None
    for row in rows:
        _require(type(row) is dict and row.get("kind") in ("tick","book"))
        item, ts, exchange = row.get("symbol"), row.get("ts"), row.get("exchange_ts")
        _require(type(item) is str and re.fullmatch("[0-9]{6}", item)
                 and symbol in (None, item) and integer(ts, 0, 2**53-1)
                 and integer(exchange, 0, ts+999) and (previous is None or previous <= ts))
        symbol, previous = item, ts
        if row["kind"] == "book":
            _levels(row.get("bids"), -1)
            _levels(row.get("asks"), 1)
            _require(row["bids"][0][0] < row["asks"][0][0])
        else:
            _require(integer(row.get("price"), 1, 10**10)
                     and integer(row.get("volume"), 1, 10**12)
                     and integer(row.get("cumulative"), row["volume"], 2**53-1)
                     and type(row.get("side")) is int and row["side"] in (-1, 1))
    return [list(items) for _, items in groupby(rows, lambda row:(row["ts"]+_KST)//_DAY)]


def _pct(change, base, scale=100):
    return round(change*scale/base, 6) if base else None


def sweep(levels, qty):
    """Total notional to execute a whole quantity. No invented liquidity beyond the last level."""
    amount = 0
    for price, size in levels:
        filled = min(qty, size)
        amount += filled*price
        qty -= filled
        if not qty:
            return amount
    return None


def _impact(levels, qty, sign):
    first = levels[0][0]*qty
    amount = sweep(levels, qty)
    return _pct(sign*(amount-first), first, 10000) if amount is not None else None


def _queue_change(old, new, sign):
    """Increase in demand or supply at best price including a move of the queue."""
    price, qty = new[0]
    before, size = old[0]
    if price == before:
        return qty - size
    return qty if sign*(price-before) > 0 else -size


def book_features(current, previous, qty):
    bids, asks = current["bids"], current["asks"]
    bid, qb = bids[0]
    ask, qa = asks[0]
    demand, supply = sum(n for _,n in bids), sum(n for _,n in asks)
    ofi = bid_delta = ask_delta = None
    if previous:
        ofi = (_queue_change(previous["bids"], bids, 1)
               - _queue_change(previous["asks"], asks, -1))
        old_demand = sum(n for _, n in previous["bids"])
        old_supply = sum(n for _, n in previous["asks"])
        bid_delta = _pct(demand - old_demand, old_demand)
        ask_delta = _pct(supply - old_supply, old_supply)
    return dict(ts=current["ts"], bid=bid, ask=ask, spread=ask-bid,
                spread_bps=_pct(ask-bid, bid+ask, 20000), bid_depth=demand, ask_depth=supply,
                obi=_pct(demand-supply, demand+supply, 1), ofi=ofi,
                bid_change_pct=bid_delta, ask_change_pct=ask_delta,
                microprice=round((ask*qb+bid*qa)/(qb+qa), 6),
                buy_impact_bps=_impact(asks,qty,1), sell_impact_bps=_impact(bids,qty,-1))


class Bars:
    """Timed bars are [start,end). Event bars include the complete crossing tick exactly once."""
    def __init__(self, kind, size, window):
        self.kind, self.size = kind, size
        self.period = {"second":1000, "minute":60000}.get(kind, 0)*size
        self.window = deque(maxlen=window)
        self.recent = deque(maxlen=30)
        self.count = 0
        self.reset()

    def reset(self):
        self.window.clear()
        self.opened = self.bucket = self.since = None

    def _close(self, end):
        bar = self.opened
        bar.update(end=end, vwap=round(bar["value"]/bar["volume"],6))
        self.window.append(bar)
        self.recent.append(bar)
        self.count += 1
        self.opened = None

    def advance(self, ts):
        if self.since is None:
            self.since = ts
        if not self.period:
            return
        start = ts - (ts+_KST) % self.period
        if self.bucket != start:
            if self.opened and self.bucket >= self.since:
                self._close(self.bucket+self.period)
            if self.bucket is not None and start != self.bucket+self.period:
                self.window.clear()
            if not self.opened and self.window and self.window[-1]["end"] != start:
                self.window.clear()
            self.bucket, self.opened = start, None

    def tick(self, row):
        ts, p, v = row["ts"], row["price"], row["volume"]
        if self.opened is None:
            self.opened = dict(start=self.bucket if self.period else ts, open=p, high=p, low=p,
                               close=p, volume=0, ticks=0, value=0)
        bar = self.opened
        bar["ticks"] += 1
        bar["volume"] += v
        bar["value"] += p*v
        bar["high"], bar["low"], bar["close"] = max(bar["high"],p), min(bar["low"],p), p
        if (self.kind == "tick" and bar["ticks"] >= self.size
                or self.kind == "volume" and bar["volume"] >= self.size
                or self.kind == "value" and bar["value"] >= self.size
                or self.kind == "range" and bar["high"] - bar["low"] >= self.size):
            self._close(ts)

    def momentum(self):
        if len(self.window) != self.window.maxlen:
            return None
        first = self.window[0]["open"]
        return _pct(self.window[-1]["close"]-first, first, 10000)


class Market:
    """Session-local feature state with no access to any later event."""
    def __init__(self, cfg):
        self.qty = cfg["qty"]
        self.max_age = cfg["max_age_ms"]
        self.gaps = self.duplicates = self.stale = 0
        self.books = self.ticks = self.buy = self.sell = self.turnover = 0
        self.spreads = self.depth = self.r2 = self.returns = 0
        self.profile = Counter()
        self.ts = self.cumulative = self.last_trade = None
        self.barrier()

    def barrier(self):
        self.book = self.tick = None
        self.features = {}

    def update(self, ts, group):
        # A lost trade or expired quote must not bridge two independently observed windows.
        broken = self.ts is not None and ts-self.ts > self.max_age
        self.ts = ts
        if broken:
            self.barrier()
        trades = []
        has_quote = False
        for row in group:
            if row["ts"] - row["exchange_ts"] > self.max_age:
                self.stale += 1
                broken = True
                self.barrier()
                trades.clear()
                has_quote = False
                continue
            if row["kind"] == "tick":
                trade = row["price"], row["volume"], row["side"]
                if self.cumulative is not None:
                    if self.cumulative == row["cumulative"] and self.last_trade == trade:
                        self.duplicates += 1
                        continue
                    if self.cumulative + row["volume"] != row["cumulative"]:
                        broken = True
                        self.barrier()
                        trades.clear()
                        has_quote = False
                        # A correction or out-of-order tick cannot restore the stream watermark.
                        if row["cumulative"] <= self.cumulative:
                            continue
                self.cumulative = row["cumulative"]
                self.last_trade = trade
            # Keep valid observations in session statistics even if a later row in the
            # same millisecond invalidates the signal window.
            if row["kind"] == "book":
                before = self.book if self.book and ts-min(self.book["ts"],self.book["exchange_ts"]) <= self.max_age else None
                self.features = book_features(row, before, self.qty)
                self.spreads += self.features["spread_bps"]
                self.depth += self.features["bid_depth"] + self.features["ask_depth"]
                self.books += 1
                self.book = row
                has_quote = True
            else:
                price, n = row["price"], row["volume"]
                self.ticks += 1
                self.turnover += price*n
                self.profile[price] += n
                if row["side"] == 1:
                    self.buy += n
                else:
                    self.sell += n
                if self.tick and ts-self.tick["ts"] <= self.max_age:
                    self.r2 += math.log(price/self.tick["price"])**2
                    self.returns += 1
                self.tick = row
                trades.append(row)
        if broken:
            self.gaps += 1
        return broken, has_quote, trades

    def fresh(self):
        return bool(self.tick and self.book and self.ts-min(
            self.book["exchange_ts"], self.book["ts"], self.tick["exchange_ts"], self.tick["ts"]) <= self.max_age)

    def snapshot(self):
        empty = ("ts bid ask spread spread_bps bid_depth ask_depth obi ofi bid_change_pct "
                 "ask_change_pct microprice buy_impact_bps sell_impact_bps")
        levels = {k:[list(x) for x in self.book[k]] if self.book else [] for k in ("bids","asks")}
        return dict(**(self.features or dict.fromkeys(empty.split())), **levels,
                    strength=_pct(self.buy, self.sell), vwap=_pct(self.turnover,self.buy+self.sell,1),
                    volume_profile=[dict(price=p,volume=n) for p,n in self.profile.most_common(10)])

    def frame(self, symbol, momentum, context, held):
        f = self.features
        return dict(symbol=symbol, ts=self.ts, price=self.tick["price"], bid=f["bid"], ask=f["ask"],
                    spread_bps=f["spread_bps"], obi=f["obi"], ofi=f["ofi"], microprice=f["microprice"],
                    momentum_bps=momentum, context_bps=context, vwap=_pct(self.turnover,self.buy+self.sell,1),
                    strength=_pct(self.buy,self.sell), held=held)
