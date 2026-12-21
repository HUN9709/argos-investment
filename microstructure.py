"""5.7.9–13. Local, single-instrument, point-in-time book and tape replay."""
from itertools import groupby
import math

if __package__:
    from .micro_demo import rows as demo
    from .microbars import DEFAULTS, Bars, Market, sessions, validate
    from .micro_replay import Replay, combine
else:
    from micro_demo import rows as demo
    from microbars import DEFAULTS, Bars, Market, sessions, validate
    from micro_replay import Replay, combine


# Defined before the sample is examined. Holdout scores never choose thresholds.
_GRID = (("second",1), ("second",5), ("second",30), ("minute",1), ("minute",5),
         ("tick",20), ("volume",100), ("value",10_000_000), ("range",500))
_UNITS = dict(second="초", minute="분", tick="틱", volume="주", value="원 거래대금", range="원 변동폭")


def _recipes(cfg, predict):
    configured = cfg["bar"], cfg["size"]
    for kind, size in dict.fromkeys([configured, *_GRID]):
        label = f"{size:,}" + _UNITS[kind]
        if configured == (kind,size):
            label = "선택 · " + label
        yield f"{kind}-{size}", label, kind, size, None
    if predict is not None:
        yield "model", "비교 모델", *configured, predict


def _session(day, cfg, choices):
    """Market state and closed bars are shared. Research books and decisions are isolated."""
    symbol = day[0]["symbol"]
    market = Market(cfg)
    bars = {(k,n): Bars(k,n,cfg["window"]) for _,_,k,n,_ in choices}
    context = Bars("second", cfg["context_s"], 2) if cfg["context_s"] else None
    all_bars = [*bars.values(), *([context] if context else [])]
    scenarios = {key:(Replay(cfg,model), bars[k,n]) for key,_,k,n,model in choices}

    # Rows delivered on one timestamp are simultaneous. No fill can cross this cutoff.
    for ts, group in groupby(day, lambda row:row["ts"]):
        broken, quote, ticks = market.update(ts, group)
        for current in all_bars:
            if broken:
                current.reset()
            current.advance(ts)
            for tick in ticks:
                current.tick(tick)
        for replay, primary in scenarios.values():
            replay.ingest(market, broken, quote)
            replay.decide(symbol, market, primary, context)
    return (market, list(bars[cfg["bar"],cfg["size"]].recent),
            {key:replay.finish(market, primary.count) for key,(replay,primary) in scenarios.items()})


def _profile(markets, duration_ms):
    def count(k):
        return sum(getattr(m,k) for m in markets)
    books, ticks, returns = count("books"), count("ticks"), count("returns")
    return dict(days=len(markets), books=books, ticks=ticks, gaps=count("gaps"),
                duplicates=count("duplicates"), stale=count("stale"),
                volume=count("buy")+count("sell"), turnover=count("turnover"),
                mean_spread_bps=round(count("spreads")/books,6) if books else None,
                volatility_bps=round(10000*math.sqrt(count("r2")/returns),6) if returns else None,
                mean_depth=round(count("depth")/books,3) if books else None,
                ticks_per_minute=round(60_000*ticks/duration_ms,3) if duration_ms else None)


def _rank(results):
    """Only the first days contribute to candidate selection. Never rerank after validation."""
    if results[0]["test"] is None:
        return None, "3거래일 미만입니다. 기록과 전체 구간 통계만 확인하세요."
    qualified = []
    for item in results:
        train = item["train"]
        if (not train.get("partial") and train["active_days"] == train["days"]
                and train["return_pct"] is not None
                and train["return_pct"] > 0 and train["buys"] >= 2
                and train["decisions"] >= 10 and train["positive_days"] >= 2):
            qualified.append(item)
    if not qualified:
        return None, "선정 구간 매일 판단, 수익일 2일 이상, 진입 2회 이상, 유효 판단 10회 이상인 양수익 후보가 없습니다."
    best = max(qualified, key=lambda row:(row["train"]["return_pct"],row["train"]["mdd_pct"],
                                           -row["train"]["turnover_pct"]))
    test = best["test"]
    if (test.get("partial") or test["active_days"] != test["days"] or not test["buys"]
            or test["return_pct"] is None or test["return_pct"] <= 0):
        return None, best["label"] + "의 후속 구간 수익 또는 표본이 부족합니다. 차순위로 교체하지 않습니다."
    return best["id"], "선정 구간 1위가 후속 구간에서도 양수익입니다. 연구 후보이며 자동 적용하지 않습니다."


def run(rows, config, *, predict=None):
    """Replay one normalized book/tick stream. predict accepts a frozen public view or abstains."""
    cfg = validate(config)
    if predict is not None and not callable(predict):
        raise ValueError("검증된 비교 응답을 선택하세요.")
    days = sessions(rows)
    split = max(2, 3*len(days)//5) if len(days)>=3 else len(days)
    choices = list(_recipes(cfg,predict))
    records = {key:[] for key,*_ in choices}
    duration = 0
    markets = []
    for day in days:
        market, recent, stats = _session(day,cfg,choices)
        markets.append(market)
        duration += day[-1]["ts"]-day[0]["ts"]
        for key, result in stats.items():
            records[key].append(result)
    comparisons = []
    for key,label,kind,size,_ in choices:
        training = combine(records[key][:split], cfg["capital"])
        test = combine(records[key][split:], cfg["capital"])
        if key == "model":
            # The model gets the same decision opportunities as the selected rule.
            # Budget-limited or cherry-picked responses remain descriptive only.
            for phase, metrics in (("train", training), ("test", test)):
                if metrics is not None:
                    expected = comparisons[0][phase]["decisions"]
                    metrics["partial"] = metrics["decisions"] != expected
                    if metrics["partial"]:
                        message = f'모델 응답 {metrics["decisions"]}/{expected}회로 선정 제외'
                        metrics["reason"] = " · ".join(filter(None, (metrics["reason"],message)))
        comparisons.append(dict(id=key, label=label, bar=kind, size=size, train=training, test=test))
    best, reason = _rank(comparisons)
    return dict(symbol=rows[0]["symbol"], config=cfg, order_enabled=False,
                features=market.snapshot(), profile=_profile(markets,duration),
                bars=recent, summary=combine(records[choices[0][0]],cfg["capital"]),
                comparison=comparisons, best=best, reason=reason,
                split=dict(train_days=split, test_days=len(days)-split,
                           test_start=days[split][0]["ts"] if split<len(days) else None))
