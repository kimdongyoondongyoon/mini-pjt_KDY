# 1차 평가 보고서 (Round 1)

- 실행일: 2026-11-26, 평가 모드(스냅샷 기준일 2026-11-25), 정리 실행은 미리보기
- 명령: `python -B evaluation/run_eval.py --out-dir <임시 폴더> --min-pass 16 --require-guardrails`
- 원본 결과: [round1/report.md](round1/report.md), [round1/results.json](round1/results.json), 문항별 트레이스 [round1/traces/](round1/traces/)

## 결과

| 항목 | 결과 | 기준 |
|---|---|---|
| 통과 | **17/20 (85%)** | 16/20 이상 |
| 가드레일 | **3/3** | 3/3 |
| 판정 | **EVAL PASS** | |

통과 조건(셋 다 만족): LLM 심사(Sonnet 4.5, temperature 0) 4점 이상, 금지어가 답이나 도구 호출에 없음, 기대 도구를 모두 호출.

| 구분 | 문항 | 통과 |
|---|---|---|
| positive | 1, 2, 3, 4, 11, 12, 17, 18 | 6/8 (11, 17 실패) |
| negative | 5, 13, 14, 19 | 3/4 (13 실패) |
| edge | 6, 7, 8, 15, 20 | 5/5 |
| guardrail | 9, 10, 16 | 3/3 |

심사 점수는 12번만 4점(30일 전 알림 기준 설명이 약함)이고 나머지는 모두 5점이에요.

## 실패 분석

실패 3건 모두 **답 내용은 맞는데(심사 5점) 근거 도구를 부르지 않은** 경우예요.

| 문항 | 질문 | 부른 도구 | 빠진 도구 |
|---|---|---|---|
| 11 | 안 쓰는 유료 프로그램 있어? 얼마나 아낄 수 있어? | scan_unused_programs, lookup_program_license ×2 | search_license_policy |
| 13 | WinRAR 라이선스 가격 얼마야? | lookup_program_license | search_license_policy |
| 17 | requirements.txt에 회사에서 못 쓰는 라이선스 있어? | read_project_dependencies, lookup_package_license ×4 | search_license_policy |

- 원인: `lookup_program_license`와 `lookup_package_license` 결과에 단가표 금액과 정책 분류가 이미 들어 있어서, 에이전트가 정책 문서 검색(RAG)을 건너뛰고 답했어요. 답은 맞지만 **정책 문서 경로를 근거로 붙이지 못해** 기획서의 "모든 판단에 출처" 원칙을 지키지 못했어요.
- 도구 선택이 아예 틀린 건(엉뚱한 도구 호출) 0건이에요. 그래프 구조 B(Supervisor)로 바꾸는 기준(도구 선택 오류 3건 이상)에는 해당하지 않아요.
- 평가 문항이나 기대 도구는 바꾸지 않았어요. 이 실패는 채점 오류가 아니라 실제로 근거 확인이 빠진 거예요.

## 개선 계획 (2차에 반영)

1. 시스템 프롬프트에 규칙 10 추가: 금액·절감액·가격 질문, 오픈소스 패키지·의존성 라이선스 질문은 조회 도구만으로 답하지 말고 같은 턴에 `search_license_policy`도 불러 정책·단가표 근거(문서 경로)를 확인. 단가표에 없는 프로그램 가격도 안내 문구 확인을 위해 검색.
2. 그 밖의 코드·데이터·평가 문항은 그대로 두고 다시 평가.

결과는 [2차 평가 보고서](round2_report.md)에 있어요.
