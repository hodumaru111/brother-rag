# A 담당 현황 · 검수 요청 · 의존 관계 (PM 기록)

> 기준일 2026-11-22 (저장소·GitHub 직접 확인). 상태 표기: DONE 완료·검증 / PARTIAL 일부 / TODO A 단독 가능 / BLOCKED B·C·외부 필요 / NOT VERIFIED 증거 부족.
> "DONE(문서)" 는 문서만 작성했다는 뜻이며 구현·실행 검증과 다르다.
> 추적 Issue: #31 (STEP 6 문서 작업). 기존 Issue 는 닫거나 담당자를 바꾸지 않았다.

## 1. A 업무 현황

| 업무 | 상태 | 근거·남은 일 |
|---|---|---|
| PDF 해시·버전·출처 (manifest) | DONE (PR #24 머지 대기) | 해시·쪽수·URL(`HEAD` 200, 크기 일치) 확인. `collected_at` 은 파일 생성 시각(실제 다운로드 시각 미확인) |
| v0 페이지 청크 + section | DONE (PR #24·#29 머지 대기) | 재생성 해시 일치(`docs/DATA_HANDOFF.md`). 모델 태깅은 v1 |
| 팀 DEV 평가셋 30문항 | PARTIAL (PR #26·#30 머지 대기) | 값은 원문 대조했으나 **교차 검수 승인 0건**, holdout 없음 |
| FAQ 가용성 기록·정합성 | PARTIAL | manifest `faq`·BRIEF 를 맞춤(이 브랜치). 이용 조건 미확인 → 항목별 목록은 미작성, 수집은 BLOCKED |
| 평가·채점 기준서 | DONE(문서, A 초안) | `docs/EVALUATION_GUIDE.md`. B·C 합의 전 |
| Memory 다턴 평가 | 시나리오 DONE(문서), 실행 BLOCKED | `eval/memory/scenarios.jsonl` 12개, C `/chat` 필요 |
| 데이터 재현·인수인계 문서 | DONE(문서) | `docs/DATA_HANDOFF.md`. `make ingest` 실패·#24/#29 선행 의존 |
| DEV/holdout 운영 규칙 | DONE(문서, 제안) | `docs/EVAL_OPERATIONS.md`. holdout 문항 자체는 TODO |
| 평가셋 교차 검수 | BLOCKED | B/C 의 원문 대조 필요(§2) |
| v1 모델 태깅·표 행 청킹·평가셋 40~60문항·검증기 보강·`make ingest` 수정 | 이번 범위 밖 | 이전 STEP 과제. 미구현 상태가 위 문서에 미치는 영향은 §4 |
| `dev_public.jsonl` | BLOCKED | 교수자 공개 10문항 파일을 아직 구하지 못함 (`eval/` 에 없음) |
| 채점 실행(`grades.jsonl`)·검색 실패 분류 | BLOCKED | C 의 `runs/<id>/records.jsonl`·B 의 검색기 필요 |
| 최종 clean clone 재현 | NOT VERIFIED | 프리즈 후 단계, 실행하지 않음 |

## 2. B/C 검수 요청 목록

| 대상 | 요청 대상 | 내용 | 현재 |
|---|---|---|---|
| PR #26 (T-001~T-010) | B | T-005·T-006 레이저 사양표 모델별 값, `page_start` 기준 Hit | 승인 없음 |
| | C | T-007~T-010 근거 문구·거부 판단, 보류 T-004 포함 여부 | 승인 없음 |
| PR #30 (T-011~T-031) | B | 레이저 문항 T-011~013·016~018·021·022·024 | 승인 없음 |
| | C | 잉크젯 T-014·015·019·020·023·025~027·029, 레이저 T-028, no_evidence T-030·031 | 승인 없음 |
| 감사에서 제기된 문항 이슈 (미확정, 검수자가 원문으로 확인 필요) | B/C | T-021 key_fact 3 의 각주 위치, T-023 다용도 용지함 각주 3, 대체 근거 페이지(T-007·T-009·T-019·T-029), 사양표 연속 행 | 아직 요청하지 않음 |
| PR #24 | B | v0 `Chunk` 형식, 짧은 페이지 노이즈 | 코멘트 없음 |
| | C | CI `ingest` extra 추가, `ChunkStore` 전제 | 코멘트 없음 |
| PR #29 | B | `section`·`section_path` 활용, 비대상 모델 전용 페이지 처리 | 코멘트 없음 |
| | C | `evidence` 의 `title`·`section` 연결, `verify_handoff.py` | 코멘트 없음 |
| PR #20 | B | 동의 코멘트 있음(승인 아님) | 공식 승인 없음 |
| | C | 3건 수정 요청 → A 반영 완료, **C 재확인 대기** | |
| 이 브랜치의 문서 | B·C | 채점 AND 판정·상한 0.5(`EVALUATION_GUIDE` §3), holdout 관리 방식(`EVAL_OPERATIONS` §3), Memory 시나리오·미정 규칙(`MEMORY_EVAL` §7) | 올리기 전 |

## 3. 열린 PR 의존 관계와 병합 전 확인

```
main ─ #20 (문서, 독립)
main ─ #24 ─ #29     (#29 는 #24 위에 쌓임)
main ─ #26 ─ #30     (#30 은 #26 위에 쌓임)
main ─ #22 (C, generate, A 와 무관)
```
- 5개 PR 모두 2026-11-22 현재 OPEN, CI `check` 성공, 리뷰 승인 0건.
- squash merge 이므로 #24 머지 후 #29 브랜치를 그대로 병합하면 충돌한다 (`pipeline.py`·`test_ingest.py`, scratch 클론에서 재현). **#29 는 `main` 최신에서 새 브랜치를 만들어 커밋 `1aa082d` 를 cherry-pick** 하면 충돌이 없다 (재현 확인). #26/#30 도 같은 방식이다 (#30 은 줄 추가뿐이며 cherry-pick 충돌 없음). force push 는 규칙상 금지이므로 새 PR 로 올린다.
- 이 브랜치(`docs/a-step6-eval-ops-memory`)는 `origin/main`(`aeb8bfa`) 에서 분기했고 #24 의 manifest 변경 위에 충돌 없이 적용됨을 확인했다 (`data/manifest.json`·`docs/BRIEF.md`). 새 문서 4개와 `eval/memory/` 는 신규 파일이라 충돌이 없다.
- 병합 전 확인: ① 각 PR 의 B/C 승인 ② `docs/DATA_HANDOFF.md` 는 #24·#29 머지 뒤에 병합하는 것이 자연스럽다 (명령이 그 코드를 전제) ③ `eval/` 와 `docs/` 의 상호 참조 경로(`docs/EVALUATION_GUIDE.md` 등)가 존재하는지.

## 4. 이전 STEP 미완료가 이번 산출물에 주는 영향
| 미완료 | 영향받는 문서 | 기록 위치 |
|---|---|---|
| 모델 태깅(H1) | 모든 청크 `document` 태깅 → Memory 의 모델 필터 시나리오를 검색 단계에서 검증할 수 없고, 채점 오류 유형 E3 가 이미 존재할 수 있음 | `DATA_HANDOFF` §4 |
| 평가셋 확장(H2) | 모델명 없음·범위 밖 모델 문항이 없어 `EVALUATION_GUIDE` §4 두 줄이 측정되지 않음 | `EVALUATION_GUIDE` §8 |
| `--config` (H3) | 문서화된 `make ingest` 실패 | `DATA_HANDOFF` §1 |
| 검증기 보강(M6) | `verify_handoff` 통과가 품질 보증이 아님 | `DATA_HANDOFF` §5 |
| 표·각주(M1) | 채점 §3.2 의 연속 행 규칙 필요 | `EVALUATION_GUIDE` §3.2 |

## 5. 팀 합의가 필요한 기술적 결정 (모두 미결, `docs/DECISIONS.md` 에는 기록하지 않음)
1. 채점 Evidence 판정: gold 페이지 AND + 오인용 상한 0.5, 대체 페이지 인정 방식, 재채점 표본 20%.
2. holdout: Git 밖 보관 vs 커밋, 규모, 작성 시점.
3. `Grade.note` 문자열 규약 vs schema-change(`err`·`alt_page` 필드).
4. Memory: `/chat` 스키마, 다중 모델 이어받기, 이전 답변 주입 방식, 모델 없는 첫 턴 기대 동작.
5. 복합 질문의 필요 근거 판정(AND)을 공식 지표로 올릴지(`metrics.py` 변경 절차) 아니면 보조 지표로 둘지.
6. FAQ 수집 착수 여부: 이용 조건 확인 후 팀 승인(`DECISIONS` 확장성 원칙 1). 현재 미사용.
7. 이미 열려 있는 설계 이슈 #13(스키마 일반화)과의 관계 — 이번 작업은 스키마를 건드리지 않음.

## 6. 외부 접근 문제
- FAQ: 이용 조건을 확인하지 못했다. 한국어 FAQ 상단 페이지는 HTTP 200 이지만 접근 가능 ≠ 자동 수집 허용이다. 제한 경로·우회 시도 없음 (`data/manifest.json` `faq.note`).
- `dev_public.jsonl`: 입수 경로 미확인.
- 원격 PDF 본문 해시 재검증: 내려받지 않았다(`HEAD` 만).

## 7. 후속 우선순위 (A 기준)
1. B/C 에게 #24→#20→#26 순서 검수 요청, T-021·T-023 등 §2 의 감사 이슈를 명시해 전달.
2. 이 브랜치 문서 PR 로 팀 합의 항목(§5) 확정 → `docs/DECISIONS.md` 기록.
3. holdout 문항 작성(A 단독, Git 밖), 40~60문항 확장과 함께.
4. C 의 `/chat` 확정 후 Memory 실행 스크립트(C 리뷰).
5. FAQ 이용 조건 확인·팀 승인 후 항목별 가용성 목록(본문 없이 ID·제목·게시일·URL·적용 모델).
6. 이전 STEP 과제(태깅·표 청킹·검증기·`--config`)는 별도 이슈로 진행.
