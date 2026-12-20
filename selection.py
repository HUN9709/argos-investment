"""Normalize provider text and review entry proposals without creating orders."""
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException
import json
import re


_SCALE = 10**10
_THRESHOLD = _SCALE // 5  # +0.20, before display rounding
_CLOCK_ERROR = (TypeError, ValueError, KeyError, OverflowError)


def _time(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+09:00", value):
        raise ValueError
    return datetime.fromisoformat(value)


def _duration(seconds):
    if type(seconds) is not int or seconds <= 0:
        raise ValueError
    return timedelta(seconds=seconds)


def _text(value):
    return isinstance(value, str) and value.strip() and value.isprintable()


def _symbol(code):
    return isinstance(code, str) and re.fullmatch("[0-9]{6}", code)


def _scaled(value):
    """Refuse excess precision instead of rounding an input across the gate."""
    if type(value) not in (int, float, Decimal):
        raise ValueError
    number = Decimal(str(value))
    if not number.is_finite() or not -1 <= number <= 1 or number.as_tuple().exponent < -10:
        raise ValueError
    return int(number * _SCALE) if number else 0


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _parse(raw):
    if not isinstance(raw, str) or not 0 < len(raw) <= 4096:
        raise ValueError
    body = json.loads(raw, object_pairs_hook=_unique, parse_float=Decimal)
    if (not isinstance(body, dict) or body.keys() != {"eligible", "score", "reason"}
            or type(body["eligible"]) is not bool or not _text(body["reason"])):
        raise ValueError
    return body["eligible"], _scaled(body["score"]) / _SCALE, body["reason"].strip()


def normalize(event, recipe, raw, at, *, available=None, error=None):
    """Bind one strict JSON result to trusted local metadata, never to model-provided IDs."""
    if not isinstance(event, dict):
        event = {}
    if not isinstance(recipe, dict):
        recipe = {}
    result = dict(contract="signal.v1", candidate_contract="candidates.v1",
                  eligible=False, status="abstain", score=None, reason="사건 또는 레시피 오류",
                  as_of=at, forecast_start=at, available_at=at if available is None else available,
                  forecast_end=None, expires_at=None, candidate_expires_at=None,
                  published_at=event.get("occurred"), collected_at=event.get("collected"),
                  evidence_available_at=event.get("available"), recipe_version=recipe.get("version"))
    for field in ("symbol", "event_id", "source", "kind"):
        result[field] = event.get(field)
    for field in ("provider", "model", "prompt_id", "calibration_id", "horizon_seconds",
                  "ttl_seconds", "candidate_ttl_seconds"):
        result[field] = recipe.get(field)
    if (not _symbol(result["symbol"]) or result["provider"] not in ("openai", "anthropic")
            or type(result["recipe_version"]) is not int or result["recipe_version"] <= 0
            or not all(_text(result[k]) for k in ("event_id", "source", "model", "prompt_id",
                                                  "calibration_id"))):
        return result
    try:
        start, ready = _time(at), _time(result["available_at"])
        end = start + _duration(result["horizon_seconds"])
        expires = start + _duration(result["ttl_seconds"])
        candidate_end = start + _duration(result["candidate_ttl_seconds"])
        result.update(forecast_end=end.isoformat(), expires_at=expires.isoformat(),
                      candidate_expires_at=candidate_end.isoformat())
        if not (_time(event["occurred"]) <= _time(event["collected"]) <=
                _time(event["available"]) <= start <= ready):
            return dict(result, reason="미래 자료 또는 분석 시각 오류")
    except _CLOCK_ERROR:
        return dict(result, reason="시각이나 유효 기간 오류")
    if error is not None:
        reason = "분석 시간 초과" if error == "timeout" else (
            "분석 응답 형식 오류" if error == "format" else "분석기 응답 실패")
        return dict(result, reason=reason)
    if ready >= min(end, expires, candidate_end):
        return dict(result, reason="응답 도착 전 유효 기간 만료")
    try:
        member, score, reason = _parse(raw)
    except (TypeError, ValueError, DecimalException, RecursionError):
        return dict(result, reason="분석 응답 형식 오류")
    return dict(result, status="ok", eligible=member, score=score, reason=reason)


def eligible(signal, now):
    """Membership is separate from how long the direction can be used."""
    if (not isinstance(signal, dict) or signal.get("candidate_contract") != "candidates.v1"
            or signal.get("contract") != "signal.v1" or signal.get("status") != "ok"
            or signal.get("eligible") is not True or not _symbol(signal.get("symbol"))
            or not _text(signal.get("event_id")) or not _text(signal.get("source"))):
        return False
    try:
        start = _time(signal["as_of"])
        return (_time(signal["published_at"]) <= _time(signal["collected_at"]) <=
                _time(signal["evidence_available_at"]) <= start <= _time(signal["available_at"])
                <= _time(now) < _time(signal["candidate_expires_at"])
                == start + _duration(signal["candidate_ttl_seconds"]))
    except _CLOCK_ERROR:
        return False


def _trade_current(trade, now):
    if not isinstance(trade, dict) or not _symbol(trade.get("symbol")):
        return False
    try:
        start = _time(trade["as_of"])
        end = start + _duration(trade["horizon_seconds"])
        return (start <= _time(trade["available_at"]) <= _time(now)
                < min(end, _time(trade["expires_at"])))
    except _CLOCK_ERROR:
        return False


def _aligned(signal, trade, now):
    try:
        if (not _text(signal["calibration_id"]) or _time(signal["as_of"]) != _time(trade["as_of"])
                or any(signal[k] != trade[k] for k in ("symbol", "horizon_seconds", "calibration_id"))):
            return False
        start = _time(signal["as_of"])
        end = start + _duration(signal["horizon_seconds"])
        expires = start + _duration(signal["ttl_seconds"])
        return (start == _time(signal["forecast_start"]) and end == _time(signal["forecast_end"])
                and expires == _time(signal["expires_at"]) and _time(now) < min(end, expires))
    except _CLOCK_ERROR:
        return False


def review(signal, proposal, trade, now, *, mode="sequential", weight=30, within_limits=True):
    """Pass or withhold the original proposal. A pass still requires downstream risk approval."""
    def decision(reason, passed=False, score=None):
        return dict(passed=passed, score=score, reason=reason)

    if within_limits is not True:
        return decision("주문 후 위험 한도 검사 미통과")
    if mode not in ("sequential", "weighted") or type(weight) is not int or not 0 <= weight <= 100:
        return decision("조율 설정 오류")
    if not isinstance(proposal, dict):
        return decision("매매 제안 누락")
    if proposal.get("intent") == "keep":
        return decision("매매 판단 유지 · 주문 없음")
    target = proposal.get("target_bps")
    if proposal.get("intent") != "target" or type(target) is not int or not 0 <= target <= 10000:
        return decision("유효한 목표 비중 제안 없음")
    if (not _trade_current(trade, now)
            or proposal.get("symbol", trade["symbol"]) != trade["symbol"]):
        return decision("매매 제안의 종목 또는 유효 시각 오류")
    if target == 0:
        return decision("보유분 축소 · 별도 위험 검사로 전달", True)
    if not eligible(signal, now) or signal["symbol"] != trade["symbol"]:
        return decision("후보 자격 없음 또는 만료")
    if mode == "sequential":
        return decision("후보 자격과 매매 제안 확인", True)
    if weight and not _aligned(signal, trade, now):
        return decision("방향 신호 만료 또는 기준 시각·예측 구간·보정 불일치")
    try:
        trading = _scaled(trade.get("score"))
        selection = _scaled(signal.get("score")) if weight else 0
    except (ValueError, DecimalException):
        return decision("방향 점수 오류")
    if trading <= 0:
        return decision("유효한 매수 방향 제안 필요")
    combined = weight * selection + (100 - weight) * trading
    passed = combined >= 100 * _THRESHOLD
    return decision("가중 기준 통과 · 위험 검사로 전달" if passed else "가중 기준 미달 · 신규 매수 보류",
                    passed, combined / (100 * _SCALE))


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    at = "2026-12-17T10:00:00+09:00"
    event = dict(symbol="005930", event_id="event-1", source="fixture", kind="news",
                 title="가상 사건", occurred=at, collected=at, available=at)
    config = dict(provider="openai", model="gpt-demo", version=1, prompt_id="sample-v1",
                  calibration_id="demo-v1", horizon_seconds=300, ttl_seconds=300,
                  candidate_ttl_seconds=600)
    signal = normalize(event, config, '{"eligible":true,"score":-0.8,"reason":"가상 사건"}', at)
    proposal = dict(intent="target", target_bps=1000)
    trade = dict(symbol=event["symbol"], as_of=at, horizon_seconds=300, calibration_id="demo-v1",
                 score=0.6, expires_at=signal["expires_at"], available_at=at)
    print(json.dumps({"signal": signal, "sequential": review(signal, proposal, trade, at),
                      "weighted": {w: review(signal, proposal, trade, at, mode="weighted", weight=w)
                                   for w in (30, 20)}}, ensure_ascii=False, allow_nan=False))
