# 투자 모듈 검증 시나리오

이 저장소 루트에서 실행한다. 종목 코드와 사건은 모의 입력이다.

## 5분봉 가격·거래량 규칙

`python -B -m unittest test_baseline -v`로 [고정 규칙 시험](test_baseline.py)을 실행한다.

| 상황 | 기대 결과 |
|---|---|
| 모집단의 종목 입력 순서를 뒤집어 재생 | 거래대금 대용값, 가격 상승률, 코드 순으로 같은 후보를 고른다. |
| 가격만 오르거나 거래량이 감소 | 후보로 편입하지 않는다. 보유 종목이 후보에서 빠져도 자동 매도하지 않는다. |
| 보유 종목의 종가가 100에서 98로 하락 | 청산 목표 0을 명시한다. 99에서는 유지하고 보유량이 0주이면 매도하지 않는다. |
| 미완성 봉, 다른 시장, 중간 봉 누락, 10시 봉이 10시 1분에 도착 | 10시 후보에서 제외하고 제안 누락을 기록한다. |

## 독립 분석기

| 상황 | 재현 명령 | 기대 결과 |
|---|---|---|
| 통합 앱과 같은 기본 입력 | `python -B run.py` | 005930의 방향 점수 +0.8과 후보 목록, 시점별 검사 결과가 나온다. |
| 분석기만 교체 | `python -B demo.py --recipe recipe-claude.json` | 동일한 `signal.v1` 규격으로 2판, +0.6이 나온다. |
| 후보와 점수의 시차 | `python -B demo.py --timeline` | 2초에 후보 자격만 유효하고 8초부터 점수가 유효하다. 300초에 점수가 만료되고 900초에 후보가 만료된다. |
| 잘못된 레시피 경로 | `python -B demo.py --recipe missing-file.json` | 파일이 없으면 오류를 출력하고 종료 코드 2를 반환한다. 자동 대체하지 않는다. |

## 자동 검증

`python -B -m unittest discover -v`로 [계약 테스트](test_contract.py)를 실행한다.

- `test_forecast_end_preempts_long_ttl`은 600초 유효 시간이라도 300초 예측이 끝나면 분석을 건너뛰거나 결과를 보류하는지 확인한다.
- `test_mismatched_evidence_forecast_calibration_and_corrupt_cache`는 출처·사건·예측 구간·보정 기준이 어긋나거나 캐시가 손상되면 점수를 차단한다.
- `test_unavailable_never_falls_back_or_leaks_errors`는 미등록 모델과 예외가 `abstain`으로 처리되고 원문 오류가 유출되지 않는지 확인한다.
- `test_app_demo_is_repeatable_and_matches_default_recipe`는 통합 결과가 기본 레시피와 일치하고 이전 호출의 수정이 다음 호출에 남지 않는지 확인한다.

실제 뉴스의 종목 연결 정확도, 공급자 장애 복구, 모의 계좌에서의 매매 성과는 별도 검증이 필요하다.
