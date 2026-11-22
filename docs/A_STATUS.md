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
| PR #26 (T-001~T-010) | B | T-005·T-006 레이저 사양표 모델별 값, `page_start` 기준 Hit | 승인 없음, B 코멘트 없음 |
| | C | T-007~T-010 근거 문구·거부 판단, 보류 T-004 포함 여부 | C 의견 코멘트 있음(07:17Z, **PDF 원문 대조는 하지 못함**), 승인 아님. A 답변 완료 (08:30Z) |
| PR #30 (T-011~T-031) | B | 레이저 문항 T-011~013·016~018·021·022·024 | 승인 없음, B 코멘트 없음 |
| | C | 잉크젯 T-014·015·019·020·023·025~027·029, 레이저 T-028, no_evidence T-030·031 | #26 과 공통 의견(원문 대조 대기), 승인 아님 |
| 감사에서 제기된 문항 이슈 (미확정, 검수자가 원문으로 확인 필요) | B/C | T-021 key_fact 3 의 각주 위치, T-023 다용도 용지함 각주 3, 대체 근거 페이지(T-007·T-009·T-019·T-029), 사양표 연속 행 | 아직 요청하지 않음 |
| PR #24 | B | v0 `Chunk` 형식, 짧은 페이지 노이즈 | B 코멘트 없음 |
| | C | CI `ingest` extra 추가, `ChunkStore` 전제 | **C 범위 승인 의견**(코멘트, GitHub 승인 아님). CI 설치 줄은 #22 와 겹쳐 나중에 머지되는 쪽에서 C 가 합침. 레이저 24개 절 목록 요청 → `docs/OUT_OF_SCOPE_SECTIONS.md` (1차, 검수 전) |
| PR #29 | B | `section`·`section_path` 활용, 비대상 모델 전용 페이지 처리 | B 코멘트 없음 |
| | C | `evidence` 의 `title`·`section` 연결, `verify_handoff.py` | **C 범위 승인 의견**. 요청: `chunk_id` 문서·페이지 = `document_id`·`page_start` 검사 추가(→ M6, 미구현), 병합은 cherry-pick 새 PR (force push 금지, A 동의 완료) |
| PR #20 | B | 동의 코멘트 있음(승인 아님) | 공식 승인 없음 |
| | C | 3건 수정 요청 → A 반영 완료, **C 재확인 대기** | |
| 이 브랜치의 문서 | B·C | 채점 AND 판정·상한 0.5(`EVALUATION_GUIDE` §3), holdout 관리 방식(`EVAL_OPERATIONS` §3), Memory 시나리오·미정 규칙(`MEMORY_EVAL` §7) | 올리기 전 |

## 3. 열린 PR 의존 관계와 병합 전 확인

### 3.0 2026-11-22 오후 최신 상태 (아래 §3.1 이후는 오전 기준 기록이며 일부는 이미 지난 상태다)
- **병합됨 (모두 C 가 squash 병합)**: #20, #22, #24, #29(C 의 검증 보강 `c8f566d` 포함), #32, #33, #35, #38. `main` 은 `a4ca7dd`. GitHub 리뷰 상태(2026-11-22 확인): **#32 만 B 의 정식 APPROVED**이고, #24 는 C 의 COMMENTED, #22 는 A 의 COMMENTED, #20·#29·#33·#35·#38 은 리뷰 기록이 없다. 즉 정식 Approve 없이 병합된 PR 이 대부분이다.
- **A 의 열린 PR**: #26(9문항, base main), #30(30문항, base #26 브랜치), #34(이 PR, Draft). **세 PR 모두 GitHub 승인 0건**이라 병합하지 않았다.
- **새로 만든 독립 PR (최신 `main` 위, 선행 변경 혼입 없음)**: #41(H3, `--config`, Issue #36), #42(M6, 검증기 보강, Issue #37). 둘 다 리뷰·승인 대기. 두 PR 은 파일이 겹치지 않는다.
- **#42 의 특이사항**: #29 병합 전 C 가 `verify_handoff.py` 에 같은 방향의 검사(`c8f566d`)를 먼저 넣어서 충돌했고, C 의 로직·오류 문구·테스트를 유지하면서 남은 사각지대만 더하도록 통합했다.
- **병합 차단 사유**: #26 — 승인 0건, C 의 "[필수 확인] T-010" 미확정, C 의 PDF 원문 대조 미완료. #30 — #26 선행, T-021 각주 귀속 문제 미해결(`docs/EVAL_REVIEW_FOLLOWUP.md`), 승인 0건. #34 — 승인 0건, B 의 "[필수 협의]"(`docs/MEMORY_EVAL.md` §7.1 항목 8) 미해결.

### 3.1 오전 기준 기록 (참고)
```
main ─ #20 (문서, 독립)
main ─ #24 ─ #29     (#29 는 #24 위에 쌓임)
main ─ #26 ─ #30     (#30 은 #26 위에 쌓임)
main ─ #22 ─ #32     (C: #32 는 #22 위에 쌓임, A 와는 `ChunkStore`·지표 분류로만 연결)
main ─ #33 (C, docs/API·BRIEF·DECISIONS: 공식 평가 모델·순위 공지 반영)
main ─ #34 (A, 이 문서, Draft)
```
- A 의 5개 PR(#20·#24·#26·#29·#30)은 2026-11-22 현재 OPEN, CI `check` 성공, GitHub 승인 0건 (C 의견 코멘트는 있으나 승인이 아님).
- #33 은 `docs/BRIEF.md`·`docs/DECISIONS.md` 를 수정한다. #34 의 `docs/BRIEF.md` 변경과는 줄 위치가 겹치지 않아 충돌하지 않음을 확인했다 (`DECISIONS.md` 는 #34 가 건드리지 않음). #32 는 `docs/API.md`·`src/brag/app/`·`generate/`·`pipeline.py`·`tests/` 를 바꿔 #34 와 겹치지 않는다. 참고로 #32 와 #33 이 모두 `docs/API.md` 를, #22 와 #24 가 모두 `.github/workflows/ci.yml` 설치 줄을 바꾼다 (C 가 병합 순서에 맞춰 조정하겠다고 답함, A 소유 아님).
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
8. 대상+범위 밖 모델 혼합 질문 정책 ((A) 대상만 답·범위 밖 안내 / (B) 전체 거부) — C 제안·A 선호, 합의 대기 (PR #32).
9. T-010 부분 답변 허용 여부 (A: 거부 유지 제안).
10. 공식 순위 용어(Abstention Accuracy·False Answer Rate)와 `metrics.py` 지표의 대응, `docs/BRIEF.md` §9 용어 통일 — 공지 원문 확인 필요.
11. 보고서용 다른 생성 모델·로컬 임베딩·로컬 리랭커 허용 여부 — 운영진 확인 (PR #33), 확인 전 비공식 모델 실행 결과를 보고서 수치로 쓰지 않음.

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

## 8. 리뷰 후속 반영 현황 (2026-11-22 2차 정리, 이미 PR 에 달린 A 답변은 반복하지 않음)

| 리뷰 항목 | 분류 | 처리 | 위치 |
|---|---|---|---|
| #26 T-010 거부 기준 | A 문서화 + C 합의 | 기대 동작=거부, 부분 답변은 0점 규칙 기록. 평가셋 변경 없음 | `EVALUATION_GUIDE` §4, `EVAL_REVIEW_FOLLOWUP` §1 |
| #26 T-026 적용 모델 | PDF 재검증 | **확인됨**: p379 소제목에 DCP-T730DW 명시, 특수 청소 절차는 같은 절 `참고` 상자. 검수 승인은 아님 | `EVAL_REVIEW_FOLLOWUP` §2 |
| #26 T-004 긍정형 | 평가셋 보완(별도 PR) | 근거 확인(p462·p433), 후보 문항만 기록, 새 qid. `eval/` 변경 없음 | `EVAL_REVIEW_FOLLOWUP` §3 |
| #26 T-030·T-031 | PDF 재검증 | 키워드 확장 후 0건. 의미적 부재·"드라이버 설치" 절 OS 언급은 NOT VERIFIED | `EVAL_REVIEW_FOLLOWUP` §4 |
| #24 레이저 24개 절 | 기존 STEP(H1 연결) + A 독립 | 24개 절 = 37쪽(8개 루트)로 단위 정리, 근거 목록 1차 작성(교차 검수 전). 제외·태깅은 미구현 | `OUT_OF_SCOPE_SECTIONS` |
| #24 CI 설치 줄 겹침 | C 조정 | C 가 병합 시 합침. A 조치 없음 | — |
| #29 `chunk_id`↔`page_start` 검사, 부분집합 허용, 누락 검사 | 기존 STEP(M6) | **구현하지 않음.** `ChunkStore`(#32)가 앞 항목 일부를 이미 검사함을 실데이터로 확인(`DATA_HANDOFF` §4), 누락·빈 파일은 아무도 검사하지 않음 | `DATA_HANDOFF` §4·§5 |
| #29 cherry-pick 병합 | 기존 합의 | 변경 없음 | §3 |
| #32 `ChunkStore` 시작 검사 | A 검증 | 실제 1,099개 통과, 결함 주입 결과 기록 | `DATA_HANDOFF` §4 |
| #32 `store_mismatch`·`out_of_scope` 지표 분류 | A 문서화 | 채점 기준서에 분류 반영 | `EVALUATION_GUIDE` §4·§5 |
| #32 혼합 질문·모델명 없음 정책 | B/C 합의 필요 | 확정된 규칙으로 쓰지 않고 잠정으로 표기 | `EVALUATION_GUIDE` §4 |
| #32 단계별 Hit@5 | B/C 합의 필요 | 최종 단계만 기록돼 단계 비교 불가로 명시 | `EVALUATION_GUIDE` §6 |
| #33 공식 순위·모델 | A 문서 정합 | 순위 지표 vs 내부 지표(Hit@5·토큰·비용) 구분, 실행 조건 기록. **공지 원문 미확인**, 지표 용어 대응은 NOT VERIFIED | `EVALUATION_GUIDE` §1.1, `EVAL_OPERATIONS` §7.1 |

### 새 PR 이 A 업무에 주는 영향
- **#32**: 범위 밖 모델 질문은 이제 검색 전 거부(`out_of_scope`)이고 데이터 문제는 서버 시작 시 멈춘다. 평가셋에 범위 밖·모델명 없음·혼합 문항이 없어 이 경로들이 측정되지 않는다 (평가셋 확장 STEP). 청크는 `ChunkStore` 검사를 통과하므로 A→C 전달 형식은 호환된다.
- **#33**: 평가 실행 모델이 고정돼 팀 평가셋 실행도 같은 설정이어야 한다. 보고서용 모델 비교·로컬 임베딩·로컬 리랭커는 운영진 확인 전 미정이라 `docs/EXPERIMENTS.md` 계획(B 소유)과 충돌 가능. 순위 지표 용어가 `docs/BRIEF.md` §9 와 다르다.
- **#22**: A 와 직접 연결 없음. `Chunk.section` 이 프롬프트 근거 머리말에 쓰인다 (#29 의존).

### 새 Issue 제안 (생성하지 않음, 중복 확인함: #27·#28 은 각각 section·30문항 작업)
| 제안 제목 | 내용 | 선행 |
|---|---|---|
| [A] v1: 비대상 모델 전용 절 검수·제외 및 `관련 모델:` 기반 태깅 | `OUT_OF_SCOPE_SECTIONS` 검수 → B·C 합의 → 구현 (H1) | #24·#29 머지 |
| [A] 인수인계 검증기 보강 (누락·빈 파일·ID↔페이지·부분집합) | M6, `ChunkStore` 와 검사 항목 중복 정리 | #29 머지 |
| [A] 평가셋 보완: 긍정형 LAN 문항·거부 기준 반영·모델 없음/범위 밖/혼합 문항 | `EVAL_REVIEW_FOLLOWUP` §3·H2 | #26·#30 머지, 혼합 정책 합의 |
