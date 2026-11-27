# A 전체 기술 평가 인계 매트릭스 (B 와의 분담)

전제: 기술 목록·상태 근거는 `docs/A_ALL_TECHNOLOGY_INVENTORY.md`(상태 1~5 분류 동일). 개발은 A, 성능 검증은 A/B 분담. **신규 API 평가·임베딩 없음**(이 문서는 계획). 이미 같은 조건으로 끝난 실험은 재실행하지 않는다.
공식 평가와 내부 평가는 집계 기준이 다르다(공식: 독립 2회·문항별 최저점·토큰 가감점·Evidence 분모 변경, 내부: 의미 채점 대리). 아래 어떤 점수도 공식 점수가 아니다.

## 1. A 와 B 의 조건 차이 — 직접 비교 금지

| 항목 | A | B |
|---|---|---|
| 생성 구성 | #129 v13 계열(+ v16 옵션 실험) | #129 v13 + B 의 P1 3종(완전성 지침·판정 완화·근거 순서 조정) |
| 채점기 | `exp_day5/llm_grade.py`: 필수 사실별 1/0.5/0, gpt-6-luna(생성과 같은 모델), Evidence=쪽 AND | B judge(LLM), 근거 채점은 브로슈어 본문 6,000자까지 |
| Evidence | 쪽 AND(변환 후 API 기준 병기) | 인용 청크 본문에 핵심 사실 포함 비율(AF 계열 시기) 또는 쪽 기반(Day-5) — 문서별 확인 필요 |
| 평가셋 | MAX30·C(8)·B(14)·DEV30 | day5_dev_v3·DEV30·dev112·MIX 계열 |
| 반복 | 1~2회 | 2회(문항별 최저) |
→ 각자 **같은 조건의 기준선 대비 차이**로만 말한다(예: A "BASE→F2 +6.8", B "자기 기준선→B 구성+옵션 +x"). A 숫자를 B 기준선에 대입하지 않는다.

## 2. 이미 완료 — 재사용·재실행 금지

| 완료 항목 | 담당·위치 | 재실행 금지 사유 |
|---|---|---|
| D0~D3 검색 비교(DEV30·dev112·MAX30, 토큰 0) | B, PR #133 코멘트(11/27 02:36) | 동일 조건, 결과 재사용 |
| D1·D2 after3 생성 2회(B P1 구성, 브로슈어 30·DEV30) | B, PR #133 코멘트(11/27 03:51) | 동일 조건. 독립 재현이 필요한 경우만 6절 G3 로 별도 표기 |
| AF-ULT-ACC/BAL/LITE·C0/C1/C2·R 계열 DEV40(A 1회·B 1회) | A `af_grade/summary.json`, B PR #123/#125 코멘트 | 성공/실패 확정, AF-07d 스택 기록 |
| S2·B2+X5·Compact Meta·초안 검증·lean v15/v16(D1 위) | A, PR #134 `DAY5_FINAL_INTEGRATION.md` | 실패(S0 유지 권고) |
| v14_b2, X2·X3·X5·X6·X9, ACE-1/2, PR #88 규칙 | A | 실측 실패·이득 없음 |
| A 의 MAX30·C·DEV30 단계별(BASE→attach→REASON→F1/F2, lean, v16, dedupe) | A, `DAY5_SUFFICIENCY_ROOT_CAUSE.md` 12절 | 동일 조건 완료 |
| ESG checklist/repair(3세트), 원인 규명·Oracle·단계별 손실 | A, 보고서 1~11절 | 보류·보존 |
| LITE 오프라인 복원(F12 확신 0/30) | A, 12.5절 | 로컬 실패 — 데이터 이식 수정 전 API 금지 |

## 3. 게이트 정의

| 게이트 | 내용 | API | 통과 기준(필수 근거 손실이 있으면 탈락, 단일 지표로 탈락 금지) |
|---|---|---|---|
| G0 | `handoff_eval check`·`pytest tests exp_day5`·SHA·설정 동일성 | 0 | 전부 OK |
| G1 | 기존 trace·기록 재사용 로컬 평가: 검색 지표, 필수 근거 확보율(`suff_funnel`), 모델·수치·단위·조건·각주 관계 보존과 컨텍스트 압축 전후 손실(`lite_offline`·dedupe), 결정론 추론 적용 범위·판단 확인(`reason_coverage --list`, 단위 시험), 인용 계약(`api_replay` 불변식 위반 0), 추정 토큰 | 0 | 사실 행(table_row) 탈락 0, 불변식 위반 0, 필수 사실 확보율이 기준선 이상, 판단 오류 사례 0(눈으로 확인) |
| G2 | 소규모 실제 평가(보류 `c` 8문항 → 필요 시 `max30` → `dev30`) 또는 기존 실측 재사용 | 소량 | 기준선 대비 Answer·Evidence 개선 또는 같은 정확도에서 토큰 절감, 부당 거부·거짓 답변 증가 없음 |
| G3 | 유력 후보 전체 평가 1회 | 중간 | G2 개선 재현 + DEV30 회귀 없음 |
| G4 | 최종 독립 2회 + 문항별 최저점 + 회귀 | 전체 | 최저점·안정성·토큰을 종합 판단(90점·10만 토큰은 개선 지표이지 절대 조건 아님) |

## 4. 후보별 배정 (시작 게이트·담당·재사용)

| ID(인벤토리) | 상태 | 시작 게이트 | B 인계 범위 | A 담당 | 재사용 / 사유 |
|---|---|---|---|---|---|
| D-7 D1 데이터 | 1 | G4(이미 B 2회) | 반영 판단용 dev112·MIX 회귀 1회만(B 권고) | — | B 2회 결과 재사용 |
| D-8 D2 after3 | 2 | G1 → G3 | `src/` 이전 후 dev112·MIX 회귀(B 가 확인한 dev112 2문항 밀림 포함) | `relation_retrieval` src 이전·모델·속성 일치 조건 | B 생성 2회 재사용 |
| G-4 attach + companion | 1 | G1 | **B 가 보관 중인 D1/D2 after3 실행 기록(`records.jsonl` 형식이면)에 `api_replay` 적용(API 0)** 으로 Evidence 이득 확인 → G2 소량 | 서버 연결 점검 | A 74문항·API 변환 검증 재사용 |
| G-7 결정론 추론 | 2 | G1 | B 평가셋(dev112·MIX)에서 `reason_coverage --list` 로 적용 범위·판단 눈 검수(API 0) → G2 `c` 8문항 | 적용 범위 확대(속성 별칭·단위 변환) | A MAX30(2)·C(2) 재사용 |
| G-9 v16 프롬프트+다음 조각 2 | 2 | G2 | B P1 구성 위에서 같은 효과가 나는지(`c`→`max30`) | — | A 1회 결과는 A 구성 한정 |
| G-10 F1/F2 | 2 | G2(`c`) → G3 | 5절 B 구성 레이어링 후 최종 후보 1~2개 | 구성 요소 분리(F3) | A MAX30(2)·C(2)·DEV30(1) 재사용 |
| G-11 F4(F2 + strict_match + selector) | 2 | G1 통과 → G2 | `HANDOFF_F4` 를 `c` → `max30` → `dev30` 순으로(코드는 브랜치 `exp/A-day5-safe-match`). selector 3종 개별 효과 분리가 필요하면 설정만 바꿔 끄기 | 선택 기능 효과 분리, 의미 보존 점검 | A 1회(MAX30 87.6·DEV30 92.5·C 100.0)와 G1 PASS 재사용 |
| G-8 겹친 줄 제거 | 4 | G2 `c` | `HANDOFF_F3`(F2−dedupe) vs F2, 8문항 1회 | text 청크 한정 규칙 재설계 | A 1회 음(−) 결과 재사용 |
| S-3 LITE(F12) 현 스택 이식 | 3 | G1 | **수정 전 API 금지**. A 가 F12 확신 판정을 AF 원자 대신 facts 로 교체한 뒤 G1 | LiteRel(facts 기반 protected) | `lite_offline` 결과 재사용 |
| S-4 F14·S-5 FST·S-9 RW0·G-6 subq·X4·X8·ACE-3/4/5 | 5 | 보류 | 오늘 범위 아님. 필요 시 G1 부터 | 우선순위 낮음(개발 계획 3절) | — |
| S-1/S-2 F08~F11, S-6 AF-ULT, S-7 C0/C1/C2, S-8 R 계열 | 1/4 | 없음 | 재평가 불필요(AF-07d 스택, 데이터 불일치). 리랭커 교체 시 F12·F11 순위 의존만 재측정 | — | 결과 보존 |
| S-10 S2·B2+X5·Compact Meta·lean 전체·v14_b2·X2/3/5/6/9·ACE-1/2·PR#88·G-5 checklist/repair | 4 | 없음 | **실행 금지** | — | 실패·이득 없음 확정 |

## 5. B 가 실제로 추가 검증할 후보와 순서 (로컬 우선)

1. **G0**: `python -m exp_day5.handoff_eval check`, `pytest tests exp_day5` (API 0).
2. **G1-a (API 0, 재사용)**: B 가 보관한 D1·D2 after3 실행 기록(`records.jsonl` 형식일 때)에 `python -m exp_day5.api_replay --attach`/동반 근거 변환 적용 → **API 변환 후 Evidence 개선 확인**(attach 이득이 B 구성에서도 나는지). 불변식 위반 0 확인.
3. **G1-b (API 0)**: B 평가셋(dev112·MIX·day5_dev_v3)에서 `reason_coverage --list` → 결정론 추론이 적용되는 문항·판단 내용 검수(미기재를 FALSE 로 단정하는 사례, 측정 조건이 다른 값 비교 사례 확인). 적용률·fallback 사유 기록.
4. **G1-c (API 0)**: `suff_funnel`·`lite_offline` 로 B 구성의 필수 근거 확보율·dedupe 정보 손실 확인.
5. **G2-a**: **B 구성(P1 3종 + D2 after3) + 옵션 레이어**(`optimization.reasoning`, `footnote_attach`, `api.companion_footnotes`)를 보류 `c`(8문항) 1회로 비교. HANDOFF 설정은 A 의 v13 구성용이므로 B 는 자기 설정의 `extends` 에 위 옵션 블록만 붙인다.
6. **G2-b**: `HANDOFF_F2` vs `HANDOFF_F3`(dedupe 분리) vs BASE, `c` 1회 — dedupe 이득 판정.
7. **G3**: G2-a/b 에서 BASE 대비 개선이 확인된 구성 1~2개만 `max30` 전체 1회 + `dev30` 회귀.
8. **G4**: 최종 후보만 독립 2회(문항별 최저점·P95). 결과는 `handoff_result.json` 형식으로 반환.

## 6. 독립 재현이 필요한 경우(명시)
- F2 의 효과가 A 환경(gpt-6-luna 자기 채점, v13 프롬프트)에 종속되지 않았는지: G2-a 가 해당.
- D2 after3 의 `exp_day5` 의존 제거 후 동치성: A 가 이전하고 G1 에서 검색 결과 동일성 확인.
- 신규 리랭커(성호) 결합: 준비되면 G1(검색 순위·F12 확신)부터. 특정 점수 범위에 의존하지 않도록 구현했다.

## 7. 인계 산출물 위치
`docs/DAY5_SUFFICIENCY_HANDOFF_B.md`(명령·SHA·반환 형식), `docs/DAY5_SUFFICIENCY_HANDOFF_SHA256.txt`, `configs/experiments/HANDOFF_{base,reason,F1,F2,F3}.yaml`, `exp_day5/handoff_eval.py`, 데이터 패키지 `C:\dev\brag-a-day5-prtr\.cache\day5\handoff\BROTHER_RAG_DAY5_PRTR_TEAM_DATA.zip`(SHA `d74f8bc6…`, 재생성·중복 압축 안 함).
