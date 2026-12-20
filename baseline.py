"""Point-in-time price and volume baseline. Inputs are closed five-minute bars."""
from datetime import timedelta
from fractions import Fraction
import re

if __package__:
    from .selection import _time
else:
    from selection import _time


TARGET_BPS = 1_000
EXIT_BPS = 200
INTENT_V2 = "intent.v2"


def intent_v2(proposal):
    """Adapt a strategy proposal, leaving quantity, direction and limits to the ledger."""
    if (not isinstance(proposal, dict)
            or not proposal.keys() <= {"intent", "target_bps", "reason", "contract", "original_intent"}):
        raise ValueError("매매 의도 필드를 확인하세요.")
    action, weight, reason = (proposal.get(k) for k in ("intent", "target_bps", "reason"))
    if not isinstance(reason, str) or not reason.strip() or not reason.isprintable():
        raise ValueError("판단 사유를 확인하세요.")
    original = proposal.get("original_intent", action)
    legacy = action in ("target", "keep", "missing")
    if legacy:
        if proposal.get("contract", "intent.v1") != "intent.v1" or action != original:
            raise ValueError("이전 매매 의도의 버전과 원본을 확인하세요.")
        if action == "target":
            if type(weight) is not int or not 0 <= weight <= 10_000:
                raise ValueError("이전 목표 비중을 확인하세요.")
            if weight == 0:
                action, weight = "EXIT", None
            else:
                action = "INCREASE_TO"
        else:
            action = "KEEP" if action == "keep" else "ABSTAIN"
    elif proposal.get("contract", INTENT_V2) != INTENT_V2:
        raise ValueError("지원하지 않는 매매 의도 버전입니다.")
    if action in ("INCREASE_TO", "REDUCE_TO", "REBALANCE_TO"):
        if type(weight) is not int or not 1 <= weight <= 10_000:
            raise ValueError("목표 비중은 1~10,000bp의 정수여야 합니다. 청산은 EXIT를 사용하세요.")
    elif action not in ("KEEP", "EXIT", "ABSTAIN") or weight is not None:
        raise ValueError("매매 의도와 목표 비중 조합을 확인하세요.")
    sources = {"KEEP":"keep", "ABSTAIN":"missing", "INCREASE_TO":"target", "EXIT":"target"}
    if original != action and (action not in sources or original != sources[action]):
        raise ValueError("원래 제안과 현재 매매 의도가 일치하지 않습니다.")
    return dict(contract=INTENT_V2, original_intent=original, intent=action,
                target_bps=weight, reason=reason)


def _pair(view, symbol=None):
    """Reject unusable views even if a caller accidentally marks them ready."""
    if not isinstance(view, dict) or view.get("ready") is not True:
        return None
    if symbol is not None and view.get("symbol", symbol) != symbol:
        return None
    symbol = view.get("symbol", symbol)
    bars = view.get("bars")
    if not isinstance(bars, (list, tuple)) or len(bars) < 2:
        return None
    pair = bars[-2:]
    rolling = (view.get("data_version") == "argos.regular_tape.v1"
               and type(view.get("interval_minutes")) is int and view["interval_minutes"] == 1)
    times = []
    for bar in pair:
        if (not isinstance(bar, dict) or bar.get("kind") != "bar"
                or bar.get("market") != "KRX" or bar.get("confirmed") is not True
                or not isinstance(bar.get("symbol"), str)
                or not re.fullmatch(r"[0-9]{6}", bar["symbol"])
                or (symbol is not None and bar["symbol"] != symbol)
                or type(bar.get("close")) is not int or bar["close"] <= 0
                or type(bar.get("volume")) is not int or bar["volume"] < 0):
            return None
        symbol = bar["symbol"]
        try:
            end = _time(bar.get("occurred"))
        except (ValueError, TypeError):
            return None
        if ((not rolling and end.minute % 5) or end.second or end.microsecond
                or end.date().isoformat() != bar.get("day")):
            return None
        times.append(end)
    if pair[0]["day"] != pair[1]["day"] or times[1] - times[0] != timedelta(minutes=5):
        return None
    at = view.get("at", pair[1]["occurred"])
    try:
        cutoff = _time(view.get("input_cutoff", at))
        seq = view.get("cutoff_seq")
        if (_time(at) != times[1] or not times[1] <= cutoff < times[1]+timedelta(minutes=1 if rolling else 5)
                or seq is not None and (type(seq) is not int or seq < 0)):
            return None
    except (ValueError, OverflowError, TypeError):
        return None
    timed = "input_cutoff" in view or "cutoff_seq" in view
    for bar, end in zip(pair, times):
        # Legacy untimed examples contain only prices. New views need receipt evidence.
        if not timed and not any(k in bar for k in ("collected", "available", "ingest_seq")):
            continue
        try:
            available = _time(bar["available"])
            if not end <= _time(bar["collected"]) <= available <= cutoff:
                return None
        except (KeyError, TypeError, ValueError):
            return None
        received = bar.get("ingest_seq")
        if "ingest_seq" in bar and (type(received) is not int or received < 0):
            return None
        if seq is not None and available == cutoff and (received is None or received > seq):
            return None
    return pair


def _rising(previous, current):
    return current["close"] > previous["close"] and current["volume"] > previous["volume"]


def rank(views, limit=2):
    """Screen the full universe before subscription selection, never held assets alone."""
    if type(limit) is not int or limit < 0:
        raise ValueError("후보 수는 음수가 아닌 정수여야 합니다.")
    ranked = []
    for symbol, view in views.items():
        pair = _pair(view, symbol)
        if pair and _rising(*pair):
            previous, current = pair
            value = current["close"] * current["volume"]
            relative = Fraction(current["close"], previous["close"])
            ranked.append((-value, -relative, symbol))
    return [symbol for _, _, symbol in sorted(ranked)[:limit]]


def propose(view, candidate, held):
    """A missing decision never implies liquidation. An exit needs an explicit drop."""
    if type(held) is not int or held < 0 or type(candidate) is not bool:
        raise ValueError("보유 수량과 후보 여부를 확인하세요.")
    pair = _pair(view)
    if not pair:
        reason = view.get("reason") if isinstance(view, dict) and not view.get("ready") else None
        return dict(intent="missing", target_bps=None, reason=reason or "연속된 확정 5분봉 두 개 필요")
    previous, current = pair
    if held and current["close"] * 10_000 <= previous["close"] * (10_000 - EXIT_BPS):
        return dict(intent="target", target_bps=0, reason="직전 5분봉 대비 2% 이상 하락 · 보유분 매도")
    if candidate and _rising(*pair):
        return dict(intent="target", target_bps=TARGET_BPS, reason="종가·거래량 동반 상승 · 후보 진입")
    if not _rising(*pair):
        reason = "종가·거래량 동반 상승 조건 미충족"
    else:
        reason = "후보 순위 밖 · 신규 진입 보류"
    return dict(intent="keep", target_bps=None, reason=reason)


if __name__ == "__main__":
    import json
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    sample = dict(ready=True, bars=[
        dict(kind="bar", market="KRX", symbol="005930", day="2026-12-17",
             occurred=f"2026-12-17T{time}:00+09:00", close=price, volume=volume, confirmed=True)
        for time, price, volume in [("09:55", 90_000, 100), ("10:00", 91_000, 200)]
    ])
    names = rank({"005930": sample})
    print(json.dumps(dict(candidates=names, proposal=propose(sample, "005930" in names, 0)),
                     ensure_ascii=False))
