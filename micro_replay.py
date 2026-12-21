"""Independent, long-only research scenarios. No credentials, wire orders or real holdings."""
from collections import deque

if __package__:
    from .microbars import integer, sweep
else:
    from microbars import integer, sweep


def rule(frame):
    """One fixed baseline. A positive queue alone is never a buy trigger."""
    change, obi = frame["momentum_bps"], frame["obi"]
    context = frame["context_bps"]
    if change > 0 and obi >= 0.05 and (context is None or context >= 0):
        return "BUY"
    if change < 0 and obi <= -0.05 and (context is None or context <= 0):
        return "SELL"
    return "HOLD"


def _response(predict, frame):
    if predict is None:
        return rule(frame), 0
    result = predict(frame)
    if result is None:
        return None, 0
    if (type(result) is not dict or set(result) != {"action", "latency_ms"}
            or result["action"] not in ("BUY","HOLD","SELL")
            or not integer(result["latency_ms"], 0, 60000)):
        raise ValueError("비교 모델은 BUY·HOLD·SELL과 처리 지연만 반환해야 합니다.")
    return result["action"], result["latency_ms"]


class Replay:
    """One pass over a day. All orders wait for the next eligible book after the decision."""
    def __init__(self, cfg, predict=None):
        self.cfg, self.predict = cfg, predict
        self.capital = self.cash = cfg["capital"]
        self.period = cfg["decision_s"]*1000
        self.horizon = cfg["horizon_s"]*1000
        self.holding = cfg["min_hold_s"]*1000
        self.cooldown = cfg["cooldown_s"]*1000
        self.age = cfg["max_age_ms"]
        self.held = self.turnover = self.fees = 0
        self.fills = self.buys = self.sells = self.expired = self.unfilled = 0
        self.signals = self.hits = self.scored = self.suppressed = 0
        self.decisions = self.abstained = 0
        self.last_eval = self.pending = self.last_fill = self.entry = None
        self.targets = deque()
        self.peak, self.drawdown = self.capital, 0
        self.history = deque(maxlen=12)

    def _charge(self, amount):
        # Round the scenario fee to the nearest won, per side.
        return (amount*self.cfg["cost_bps"]+10000)//20000

    def _mark(self, market):
        if not self.held:
            return self.cash
        if not market.book or market.ts-min(market.book["ts"],market.book["exchange_ts"]) > self.age:
            return None
        gross = sweep(market.book["bids"],self.held)
        if gross is not None:
            return self.cash + gross - self._charge(gross)

    def _observe(self, market):
        equity = self._mark(market)
        if equity is not None:
            self.peak = max(self.peak, equity)
            self.drawdown = min(self.drawdown, (equity-self.peak)/self.peak)

    def _release(self, market):
        decision_at, ready, action, qty = self.pending
        if market.ts <= decision_at or market.ts < ready:
            return
        self.pending = None
        if market.ts >= decision_at+self.horizon or market.ts-decision_at > self.age:
            self.expired += 1
            return
        # Crossing the displayed book is a conservative price proxy, not a claim of actual fills.
        gross = sweep(market.book["asks" if action=="BUY" else "bids"],qty)
        if gross is None:
            self.unfilled += 1
            return
        fee = self._charge(gross)
        if action == "BUY":
            if gross+fee > self.cash:
                self.unfilled += 1
                return
            self.entry = market.ts
            self.buys += 1
            self.held = qty
            self.cash -= gross + fee
        else:
            self.sells += 1
            self.cash += gross - fee
            self.held = 0
            self.entry = None
        self.turnover += gross
        self.fees += fee
        self.last_fill = market.ts
        self.fills += 1

    def ingest(self, market, gap, quote):
        if gap:
            self.targets.clear()
            if self.pending:
                self.expired += 1
                self.pending = None
        if quote:
            if self.pending:
                self._release(market)
            self._observe(market)
            while self.targets and self.targets[0][0] <= market.ts:
                target, ref, direction = self.targets.popleft()
                if market.ts-target > self.age:
                    continue
                self.scored += 1
                mid = market.features["bid"] + market.features["ask"]
                self.hits += int((mid-ref)*direction > 0)

    def decide(self, symbol, market, primary, context):
        now = market.ts
        if self.last_eval is not None and now-self.last_eval < self.period:
            return
        self.last_eval = now
        momentum = primary.momentum()
        trend = context.momentum() if context else None
        if (not market.fresh() or momentum is None or context and trend is None):
            self.abstained += 1
            return
        frame = market.frame(symbol, momentum, trend, self.held)
        action, delay = _response(self.predict, frame)
        if action is None:
            self.abstained += 1
            return
        self.decisions += 1
        lag = delay + self.cfg["latency_ms"]
        self.history.append(dict(ts=now, action=action, latency_ms=lag, held=self.held))
        if action == "HOLD":
            return
        self.signals += 1
        if lag >= self.horizon or lag > self.age:
            self.expired += 1
            return
        bid, ask = market.features["bid"], market.features["ask"]
        self.targets.append((now+self.horizon, bid+ask, 1 if action == "BUY" else -1))
        entering = action == "BUY"
        if (self.pending or entering == bool(self.held)
                or not entering and now-self.entry < self.holding
                or entering and self.last_fill is not None and now-self.last_fill < self.cooldown):
            self.suppressed += 1
            return
        qty = self.cfg["qty"] if entering else self.held
        self.pending = now, now+lag, action, qty

    def finish(self, market, bars):
        equity = self._mark(market)
        return dict(bars=bars, decisions=self.decisions, abstained=self.abstained,
                    buys=self.buys, sells=self.sells, fills=self.fills, fees=self.fees, held=self.held,
                    profit=None if equity is None else equity-self.capital,
                    drawdown=self.drawdown, turnover=self.turnover, scored=self.scored, hits=self.hits,
                    signals=self.signals, latency_expired=self.expired, suppressed=self.suppressed,
                    unfilled=self.unfilled+int(self.pending is not None), history=list(self.history))


def combine(results, capital):
    """Equal day budgets. Returns are daily means. MDD is the worst intraday drawdown."""
    if not results:
        return None
    keys = ("bars decisions abstained buys sells fills fees turnover scored hits signals "
            "latency_expired suppressed unfilled")
    info = {k:sum(day[k] for day in results) for k in keys.split()}
    info["days"] = len(results)
    info["active_days"] = sum(day["decisions"] > 0 for day in results)
    info["positive_days"] = sum((r["profit"] or 0) > 0 for r in results)
    info["history"] = results[-1]["history"]
    baseline = len(results)*capital
    reason = ""
    if not info["decisions"]:
        reason = "완성된 연속 봉·신선한 호가·비교 응답이 부족합니다."
    elif any(day["profit"] is None for day in results):
        reason = "마지막 호가 잔량 또는 시점 미확인으로 보유분을 평가할 수 없습니다."
    valid = not reason
    profit = sum(day["profit"] for day in results) if valid else None
    if valid and not info["fills"]:
        reason = "모의 체결 없음"
    return dict(**info, reason=reason, profit=profit,
                return_pct=round(100*profit/baseline,8) if valid else None,
                mdd_pct=round(min(day["drawdown"] for day in results)*100,8) if valid else None,
                turnover_pct=round(info["turnover"]*100/baseline,6),
                accuracy_pct=round(info["hits"]*100/info["scored"],4) if info["scored"] else None)
