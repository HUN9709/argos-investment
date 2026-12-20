"""Point-in-time feed.v2 observation. No clock, account writes or broker dependency."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
from statistics import median

if __package__:
    from . import baseline
    from .selection import _symbol, _time
else:
    import baseline
    from selection import _symbol, _time


VERSION = "observation.v1"
STRATEGY = "price-volume.5m.v1"
TTL = timedelta(seconds=5)
STEP = timedelta(minutes=5)
_ISSUES = {
    "gap": "수신 공백", "partial": "시작 구간 불완전", "no_ticks": "체결 미수신",
    "unconfirmed": "기한 내 봉 미확정", "sequence_conflict": "체결 순서 충돌",
    "volume_mismatch": "누적량 불일치", "correction_mismatch": "정정 거래량 불일치",
    "blocked": "필수 구독 누락",
}


def _number(value, minimum=0):
    return type(value) is int and minimum <= value < 2**53


def _account(source):
    """Project only virtual balances, exposure and explicit paper limits."""
    state = {k: deepcopy(source[k]) for k in
             ("cash", "available", "reserved", "positions", "sellable", "version", "day")}
    state["open_orders"] = [{k: order[k] for k in ("symbol", "status", "action", "remaining")}
                            for order in source["open_orders"]]
    state.update(fee_bps=source.get("fee_bps", 10), tax_bps=source.get("tax_bps", 20),
                 cap=source.get("cap", 10), locked=source.get("locked", False))
    if (not all(_number(state[k]) for k in ("cash", "available", "reserved", "version",
                                            "fee_bps", "tax_bps", "cap"))
            or state["cash"] != state["available"] + state["reserved"]
            or state["fee_bps"] + state["tax_bps"] > 10_000 or state["cap"] > 10
            or type(state["locked"]) is not bool
            or not all(_symbol(k) and _number(v) for key in ("positions", "sellable")
                       for k, v in state[key].items())
            or any(q > state["positions"].get(s, 0) for s, q in state["sellable"].items())
            or any(not _symbol(o["symbol"]) or not _number(o["remaining"], 1)
                   or o["action"] not in ("buy", "sell")
                   or o["status"] not in ("OPEN", "UNKNOWN", "CANCELLING")
                   for o in state["open_orders"])):
        raise ValueError("고정 계좌의 보유·예약·비용·한도를 확인하세요.")
    return state


def _bar(decision, wait):
    """Use only the bar frozen at its own input cutoff, never charts or revisions."""
    if decision["eligible"] is not True or decision["reason"] != "eligible":
        return None
    b = decision["bar"]
    end = _time(decision["occurred"])
    if (not isinstance(b, dict) or decision["day"] != end.date().isoformat()
            or end.minute % 5 or end.second or end.microsecond
            or not _number(decision["cutoff_seq"], 1)
            or _time(decision["start"]) != end - STEP or _time(decision["deadline"]) != end + wait
            or b["symbol"] != decision["symbol"] or b["occurred"] != decision["occurred"]
            or b["historical"] is not False or b["eligible"] is not True
            or not end <= _time(b["collected"]) <= _time(b["available"]) <= end + wait
            or not all(_number(b[k], 1) for k in ("open", "close", "high", "low", "volume", "version"))
            or not b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]):
        return None
    return dict(b, market="KRX", kind="bar", confirmed=True, day=decision["day"],
                ingest_seq=decision["cutoff_seq"])


def _windows(report):
    if report.get("format") != "feed.v2" or report.get("source") not in ("normal", "gap", "stream"):
        return
    plan = report["plan"]
    active = plan["active"]
    if (not _number(report["wait_ms"]) or report["wait_ms"] >= 300000
            or len(active) != len(set(active)) or set(active).intersection(plan["waiting"])
            or any(not _symbol(s) or not plan["reasons"].get(s) for s in active + plan["waiting"])):
        raise ValueError("시세 구독과 대기 설정을 확인하세요.")
    wait = timedelta(milliseconds=report["wait_ms"])
    frames = defaultdict(dict)
    for d in report["decisions"]:
        group = frames[d["occurred"]]
        if d["symbol"] not in active or d["symbol"] in group:
            raise ValueError("종목별 시세 마감이 중복되거나 구독과 일치하지 않습니다.")
        group[d["symbol"]] = d
    previous, last_seq = {}, 0
    for at, group in sorted(frames.items()):
        seq = next(iter(group.values()))["cutoff_seq"]
        if (not _number(seq) or seq < last_seq or set(group) != set(active)
                or any(d["cutoff_seq"] != seq or _time(d["deadline"]) != _time(at) + wait
                       for d in group.values())):
            raise ValueError("시세 마감 순번과 모집단을 확인하세요.")
        current, views = {}, {}
        for symbol in active:
            d = group[symbol]
            b = current[symbol] = _bar(d, wait)
            prior = previous.get(symbol)
            valid = bool(b and prior and prior["day"] == b["day"]
                         and _time(at) - _time(prior["occurred"]) == STEP)
            reason = (_ISSUES.get(d["reason"], "확정 봉 근거 불일치") if not b
                      else "연속된 확정 5분봉 두 개 필요")
            views[symbol] = dict(ready=valid, symbol=symbol, bars=[prior, b] if valid else [],
                                 at=at, input_cutoff=d["deadline"], cutoff_seq=seq, reason=reason)
        yield at, group, current, views
        previous, last_seq = current, seq


def assess(report):
    """Measure pair coverage separately from provenance, restart and replay checks."""
    quality = report.get("quality", {})
    pairs, excluded = Counter(), Counter()
    for _, group, _, views in _windows(report):
        for symbol, view in views.items():
            if not view["ready"]:
                excluded[group[symbol]["reason"]] += 1
                continue
            q = quality.get(symbol, {})
            if (q.get("confirmation", {}).get("count", 0) - q.get("late", 0) >= 2
                    and q.get("received", {}).get("count", 0) >= 3):
                pairs[symbol] += 1
    real_feed = report.get("source") == "stream" and report.get("stats", {}).get("ticks", 0) > 0
    ready = bool(pairs) and report["plan"]["blocked"] is False
    if report.get("format") != "feed.v2":
        reason = "마감 순번이 있는 새 시세 기록 필요"
    elif report.get("source") == "history":
        reason = "과거 조회는 실시간 체결 검증에서 제외"
    elif not ready:
        reason = "기한 내 확정된 연속 5분봉 두 개 필요"
        problems = [_ISSUES[key] for key in excluded if key in _ISSUES]
        if problems:
            reason += " · " + ", ".join(problems)
    elif not real_feed:
        reason = "합성 시세 확인 · 장중 실수신 미실행"
    elif report.get("complete") is not True:
        reason = "연속 확정 확인 · 수집 종료 대기"
    elif report.get("verified") is not True:
        reason = "연속 확정 확인 · 저장 기록 재생 대기"
    else:
        reason = "연속 확정과 저장 기록 재생 일치"
    return dict(live=real_feed, ready=ready, pairs=sum(pairs.values()), symbols=sorted(pairs),
                by_symbol=dict(pairs), reason=reason, external_requests=0,
                passed=ready and real_feed and report.get("complete") is True
                and report.get("verified") is True)


def _hold(row, reason):
    row.update(action="defer", approved=0, valid=False, fee=0, tax=0, reason=reason)


def _allocate(row, state, equity, cash, block):
    """Share buying power within a cutoff. Never add proceeds from hypothetical sells."""
    symbol, price, intent = row["symbol"], row["price"], row["intent"]
    held = state["positions"].get(symbol, 0)
    if intent == "ABSTAIN":
        return cash
    if block:
        _hold(row, block)
        return cash
    row.update(valid=True, action="keep")
    if intent == "KEEP":
        return cash
    buying = intent == "INCREASE_TO"
    requested = max(0, equity * row["target_bps"] // (10_000 * price) - held) if buying else held
    row["requested"] = requested
    if any(o["symbol"] == symbol for o in state["open_orders"]):
        _hold(row, "미체결 주문 대조 필요")
        return cash
    if not requested:
        row["reason"] = "목표 비중 충족" if held else "목표 비중 내 1주 미만"
        return cash
    if buying:
        qty = min(requested, max(0, state["cap"] - held))
        while qty and qty * price + qty * price * state["fee_bps"] // 10_000 > cash:
            qty -= 1
    else:
        qty = min(requested, state["sellable"].get(symbol, 0))
    if not qty:
        _hold(row, ("보유 한도 또는 수수료 포함 현금 부족" if buying else "매도 가능 수량 부족"))
        return cash
    gross = price * qty
    row.update(action="buy" if buying else "sell", approved=qty,
               fee=gross * state["fee_bps"] // 10_000,
               tax=0 if buying else gross * state["tax_bps"] // 10_000)
    if qty < requested:
        row["reason"] += " · 한도·가용 잔고에 따라 수량 축소"
    return cash - gross - row["fee"] if buying else cash


def _summary(result):
    rows = result["rows"]
    valid = sum(r["valid"] for r in rows)
    delays = sorted(r["latency_ms"] for r in rows if r["latency_ms"] is not None)
    result.update(scheduled=len(rows), valid=valid, valid_rate=valid / len(rows) if rows else None,
                  approved=sum(r["approved"] > 0 for r in rows), deferred=len(rows) - valid,
                  reasons=dict(Counter(r["reason"] for r in rows if not r["valid"])),
                  latency=dict(count=len(delays), p50_ms=median(delays) if delays else None,
                               p95_ms=delays[(len(delays) * 95 - 1) // 100] if delays else None))
    return result


def defer(evaluation, reason):
    """Preserve the input audit trail but remove all authorizations in a copy."""
    result = deepcopy(evaluation)
    result["rehearsal"] = False
    result.pop("local_permit", None)
    for row in result["rows"]:
        if row["valid"]:
            _hold(row, reason)
    return _summary(result)


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def evaluate(report, account):
    """Evaluate independent cutoffs against one fixed account. Never simulate a fill."""
    state = _account(account)
    plan = deepcopy(report["plan"])
    result = dict(version=VERSION, run_id=report["run_id"], source=report["source"],
                  strategy=STRATEGY, model=None, account=state, plan=plan,
                  rehearsal=report.get("rehearsal") is True and report["source"] == "normal",
                  config=dict(target_bps=baseline.TARGET_BPS, exit_bps=baseline.EXIT_BPS,
                              candidates=2, ttl_ms=5000, wait_ms=report["wait_ms"]),
                  unobserved=plan["waiting"].copy(), external_requests=0)
    identity = _digest(result)
    held = {s: q for s, q in state["positions"].items() if q}
    required = set(held) | {o["symbol"] for o in state["open_orders"]}
    rows = result["rows"] = []
    for at, group, current, views in _windows(report):
        deadline = _time(next(iter(group.values()))["deadline"])
        expires = deadline + TTL
        completed = report.get("completed_at", {}).get(at)
        finished = _time(completed) if completed else None
        block = ""
        if "completed_at" in report and (not finished or finished < deadline):
            block = "판단 완료 시각 미확인"
        elif finished and finished > expires:
            block = "판단 기한 초과"
        elif state["locked"] or any(o["status"] == "UNKNOWN" for o in state["open_orders"]):
            block = "고정 계좌 잠금 또는 미확인 주문"
        elif plan["blocked"] or required.difference(plan["active"]):
            block = "필수 구독 누락"
        elif any(not current[s] for s in held):
            block = "보유 종목 평가 시세 부족"
        cash = state["available"]
        equity = None if block else state["cash"] + sum(q * current[s]["close"] for s, q in held.items())
        ranked = baseline.rank(views, result["config"]["candidates"])
        # A decision depends on the whole ranking pool, never on future quality or suffix events.
        frame = _digest([identity, at, group, views])
        for symbol in ranked + sorted(set(views).difference(ranked)):
            d, b = group[symbol], current[symbol]
            proposal = baseline.propose(views[symbol], symbol in ranked, held.get(symbol, 0))
            intent = baseline.intent_v2(proposal)
            latency = None
            if b and finished and finished >= deadline:
                latency = (finished - _time(b["collected"])) // timedelta(microseconds=1) / 1000
            row = dict(intent, decision_id=_digest([frame, symbol])[:32], symbol=symbol,
                       occurred=at, deadline=d["deadline"], cutoff_seq=d["cutoff_seq"],
                       expires_at=expires.isoformat(), completed_at=completed, latency_ms=latency,
                       price=b["close"] if b else None, volume=b["volume"] if b else None,
                       available=b["available"] if b else None, collected=b["collected"] if b else None,
                       bar_version=b["version"] if b else None, input_reason=d["reason"],
                       candidate=symbol in ranked, rank=ranked.index(symbol) + 1 if symbol in ranked else None,
                       proposal_reason=intent["reason"], equity=equity, cash_before=cash,
                       valid=False, action="defer", requested=0, approved=0, fee=0, tax=0)
            cash = _allocate(row, state, equity, cash, block)
            rows.append(row)
    if result["rehearsal"]:
        # Only a new synthetic run may select one proposal for the isolated local broker.
        first = next((row for row in rows if row["action"] == "buy" and row["approved"]), None)
        if first:
            result["local_permit"] = dict(run_id=result["run_id"], environment="local",
                                          **{k: first[k] for k in ("decision_id", "symbol", "approved",
                                                                    "price", "deadline", "expires_at")})
    return _summary(result)
