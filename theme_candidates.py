"""Evidence-labelled, offline candidate proposals. Neither a live search nor a buy signal."""

# A small reproducible fixture for the theme editor, not a current investment universe.
EXAMPLES = {
    "양자컴퓨터": (("양자컴퓨팅", "US:IONQ US:RGTI US:QBTS US:QUBT"),
                ("인접 분야인 양자통신·보안", "KR:017670 KR:030200")),
    "첨단기술": (("양자컴퓨팅·AI", "US:IONQ US:NVDA KR:005930 KR:000660"),),
    "반도체": (("메모리·장비", "KR:005930 KR:000660 KR:042700"),
             ("반도체 설계·제조", "US:NVDA US:AMD US:INTC")),
    "AI 반도체": (("메모리·연산", "KR:005930 KR:000660 US:NVDA US:AMD"),),
    "인공지능": (("연산·서비스", "KR:035420 KR:035720 US:NVDA US:MSFT US:GOOGL"),),
    "로봇": (("로봇·자동화", "KR:277810 KR:454910 US:ISRG"),),
    "배터리": (("전지·소재", "KR:373220 KR:006400 US:ALB"),),
}


def propose(topic, market, include, exclude, names, known_at):
    """Use only exact local names. Manual exclusion has precedence over every seed source."""
    if market not in ("KR", "US", "both"):
        raise ValueError("국내, 미국 또는 두 시장을 선택하세요.")
    proposals = {}
    held = []
    for evidence, codes in EXAMPLES.get(topic, ()):
        for key in codes.split():
            if market == "both" or key.startswith(market + ":"):
                proposals[key] = "로컬 예시 분류 · " + evidence
    for key in include:
        proposals[key] = "사용자가 직접 지정"
    members = []
    for key, reason in proposals.items():
        if key in exclude:
            continue
        if market != "both" and not key.startswith(market + ":"):
            held.append(dict(symbol=key, reason="선택한 시장에 속하지 않음"))
        elif key not in names or not names[key]:
            held.append(dict(symbol=key, reason="로컬 종목표에서 확인할 수 없음"))
        elif not reason:
            held.append(dict(symbol=key, reason="선정 근거가 없음"))
        else:
            members.append(dict(symbol=key, name=names[key], reason=reason, known_at=known_at,
                                manual=key in include))
    return members, held
