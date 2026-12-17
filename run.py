"""Standalone and in-process entry point for the offline selection demo."""
import json
import sys

if __package__:
    from .demo import Recipe, sample_timeline
else:
    from demo import Recipe, sample_timeline


def demo() -> dict:
    result = sample_timeline(Recipe("selection", 1, "openai", "gpt-demo", "signal.v1", 300))
    signal = result["signal"]
    score = "판단 보류" if signal["score"] is None else format(signal["score"], "+.1f")
    return {"summary": f"모의 후보 {signal['symbol']} · 방향 점수 {score} · 5분 후 점수 만료",
            "result": result}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(demo(), ensure_ascii=False, indent=2, allow_nan=False))
