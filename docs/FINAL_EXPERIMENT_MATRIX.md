# FINAL_EXPERIMENT_MATRIX — FINAL 실험 사양

작성: 2026-11-29 · 기준 main `732e5ad`. 실행 가능한 계획이며 이번 단계에서는 실행하지 않았다(유료 API·재임베딩·모델 다운로드 0). 상위 문서: `FINAL_DEVELOPMENT_PLAN.md`(단계·원칙·채택 규칙), `DAY5_FAILURE_ROOT_CAUSE.md`(가설 H1~H10), `FINAL_TECHNOLOGY_AUDIT.md`(기술 분류).

## 0. 공통 고정 조건 (모든 실험)

| 항목 | 값 |
|---|---|
| 데이터 | D1: `chunks_sub400o3p_tf_af_bro_v3_d1.jsonl`(3,299청크, SHA `d36f9127…`), 색인 `data/index.sub400o3ptf_af_bro_v3_d1`(chunks_sha256 일치), facts 180(`a8fa1439…`). 실행 전 P0 점검으로 문서별 청크 수·브로슈어 > 0 단언 |
| 모델 | 생성·재작성·리랭킹(LLM 사용 시)·채점 `gpt-6-luna`, 임베딩 `text-embedding-3-small`, 로컬 리랭커 `BAAI/bge-reranker-v2-m3`(CPU, 오프라인 캐시) |
| 평가셋 | BH-A(60, 진단용)·BH-B(60, 봉인 — 후보 결정 시 ≤3회 열람)·회귀 DEV30(27+3)·A MAX30(review2 Gold). BH 는 P1 산출물(미작성 시 해당 실험 보류, 기존 세트로 예비 실행하면 `PROVISIONAL` 표기) |
| 집계 | **독립 2회**(별도 출력 경로), 문항별 낮은 점수로 Answer·Evidence, Evidence 분모=답변 가능 전체(거부=0), 재현성 R 근사(`PROVISIONAL`) |
| 채점 | 채점기 A(기존 `llm_grade`) + 채점기 B(공식 기준 문구 독립 프롬프트) + 결정론 사실 검사 + 사람 감사 20%, **낮은 쪽을 기본 점수**, 일치도 보고 |
| 변환 | `api_record`·`convert.to_response`, `api.companion_footnotes`·`footnote_attach` 는 **운영 설정과 동일하게** 하네스가 설정을 따름(#144) |
| 지표 | Composite(평균·문항별 최저), Answer, Evidence, Hit@5, **정상 거부율·False Answer·부당 거부**, 유형별(브로슈어/매뉴얼/복합/근거 없음), 토큰/문항(LLM·임베딩 분리), P95, 실패·타임아웃 수, G1 항목별(PASS/FAIL/미검증), 인용 불변식 |
| 하네스 | `exp_day5/final_live.py`(arm 확장), `api_replay`, `llm_grade`, `final_table`, `handoff_eval g1`, `semantic_preserve`, `ablate_report`, `companion_check` — 재사용 |
| 금지 | 공식 문항 사용, BH-B 로 프롬프트·규칙 튜닝, Gold 사후 수정, 같은 조합의 실패 실험 재실행(`FINAL_TECHNOLOGY_AUDIT.md` 폐기·보류 목록), 평가 종료 전 서버 재시작 |

비용 감각(기존 호출 원장 기준): lean 약 $0.0005/문항(생성+재작성), V7 급 약 $0.004/문항, 채점 약 $0.0003/문항/채점기. BH 120문항 × 독립 2회 × 10개 구성 ≈ 수 달러 — **병목은 비용이 아니라 시간**(lean ≈ 8 s/문항, V7 ≈ 23 s/문항; B 는 동시 3개 생성 가능).

## 1. 기준선 암 (P2) — "고정확도 기준선"을 먼저 만든다

| ID | 구성 | 설정 파일(저장소) | D1 적용 방법 | 보는 것 |
|---|---|---|---|---|
| B-0 | **V7 복원** (Day-2 공식 95.33: LLM 리랭킹·검증·k8) | `B_hybrid_minmax_rerank_v7_k8_llm_cr.yaml` | `data.chunks`·`index_dir` 만 D1 로 교체 | BH 에서 공식급 고정확도가 재현되는가, 토큰 ≈ 30k/문항 |
| B-1 | B2(문서별 후보 보장, LLM 리랭킹 없음, v8) | #110 구성(`configs/experiments/` 에서 확인) | D1 | 리랭킹 제거의 비용 |
| B-2 | C 저토큰(조각 청크+표 좌표 사실 문장) | #121 구성 | D1 | 저토큰 대안 |
| B-3 | #129 v13 운영(sq3nx3 r8) | `B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml` | D1 | v13 기준 |
| B-4 | v16 lean(#131) | `B_hybrid_minmax_v16_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml` | D1 | **공식 1차 직전 운영(c6ce518)** |
| B-5 | CX(#142) | `B_hybrid_minmax_v13cx_bro_v3_d1_…r8.yaml` | 이미 D1 | CX 단독 |
| B-6 | V16CX(#145) | `B_hybrid_minmax_v16cx_bro_v3_d1_xrr20_k5_mx_lean.yaml` | 이미 D1 | **공식 1차 68.20 의 구성(브로슈어 포함판)** |
| B-7 | #143 | `configs/final_preparation/bge_v16.yaml` | D1 | 통합 후보 |
| B-8 | #144 | 같음 + `api.companion_footnotes: true` | D1 | 수정 후보 |
| B-9 | v16_min(규칙 직접 보완) | `bge_v16_min.yaml`(로컬 `6829025`) | D1 | 거부 규칙 보완 효과 |

산출: 구성별 표 + 유형별 분해 + 근거 없음 스트레스(E-04 와 동시). **해석 규칙**: B-6(V16CX) 의 BH 점수와 공식 68.20 의 차이가 BH 의 예측 타당성의 첫 척도다(데이터 누락 보정: 브로슈어 청크를 뺀 `sub400o3p_tf_af` 로 B-6 을 한 번 더 돌려 "1차 공식과 같은 조건" 재현 — E-00).

## 2. 실험 목록 (우선순위 순)

| ID | 질문(가설) | 단일 변수 | 고정 | arms | 평가셋·회차 | 채택·기각 기준 | 의존 |
|---|---|---|---|---|---|---|---|
| **E-00** | 공식 1차 조건을 내부에서 재현하는가? (H1·H2·H3) | 데이터(브로슈어 유/무) | V16CX 설정 전체 | (a) `sub400o3p_tf_af`(브로슈어 無) (b) D1(브로슈어 有) | BH-A+DEV30 ×2 | (a) 가 공식 68.2 에 근접하면 BH 분포가 타당. (a)−(b) 차 = 브로슈어 영향 추정 | P1 |
| **E-01** | BH 가 공식을 예측하는가? | 평가셋(BH vs DEV30 vs MAX30) | 같은 구성(B-6, B-4) | — | 3세트 ×2 | BH 점수가 공식 1차(68.2)와 ≤ 10점 차이면 타당, 아니면 BH 재설계 | P1 |
| **E-02** | 채점기 효과 | 채점기(A/B/결정론/사람) | 같은 답변 | 4종 | B-6·B-8 답변 120×2 | 채점기 간 차이·κ 보고, 낮은 쪽 채택. 격차 > 5점이면 채점 문구 점검 | P1 |
| **E-03** | **토큰 절감의 정확도 비용(H6)** | 리랭킹(LLM/없음)·검증(유/무)·근거 수(8/5)·분해(유/무) 사다리 | B-0 에서 한 단계씩 제거 | V7 → −검증 → −LLM 리랭킹 → k5 → lean | BH-A+B ×2 | 각 단계 Δ(문항별 최저) 와 토큰 Δ, **정확도 −2점 이상 단계는 보존**. 최종 후보 기준선 결정 | P2 |
| **E-04** | **근거 없음 방어(H4)** | `keep_partial_answer`(on/off), CX 지침 3(on/off), v7 거부 규칙 강도, v16_min 규칙 3 | B-4 | (a) v16 (b) +kp (c) +지침3 (d) V16CX (e) v16_min (f) v7 | 근거 없음 스트레스 뱅크(FIX-091~100 + BH 근접 오답 ≥ 40, 각 ×3회) | **False Answer 기준선 이하 + 정답형 부당 거부 증가 없음**. n 이 작아 25%↔75% 만 판별 가능함을 보고 | P1 |
| **E-05** | **질문 분해 변동(H7)** | 분해 결정성(temperature·seed·캐시·규칙 보강) | v16 lean 나머지 | (a) 현재 (b) temp 0+캐시 (c) 규칙 보강 (d) 분해 2회 합집합 | 같은 질문 ×5회 분해: 하위 질의 집합 일치율, 필수 청크 소실률 → 생성 포함 BH ×2 | 소실률 감소 + 점수 비악화 + 토큰 +3% 이하 | P2 |
| **E-06** | **API 운영 동치(H8)** | 경로(하네스 vs 운영 `/agent/invoke`) | 같은 SHA·설정·데이터 | 2경로 | 30문항 ×1 | 응답 answer·citations·evidence·abstained·usage 가 일치(허용 오차 규정: LLM 비결정성은 캐시 응답 재사용 모드로 분리), companion·attach 일치, 로컬 PC 지연·동시 3요청 타임아웃 0 | P0 |
| **E-07** | 사실 단위 회수·보존(H9, STEP 3) | 단계(검색→리랭킹→선택→압축→생성) | B-8 | 단계별 지표 | BH-A 전체 | 필수 사실이 각 단계 이후에도 존재하는 비율(숫자·의미 판정, `semantic_preserve`)을 표로. 병목 단계 확정(내부: 생성) | P2 |
| **E-08** | **프롬프트 정책 요인 설계** | CX 지침 1·2·3·4·5 각각, `first_last`, v16_min 규칙(3·4·5·7) | B-4 | 각 on/off (고정 + 일괄) | BH-A ×2 → 유망한 것만 BH-B | 항목별 Δ ≥ +2 이고 E-04 안전 기준 통과한 것만 결합 | E-04 |
| **E-09** | 결정론 추론·ESG 효과 | reasoning on/off, attach on/off, partial_facts, term_coverage | B-8 | 각 on/off | 브로슈어 부분집합(BH 중 브로슈어 문항) ×2 | 기준선 대비 비악화 + 오귀속 0. **ESG 의미 검증은 미완성 → 점수 개선 기대 금지, 안전 검증(G1)만** | P2 |
| **E-10** | BGE vs Qwen3-Reranker(#136·#141) | 리랭커 모델 | 같은 후보(B-8) | BGE / Qwen int8 | BH-A ×2 + P95·VRAM | 환경(revision 고정·CUDA) 준비·공식 사용 허용 확인 후에만. 점수 비악화 + P95 개선 | R-2, 환경 |
| E-11 | Dynamic Top-K·행 quota 독립 반복 | on/off | B-8 | 2×2 | BH-A+DEV30 ×2 | 의미 손실 0 유지(semantic_preserve), Δ ≥ −1 | P2 |
| E-12 | 새 정책의 결합 효과 | 단일변수 통과 정책의 결합 | E-03·E-04·E-08 통과분 | 단일 대 결합 | BH-B(봉인) ×2 | 채택 규칙(`FINAL_DEVELOPMENT_PLAN §6`) 전부 충족 | E-03~E-11 |
| E-13 | **토큰 최적화(P5)** | 근거 수·출력 길이·분해 생략·Top-K | E-12 후보 | 절감 단계 | BH-A+B ×2 | 문항별 최저 −2점 이내에서만 절감 채택, M∈{3k,5k,10k} 민감도 표 | E-12 |

## 3. 실행 순서와 병렬화

1. **즉시(P0, 자료 요청과 병행)**: preflight 설계, R-1~R-4 요청.
2. **P1**: BH 작성·검수(병목), 이중 채점 러너. (이 사이 B-4·B-6 기존 세트 예비 실행은 `PROVISIONAL`)
3. **P2**: B-0~B-9 를 BH-A 로 실행(3 병렬), E-00·E-01·E-02 즉시 판정.
4. **P3**: E-04(거부)·E-03(사다리)을 우선 — 둘이 정확도 기준선과 안전 기준을 정한다. 그 뒤 E-05·E-07·E-08·E-09·E-11, E-10 은 환경 준비 시.
5. **P4**: E-06 은 후보가 생길 때마다, **제출 직전 반드시** 재실행.
6. **P5**: E-12 → E-13.

## 4. 통계 규칙
- 모든 비교는 같은 문항 쌍비교(paired). 단일 점수에 ±3점은 노이즈로 간주(내부 반복에서 sd≈3, 6/20 문항 결과 뒤집힘). 부트스트랩(문항 재표집 2,000회) 95% 구간 하한이 0 을 넘는 차이만 효과로 인정, 불가하면 +5점 이상.
- 근거 없음 n=30(BH)+FIX-100: False Answer 의 Wilson 95% 구간을 함께 보고.
- 독립 2회의 두 점수 차가 3점을 넘는 구성은 "불안정"으로 표시하고 문항별 최저를 기준으로 삼는다.
- 이미 실패로 분류된 조합(`FINAL_TECHNOLOGY_AUDIT.md` 폐기·보류)은 재실행하지 않는다. 변수 정의가 다른 새 실험(예: v16_min)만 새로 한다.

## 5. 산출물·보존
- 각 실험: 설정 YAML 전체 상속 덤프(해시), 데이터 SHA, 실행 SHA, 호출 원장(LLM·임베딩·채점 분리), 문항별 결과(원본 보존, 정정은 병기), G1 표, 실패 로그.
- 질의 벡터·채점 캐시는 보존하되 **독립 2회는 완성 답변 캐시 재사용 금지**(공식 재현성 정책과 동일하게 검색·임베딩 캐시만 허용).
- 비공개 공식 자료·키·`.env`·PDF·청크·색인은 커밋하지 않는다.

## 6. 즉시 가능한 무비용 선행 작업(분석 전용)
- 저장된 기존 기록으로 E-07 의 단계별 표 초안(이미 `docs/DAY5_SELECTOR_ABLATION.json`·`docs/DAY5_FINAL_RESULTS.json`·`docs/DAY5_FIX143_RESULTS.json`에 일부 존재).
- `A_ALL_TECHNOLOGY_INVENTORY.md`·`A_ALL_EVALUATION_HANDOFF_MATRIX.md` 와 본 매트릭스의 ID 대응표 작성.
- 자료 요청 R-1~R-4 회신 후 `DAY5_FAILURE_ROOT_CAUSE.md §1·§2` 의 `미확인` 칸 갱신.
