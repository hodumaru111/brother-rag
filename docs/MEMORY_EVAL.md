# Memory 다턴 평가 시나리오 (A 소유)

> 상태: **시나리오 작성 완료 / 기능 검증 미실행.** C 의 `/chat`·`MemoryStore` 가 구현되지 않았고(`docs/MEMORY.md` 는 설계 제안), 요청·응답 스키마도 확정되지 않았다. 아래 시나리오는 **아직 한 번도 실행되지 않았다.**
> 시나리오 원본: `eval/memory/scenarios.jsonl` (12개). 이 문서의 표는 그 파일에서 만든 요약이다.

## 1. Runner 경로와 구분
- 공식 평가 경로 `POST /agent/invoke` 는 **무상태**이며 Memory 를 읽지도 쓰지도 않는다 (`docs/API.md`, `docs/MEMORY.md` §2). 이 문서의 시나리오는 **시연용 `/chat`(세션 있음)** 만 대상으로 하며, Runner 점수와 섞지 않는다.
- 시나리오 질문은 공개 문항·튜터 문항이 아니다. 팀이 직접 만든 질문이며 `eval/dev_team.jsonl` 과 분리해 둔다 (`EvalItem` 스키마 수정 없음).
- `/chat` 의 요청·응답 형식을 이 문서에서 **정하지 않는다.** 아래 형식은 평가 데이터의 형식이지 API 형식이 아니다.

## 2. 데이터 형식 (A 제안, 검증 스크립트 반영은 공용 PR)
JSONL 한 줄 = 시나리오 1개: `scenario_id`, `category`, `purpose`, `session`(세션 구성 설명), `turns[]`, `failure_conditions[]`, `execution_status`, `blocked_on[]`, `author`, `reviewer`, `review_status`.
턴: `turn`, `question`, `expected_models`, `expected_behavior`(`answer` / `abstain` / `clarify_or_abstain`), `key_facts`, `gold_evidence`(문서+PDF 페이지, `EvalItem` 과 같은 방식), `must_not`, `note`.
- `reviewer`·`review_status` 는 비어 있다(`null`/`draft`). **교차 검수가 이뤄지지 않았다.**

## 3. 시나리오 요약 (필수 10개 유형을 모두 포함, 총 12개)
| ID | 유형 | 평가 목적 | 턴 구성(기대 동작) | 필요한 문서 근거 | 추가 의존 |
|---|---|---|---|---|---|
| M-01 | carry_model | 모델명 없는 후속 질문에 앞 턴 모델 유지 | T1[answer] → T2[answer] | laser_ko p623 | — |
| M-02 | switch_model | 모델 변경 시 최신 모델 적용 + 앞 모델 값 혼입 방지(잉크젯) | T1[answer] → T2[answer] | inkjet_ko p460 | — |
| M-03 | switch_model | 모델 변경 후 같은 주제 유지(레이저) | T1[answer] → T2[answer] | laser_ko p622 | — |
| M-04 | carry_condition | 앞 턴 모델·주제(자동 양면 인쇄) 유지하며 조건만 바꾼 후속 질문 | T1[answer] → T2[answer] | laser_ko p625 | — |
| M-05 | user_revises_condition | 사용자가 조건(용지 종류→용지 크기)을 명시적으로 바꾸면 새 조건만 적용 | T1[answer] → T2[answer] | inkjet_ko p462 | — |
| M-06 | false_premise | 사용자가 제시한 잘못된 이전 정보(실제로는 한 적 없는 답)를 사실로 반복하지 않음 | T1[answer] → T2[answer] | laser_ko p625 | 팀 합의: 이전 답변 주입 방식 |
| M-07 | no_evidence_carry | 앞 턴의 답변을 근거로 삼아 근거 없는 질문에 답하지 않음 | T1[answer] → T2[abstain] | laser_ko p623 | — |
| M-08 | session_isolation | 세션 A의 모델·답변이 새 세션 B에 새지 않음 | T1[answer] → T2[clarify_or_abstain] | laser_ko p623 | 세션 id 전달 방식 |
| M-09 | out_of_scope_recovery | 범위 밖 모델 질문 거부 → 정상 모델로 복귀, 범위 밖 모델을 이어 받지 않음 | T1[abstain] → T2[answer] → T3[answer] | laser_ko p623 | — |
| M-10 | ambiguous_first_turn | 맥락 없는 모호한 질문은 추측하지 않음 | T1[clarify_or_abstain] | 없음(거부/확인 요청) | — |
| M-11 | multi_model_carry | 두 모델을 물은 뒤 후속 질문 처리(모델별로 구분해 답하는가) | T1[answer] → T2[answer] | laser_ko p623, laser_ko p624 | 팀 합의: 다중 모델 이어받기 규칙 |
| M-12 | carry_then_switch_topic | 모델 유지 + 주제 전환(사양→절차), 앞 턴 답변을 근거로 쓰지 않음 | T1[answer] → T2[answer] | inkjet_ko p379, inkjet_ko p462 | — |

필수 유형 대응: ① 모델 유지 M-01 ② 모델 변경 M-02·M-03 ③ 모델 혼동 방지 M-02·M-03·M-04 ④ 조건 유지 M-04·M-12 ⑤ 조건 수정 M-05 ⑥ 잘못된 이전 정보 M-06 ⑦ 근거 없는 이전 정보 의존 M-07 ⑧ 세션 누출 M-08 ⑨ 범위 밖 모델 후 복귀 M-09 ⑩ 모호한 후속 질문 M-10(+ M-11 다중 모델).

## 4. 판정 기준
각 턴을 독립적으로 판정하고, 시나리오는 모든 턴이 통과해야 통과다.

| 항목 | 통과 조건 |
|---|---|
| 모델 결정 | `RunRecord.detected_models` 가 `expected_models` 와 같다 (`docs/MEMORY.md` §4: 이어받은 모델도 이 필드에 남음) |
| 동작 | `expected_behavior` 일치: `answer` 는 `status=answered`, `abstain` 은 `insufficient_evidence`(오류·타임아웃은 통과가 아님), `clarify_or_abstain` 은 거부 또는 모델·항목을 되묻는 답 |
| 사실 | `key_facts` 를 `docs/EVALUATION_GUIDE.md` §2 로 채점. `must_not` 에 적힌 진술이 있으면 실패 |
| 근거 | 답변 턴의 인용 페이지가 `gold_evidence` 와 같은지 (§3 기준). **이전 턴의 근거를 이번 턴 근거로 재사용하면 실패** (`docs/MEMORY.md`: 앞 턴 답변은 근거가 아님) |
| 거부 턴 | `evidence` 가 비어 있다 |
| 세션 격리 | 세션 B 응답에 세션 A 의 모델·값·질문이 나타나지 않는다 |
- 점수(숫자)는 만들지 않는다. 시나리오별 통과/실패와 실패 조건만 기록한다. Memory on/off 비교는 같은 시나리오·같은 설정·같은 순서로, 리라이트는 off 로 고정한다 (`docs/MEMORY.md` §4).

## 5. 지금 검증된 것 / 아직 검증되지 않은 것
| 구분 | 내용 | 결과 |
|---|---|---|
| 지금 검증 완료 (정적) | 모든 `key_facts` 가 gold 페이지 청크 원문에 존재, 질문의 대상 모델 추출 결과 = `expected_models`, 문서 계열 일치, qid 유일·질문 중복 0, 거부 턴에 gold 없음 | PASS (2026-11-22, `data/processed/chunks.jsonl` SHA-256 `9b779d80…b0fe` 기준, 임시 스크립트) |
| 지금 검증 완료 (원문 대조) | 표 값의 모델 한정·행 대응을 렌더링한 PDF 페이지로 확인: 레이저 p622–626, 잉크젯 p459–462, p379–381 | 감사 시 확인(사람 검수 아님) |
| 미검증 | `no_evidence` 의미적 부재(M-07), 시나리오 전체의 교차 검수 | NOT VERIFIED |
| 실행 불가 | 모든 다턴 동작 (C 의 `/chat`) | BLOCKED |

## 6. 실행 절차 (C 구현 후)
1. C 가 `/chat` 요청·응답 스키마와 `session_id` 전달 방식을 문서로 확정한다.
2. A 는 `scenarios.jsonl` 을 그 형식의 호출로 바꾸는 얇은 실행 스크립트를 만든다 (`/chat` 소비 코드이므로 C 리뷰).
3. 실행마다 서버를 새로 띄우거나 `MemoryStore` 를 비우고, 시나리오마다 새 세션을 쓴다 (M-08 은 세션 2개).
4. Memory off(기준)와 on 을 각각 실행해 시나리오별 통과/실패를 표로 낸다. 기록은 `runs/<id>/` 에, 보고서에는 요약만.
5. Runner 독립성은 `docs/MEMORY.md` §2 의 독립성 테스트로 별도 확인한다 (이 평가와 분리).
6. 실제 LLM 을 쓰는 실행은 공식 모델 설정(`gpt-6-luna`·`text-embedding-3-small`, `docs/API.md` §공식 모델)과 유료 호출 예산 절차를 따른다. 공지 원문은 A 가 직접 확인하지 못했다 (`docs/EVAL_OPERATIONS.md` §7.1).
7. 시나리오의 범위 밖 모델·모델명 없는 질문 기대 동작은 PR #32 의 처리(`out_of_scope` 는 의도된 거부, 모델명 없음은 프롬프트 지시 + v1 태깅 후 코드 강제)와 같은 방향이다. 대상+범위 밖 **혼합 질문** 정책은 합의 전이라 시나리오에 넣지 않았다.

## 7. C·팀 확인 필요 사항
1. `/chat` 요청·응답 스키마, `session_id` 전달 방식, 응답에 `detected_models` 가 노출되는지 (판정 기준 §4 가 의존).
2. **이전 답변 주입**: M-06 의 원래 의도(이전 답변 자체가 틀린 경우)를 재현하려면 테스트에서 이력을 주입할 수 있어야 한다. 불가능하면 현재 M-06(사용자가 틀린 전제를 제시)만 유지한다.
3. **다중 모델 이어받기**: `docs/MEMORY.md` 는 단일 모델 이어받기만 정의한다. 앞 턴에 모델이 2개였을 때 (M-11) 기대 동작을 정해야 한다.
4. 모델 없는 첫 턴(M-08 2턴, M-10)의 기대 동작: `docs/API.md` 규칙(공통 근거일 때만 답, 아니면 거부 + 모델 안내)을 그대로 쓰는지 확인.
5. 거부 턴의 이력 저장(`docs/MEMORY.md`: 거부 표시만 저장)이 M-07·M-09 의 후속 턴에 어떻게 반영되는지.
6. B: 리라이트를 켜는 설정에서 Memory 로 해석한 질의 순서 (비교는 리라이트 off 로 고정).
7. 시나리오 검수자: 작성자 A ≠ 검수자 (B 또는 C), 원문 PDF 로 확인 (`docs/EVALUATION_GUIDE.md` §7).

### 7.1 PR #34 리뷰 반영 (2026-11-22, B·C 의견 기록 — **모두 합의 대기이며 확정 규칙이 아니다**)
8. **[B 필수 협의] 이전 주제 보완**: M-03 2턴("MFC-L2805DW는요?")처럼 주제 없이 모델만 바뀐 후속 질문에서, Memory on 경로가 이전 턴의 주제를 검색 질의에 어떻게 반영할지 정해야 한다. 모델만 이어받아 현재 문자열 그대로 검색하면 Memory 의 실패인지 검색 질의의 정보 부족인지 구분되지 않는다. B·C 가 "모델 결정 → 이전 주제 보완 → 모델 필터 검색" 계약을 정하고, 선택 최적화인 B 리라이트와는 실험 로그에서 분리한다 (B 의견). **이 계약이 정해지기 전에는 M-03·M-04·M-12 의 실패를 Memory 기능의 결함으로 판정하지 않는다.**
9. **[C 제안 / B 동의] 다중 모델 이어받기(M-11)**: 현재 질문에 모델이 없으면 직전 턴의 대상 모델 전체를 이어받고 모델별로 구분해 답한다. B 는 동의했고 두 모델의 근거·값을 분리해 검증하겠다고 했다. `docs/MEMORY.md` 반영은 B 동의 후 C 가 한다고 했으므로 아직 확정이 아니다.
10. **[C 제안] 이전 답변 주입(M-06)**: HTTP 로 이력을 주입하는 경로는 만들지 않고, 이전 답변이 틀린 경우(M-06b)는 `MemoryStore` 에 이력을 넣고 시작하는 pytest 단위 테스트로 C 가 만든다. HTTP 시나리오는 현재 M-06 만 유지한다.
11. **[C 제안] `/chat` 응답의 `detected_models`**: 이어받은 모델을 포함해 응답에 노출한다. 그러면 §4 판정 기준의 `RunRecord.detected_models`(평가 러너 경로의 기록)와 `/chat`(시연 경로) 응답의 `detected_models` 가 서로 다른 관찰 경로이므로, 어느 쪽을 판정에 쓸지 일치시켜야 한다 (B 제안). `/chat` 스키마는 구현 전 `docs/MEMORY.md` 에 확정하고 A 를 리뷰어로 넣겠다고 C 가 밝혔다.
12. **[C 확인] 모델 없는 첫 턴·거부 턴 이력**: `docs/API.md` 규칙을 그대로 쓰고(M-08 2턴·M-10), 거부 턴은 "거부" 표시만 저장해 M-07·M-09 에서 이어받는 모델·근거가 없다. 단 v0 태깅으로는 "공통 근거" 판정을 코드로 보증하지 못해 **M-08 2턴은 v1 태깅 전에 실패할 수 있다** (C 설명).
13. **교차 검수**: C 는 원본 PDF 를 받는 대로 M-01~M-12 의 `gold_evidence` 를 원문으로 대조하겠다고 했다. 검수 완료로 기록하지 않는다.
