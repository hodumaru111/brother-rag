# Day-5 독립 평가 인계 (B 임서현님 용) — F1 · F2 · REASON

기준 브랜치 `exp/A-day5-sufficiency`, 코드 기준 커밋 `3b3474c`(기능) + 인계 도구 커밋(이 문서와 함께 push). main 병합·운영 서버 변경·공식 제출 없음.
**신규 기능은 모두 기본 꺼짐 옵션**이다(`configs/base.yaml` 은 그대로, 아래 HANDOFF 설정만 켠다). 이 문서의 점수는 내부 대리이며 공식 점수가 아니다.

## 1. 담당 범위 (중복 방지)

| 항목 | A (우리) | B (서현님) |
|---|---|---|
| 기술 개발·개선(결정론 추론, 동반 각주 근거, 겹친 줄 제거, 이후 신규 기술) | **계속 담당** | — |
| 기존 완료 실험(보존, 재실행 금지): v13 D3 기준선(MAX30 2회·C 2회·DEV30·B 2회), lean v16(보충 칸 4x200: 폐기), p/pd(전 줄)/pda 각 1회, ESG checklist·repair, REASON v13 MAX30·C 각 2회, lean+REASON 2회, LITE 오프라인 | 완료·결과는 보고서 12절 | 재실행하지 않음 |
| A 측 완료(보존, 11/27 14시): F2(pdar)·F1(pdr) MAX30·C 각 2회·DEV30 1회, pd(겹친 줄 text만) MAX30·C 1회 — 결과 보고서 12절 | 완료 | 재실행하지 않음 |
| **독립 환경 재현·반복**: 5절의 G0→G1→G2→G3→G4 순서로 후보를 좁힌 뒤 최종 후보만 **독립 2회**(문항별 최저점·P95, 서현님 환경). 후보·순서는 `A_ALL_EVALUATION_HANDOFF_MATRIX.md` | — | **담당** |
| 서현님 최신 검색 구성·성호님 신규 리랭커와의 결합 시험 | 구조 호환 유지(7절) | 리랭커 준비 후 같은 명령으로 재실행 |

BASE 는 A 가 이미 측정했지만 G2 이후에는 **같은 환경·같은 시간대의 짝지은 대조군**이 필요하므로 서현님이 후보와 함께 실행한다(API 응답 변동 때문, 중복이 아니라 필수 대조군). 새 기법·새 평가셋은 만들지 않는다.

## 2. 준비물

1. **코드**: 저장소의 이 브랜치 체크아웃(PDF·청크·색인은 Git 에 없다).
2. **데이터 패키지**(PR #133 때 전달한 것, 새 데이터 없음): `C:\dev\brag-a-day5-prtr\.cache\day5\handoff\BROTHER_RAG_DAY5_PRTR_TEAM_DATA.zip` (SHA-256 `d74f8bc6d684da6b031312ce7d92ddea18edd9f9db4fd088aab885b8a98beb6b`, 44.5MB). 저장소 루트에서 `Expand-Archive ... -DestinationPath . -Force` 후 `python verify_day5_package.py`. D1 청크 3,299·D1 색인·`facts.jsonl`(180)이 들어 있다. 원본 PDF 는 필요 없다(청크·색인이 미리 만들어져 있고 평가는 임베딩 질의만 API 를 쓴다). 재배포 금지 자료이므로 Git·팀 밖 전달 금지.
3. **리랭커**: `BAAI/bge-reranker-v2-m3` 가 로컬 HF 캐시에 있어야 한다(`HF_HUB_OFFLINE=1`, 실행 중 내려받지 않음). 새 리랭커로 바꿔 시험하려면 `optimization.local_rerank` 의 모델 설정만 바꾸면 된다(7절).
4. **API 키**: `.env` 의 `OPENAI_API_KEY`(Git·인계 패키지에 없음). 생성·질문 분해·채점이 모두 `gpt-6-luna` 이다.
5. **Python**: 기존 B 환경(`requirements.txt` + 리랭커용 torch/transformers/sentence-transformers). 추가 패키지 없음(`exp_day5` 는 표준 라이브러리 + 기존 의존성).

## 3. SHA-256

| 파일 | SHA-256 |
|---|---|
| `data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl` (3,299) | `d36f9127cc9df1ce16197afef23478032335d4675cacc4d7c13e68fa9a516fc3` |
| `data/index.sub400o3ptf_af_bro_v3_d1/index_meta.json` | `9740cb558b98fa6cdf6a9fedc744f43905681006deb4d9ef2675fe0c7f037d1f` |
| `.cache/day5/build/facts.jsonl` (180) | `a8fa1439dc46c348346bb88713506f0cd0cd1f197ef4a5639c040b738b75670f` |
| Git 추적 파일(평가셋 4종·HANDOFF 설정 4종·`configs/base.yaml`) | `docs/DAY5_SUFFICIENCY_HANDOFF_SHA256.txt` (CRLF→LF 정규화 해시) |

`python -m exp_day5.handoff_eval check` 가 위 전부와 설정의 절대 경로 부재·경로 존재를 API 호출 없이 검사한다. 새 체크아웃 + 위 데이터 패키지에서 통과를 확인했고, 네 구성의 파이프라인 생성(리랭커·색인 로드)도 확인했다(API 0).

## 4. 구성과 평가셋

| 구성 | 설정 | 내용 |
|---|---|---|
| BASE | `configs/experiments/HANDOFF_base.yaml` | D3(D1 데이터 + 관계 검색 prepend + 교차 문서) + 프롬프트 v13 |
| REASON | `HANDOFF_reason.yaml` | BASE + 결정론 추론(`optimization.reasoning`) |
| F1 | `HANDOFF_F1.yaml` | v16 프롬프트 + 다음 조각 2·하위 검색어 보장 1 + 겹친 줄 제거(text 청크만) + 결정론 추론 + 각주 덧붙임, 관계 사실 prepend |
| F2 | `HANDOFF_F2.yaml` | F1 에서 관계 사실 배치만 `after3` |
| F4 | `HANDOFF_F4.yaml` | F2 + D2 `strict_match` + 요구사항 단위 근거 선택(`selector`: coverage·dynamic_k·rows_quota). 브랜치 `exp/A-day5-safe-match`(코드 필요, #135 에는 없음). A 최소 검증(1회, F5 코드): MAX30 87.6·DEV30 92.5 · 별칭 추가 후 보류 C 재확인(F6) 100.0, G1 전 항목 PASS(MAX30·C·DEV30) — 보고서 13.6 |
| F3 | `HANDOFF_F3.yaml` | F2 에서 겹친 줄 제거만 끈 구성(A 미실행, G2 후보 — dedupe 단독 이득이 없었던 점 검증) |

HANDOFF 설정은 A 의 `SUFF_*` 설정과 **해석된 값이 같고**(경로 표기만 상대 경로) 그 동일성은 자동 점검했다. 각주·범례 동반 근거는 서버 설정 `api.companion_footnotes`(기본 꺼짐)이며 평가 도구가 API 변환 단계에서 켠 결과(`api`)와 끈 결과(`plain`)를 모두 낸다.

| 평가셋 | 파일 | 문항 | 비고 |
|---|---|---|---|
| max30 | `eval/day5_dev_v3.jsonl` | 30 | 개발셋(결정론 추론 설계 때 일부 문항 열람 — 6문항 D5-009·010·011·012·023·027) |
| c | `docs/DAY5_MAX30C_HELDOUT.jsonl` | 8 | **보류**(엔진 실행 전에 작성, 열람·수정 없음) |
| b | `docs/DAY5_MAX30B_HELDOUT.jsonl` | 14 | 일부 개발 중 열람(B-04·10·11·14), 참고용 |
| dev30 | `eval/dev_team.jsonl` | 30 | 기존 DEV 회귀(결정론 추론 적용률 0%이므로 변화는 v16 프롬프트·겹친 줄 제거 효과) |

모든 gold 는 `DRAFT`(사람 교차 검수 전)다.

## 5. 평가 절차 — 로컬 우선 게이트 (544문항 일괄 실행은 기본값이 아니다)

`handoff_eval check` 는 환경·무결성 점검이지 성능 선별이 아니다. **아래 순서로 올라가며, 앞 게이트를 통과하지 못한 후보는 다음 단계의 실제 API 를 호출하지 않는다.** 전체 후보·게이트 배정·재실행 금지 사유는 `docs/A_ALL_EVALUATION_HANDOFF_MATRIX.md`.

| 게이트 | 내용 | API | 이 인계에서 B 가 할 일 |
|---|---|---|---|
| **G0** | 코드·데이터·설정 무결성 | 0 | `python -m exp_day5.handoff_eval check` + `pytest tests exp_day5` |
| **G1** | 기존 trace·기록으로 하는 로컬 평가: 검색 지표, 필수 근거 확보율(`suff_funnel`), 컨텍스트 압축 전후 정보 손실(`lite_offline`·dedupe), 결정론 추론 적용 범위·판단 내용(`reason_coverage --list`, 단위 시험), 인용 계약(`api_replay` 불변식), 토큰 추정 | 0(기존 trace 재사용) | 아래 G1 명령. 명백한 결함·필수 근거 손실이 있으면 **수정·보류, API 호출 없음** |
| **G2** | G1 통과 후보의 소규모 실제 평가 또는 기존 실측 재사용 | 소량 | 아래 "G2 최소 세트" 만 |
| **G3** | 유력 후보의 전체 평가(1회) | 중간 | G2 에서 기준선 대비 개선이 확인된 후보만 |
| **G4** | 최종 독립 2회 + 문항별 최저점 + 회귀 | 전체 | 최종 1~2개 후보만 |

원칙: Hit@5 단일 지표로 탈락시키지 않는다(B 의 D0~D3 검색 결과·D1/D2 after3 생성 2회 결과는 **재사용**하고 재실행하지 않는다). A 와 B 는 생성 구성(B: P1 3종 프롬프트)·채점기(B judge)가 달라 **서로 다른 조건의 점수를 직접 비교하지 않는다** — 각자 기준선 대비 차이로만 말한다.

```powershell
# G0 (API 0)
python -m exp_day5.handoff_eval check
# G1(통합 명령, API 0, 브랜치 exp/A-day5-safe-match): python -m exp_day5.handoff_eval g1 --set max30 --run <후보 run> --base-run <기준선 run>
# 부분 문항 실행: python -m exp_day5.handoff_eval run --arms F4 --sets max30 --only D5-009,D5-011 --draws 1
# G1 (API 0, 저장된 실행 기록 + 청크로) — 후보 실행 기록이 아직 없으면 A 가 넘긴 기록(.cache/suff/runs, 별도 전달)을 쓴다
python -m exp_day5.suff_funnel --eval <eval> --run <run> --chunks data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl
python -m exp_day5.lite_offline --eval <eval> --run <run> --chunks data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl
python -m exp_day5.reason_coverage --facts .cache/day5/build/facts.jsonl --eval <eval> --list
python -m exp_day5.api_replay --eval <eval> --run <run> --chunks data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl --out <dir>
# G2 최소 세트 (예시: F2 와 F3 를 같은 기준선과 비교, 각 1회부터)
python -m exp_day5.handoff_eval run --arms BASE F2 F3 --sets c --draws 1 --out runs/handoff --env-file .env     # 8문항
python -m exp_day5.handoff_eval report --out runs/handoff --env-file .env
# G3/G4 는 G2 결과를 보고 구성·평가셋·회차를 정한다(--draws 2 이상이면 독립 2회)
```

G2 최소 세트: 보류 `c`(8문항) → 개선이 보이면 `max30`(30문항; 문항 부분 집합 실행 옵션은 아직 없다 — A 후속 개발) → `dev30` 회귀. 한 구성당 문항 수 ≈ 8~50, 문항당 $0.0005~0.0007. `run` 은 구성·평가셋·회차를 명시해야만 실행하며 기본값이 없다. 전체(BASE·REASON·F1·F2·F3 × max30·c·dev30 × 2회, 약 680문항, 약 $0.4)는 **G4 상한**이다. 실행 중 다른 무거운 작업을 돌리지 말 것(P95 오염). API 변환(`api`)은 생성 호출이 없다.

## 6. 채점 기준·독립 2회 조건

- **Answer**: 문항의 `key_facts` 마다 1 / 0.5 / 0 (11/24 DEV40 채점 기준과 같은 루브릭, `exp_day5/llm_grade.py` 의 프롬프트·gpt-6-luna). 같은 뜻의 다른 표기는 인정, 다른 수치·모델·부정 표현은 불인정. 정답형 부당 거부는 0, 근거 없음 문항은 거부만 정답. **자기 채점**(생성과 같은 모델)이므로 절대 점수보다 같은 조건 간 차이로 읽는다.
- **Evidence**: 정답 쪽을 모두 인용했는지(쪽 AND). 변환 전(`plain`)과 API 변환 후(`api`: 검증된 동반 각주 근거 포함)를 모두 낸다. 부당 거부는 Evidence 0.
- **Composite** = 100×(0.7·Answer + 0.3·Evidence). **최저점** = 문항별로 두 회차의 낮은 Answer·Evidence 로 계산한 Composite(공식 Day-4 규칙의 내부 근사).
- **독립 2회**: 회차마다 별도 `brag.run` 호출이며 응답 캐시가 꺼져 있고(`optimization.cache.enabled: false`) 서로의 결과를 보지 않는다. 같은 구성·같은 평가셋은 같은 PC·같은 시간대에 실행한다. 구성·평가셋 순서를 바꿔 가며 번갈아 실행해도 되지만 구성 간 동시 실행은 하지 않는다(지연 오염).
- 부당 거부·정상 거부(근거 없음 문항 거부)·거짓 답변(근거 없음 문항에 답함)은 회차 평균 건수.
- 토큰: 질문 분해 + 생성 입력 + 생성 출력, 실제 API 반환값(캐시 적중 제외). 공식 토큰 집계(가감점·임베딩 포함 여부)와는 다르다.

## 7. 결과 반환 형식

1. `runs/handoff/handoff_result.json` (구성/평가셋별: 회차 수, Answer, Evidence(변환 전·후), Composite, 최저점 Composite, 부당·정상 거부, 거짓 답변, 토큰 구성(분해·입력·출력·합계), P95 지연, 회차별 값, 결정론 추론 적용률·fallback 사유, 환경 정보).
2. 실행 기록 압축(키·`.env` 제외): `runs/handoff/**/{plain,api}/records.jsonl` 과 각 `raw/*/{config.yaml,meta.json,trace.jsonl}`. 청크 본문은 기록에 없다.
3. 환경 메모: 리랭커 모델·버전, CPU/GPU, 실행 시각, 이상 징후(타임아웃·재시도·리랭커 폴백).
4. 문제 발견 시 증거(질문 ID·기록 경로)와 함께 알려 주기. **코드·설정을 고쳐서 돌리지 말고** 결과를 그대로 반환(수정은 A 가 한다).

## 8. 신규 리랭커·팀 기술 결합 방법

- 기능은 리랭커 점수 범위·순위 분포에 의존하지 않는다. 결정론 추론은 질문·사실 저장소만 보고, 겹친 줄 제거는 최종 컨텍스트 텍스트만 보며, 동반 근거는 인용된 청크와 원문 관계만 본다.
- 새 리랭커는 기존 인터페이스(`local_rerank` 설정의 `rerank(query, hits, top_k) -> list[RetrievalHit]` 계약)를 지키면 HANDOFF 설정의 `optimization.local_rerank` 값만 바꿔 같은 명령으로 재평가한다.
- 서현님의 최신 검색 구성과 결합할 때는 HANDOFF 설정의 `extends` 만 교체하고 `optimization.reasoning`·`footnote_attach`·`dedupe_overlap` 블록을 그대로 붙인다(전부 `pipeline.py` 의 기본 꺼짐 옵션).

## 9. 알려진 한계

단일 개발셋 중심, 자기 채점, 개발셋 일부 열람, 결정론 추론 적용 범위 제한(브로슈어 사실 한정, 절차형·교차 문서는 fallback), 공식 Day-4 채점기·점수 미확인. 상세·실측·판정은 `DAY5_SUFFICIENCY_ROOT_CAUSE.md` 12절.

## 정정 Gold(review2) 재채점 (API 생성 0)

기존 저장 응답을 정정 Gold 로 다시 채점할 때: `python -m exp_day5.regrade_gold --old eval/day5_dev_v3.jsonl --new <day5_dev_v3_review2.jsonl> --expect-sha d52738ed6df2fe86934b4549f936c9d77a5383c753266236c250ed4269d513bf --env-file .env --cache <기존 grade_cache 복사본> label=<records 폴더>[,<폴더>] ...` — 바뀐 문항(D5-025)만 새로 채점하고 나머지는 기존 채점 재사용, 기존·정정 점수를 함께 출력한다. `--dry-run` 은 호출 없이 필요한 채점 수만 센다. 결과·해석은 `docs/DAY5_SUFFICIENCY_ROOT_CAUSE.md` 14절.

## 후속 도구 (11/27 오후 2차)
- `python -m exp_day5.semantic_preserve --eval <셋> --run <selector 를 켠 run> --chunks <D1 청크> --env-file .env` — 압축된 컨텍스트가 필수 사실을 여전히 뒷받침하는지 판정(생성 호출 0, 판정만). `--dry-run` 은 대상 문항 수만 센다.
- `python -m exp_day5.ablate_report` — Top-K·행 quota 개별 효과 문항별 비교(재추출 노이즈 포함).
- 신규 옵션(모두 기본 꺼짐): `optimization.selector.term_coverage`, `optimization.constraint_hint.enabled`, `optimization.reasoning.partial_facts`. 시험 구성: `SUFF_f5_nodk`·`SUFF_f5_norq`(ablation)·`SUFF_f5_tc`(term_coverage). 결과 해석은 `docs/DAY5_SUFFICIENCY_ROOT_CAUSE.md` 15절.
