"""Point-in-time price and volume baseline. Inputs are closed five-minute bars."""
from datetime import datetime, timedelta
from fractions import Fraction
import re


TARGET_BPS = 1_000
EXIT_BPS = 200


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
            end = datetime.fromisoformat(bar.get("occurred"))
        except (ValueError, TypeError):
            return None
        if (end.utcoffset() != timedelta(hours=9) or end.minute % 5 or end.second
                or end.microsecond or end.date().isoformat() != bar.get("day")):
            return None
        times.append(end)
    if pair[0]["day"] != pair[1]["day"] or times[1] - times[0] != timedelta(minutes=5):
        return None
    at = view.get("at", pair[1]["occurred"])
    if pair[1]["occurred"] != at:
        return None
    for bar in pair:
        # Upstream resolves revisions. Reject late records if a view was assembled by hand.
        if "collected" in bar or "available" in bar:
            try:
                if not bar["occurred"] <= bar["collected"] <= bar["available"] <= at:
                    return None
            except (KeyError, TypeError):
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
