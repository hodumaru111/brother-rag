# AF Ultimate 및 #121 통합 후보 교차 성능 검증 (Draft)

운영 코드(`src/`)·운영 설정·기존 색인은 **수정하지 않는다**. 모든 후보는 `af_ultimate/` 의 런타임 훅(`RagPipeline._search_queries`·`generate_answer`·`answer` 패치)과 실험 설정으로만 동작한다. 공식 평가 문항·정답은 어디에도 쓰지 않았고, 개발 검증셋(DEV40, 185문항 캡처) 진단값은 일반화 근거가 아니다.

## 1. 후보 10개 (같은 모델 gpt-6-luna · 같은 평가셋 · 같은 호출 상한, 의도한 설정만 다름)
| # | 팔 이름 | 내용 | 청크·색인 | 신규 임베딩 |
|---|---|---|---|---|
| 1 | `AF-07d` | AF 쪽 단위 기준선(원자 사양·기호 복원, 컨텍스트 조립 없음) | AF-07d | 0 |
| 2 | `AF-ULT-ACC` | F08 각주·F09 관계·F10 중복·F11 절차·F12 동적(accuracy)·F13 검증 | AF-07d | 0 |
| 3 | `AF-ULT-BAL` | 위와 같고 F12 balanced | AF-07d | 0 |
| 4 | `AF-ULT-LITE` | F10·F12(lite)·F13 | AF-07d | 0 |
| 5 | `AF-U1-LITE-SEL` | LITE + #121 줄 선택(`context_select`, 번호 단계 줄 보존) | AF-07d | 0 |
| 6 | `AF-U1-BAL-SEL` | BAL + 같은 줄 선택 | AF-07d | 0 |
| 7 | `C0-121` | #121 운영 구성(`B_hybrid_minmax_rerank_v10_sub400o3p_tf_k9`) 그대로 | C0(조각+표 사실, 2,727) | 0 |
| 8 | `C2-121` | C0 + 조각 겹침 중복 제거 + F08 각주 근거 단위 | C0 | 0 |
| 9 | `C1-121` | C0 + AF 표 사실 청크(모델 범위·각주 본문·`table_row`, 슬롯 400자) | C1(2,707) | 72청크(완료) |
| 10 | `C1C2-121` | C1 + 중복 제거 + F08 | C1 | 〃 |
근거 전용 단위(F08/F09/F11)는 색인에 없고, 인용은 같은 문서·쪽의 색인 청크(앵커)로 치환된다(`af_ultimate/citation.py`; `convert.valid_citation_chunks` 와 호환, 325/325 단위 검증).

## 2. 데이터·색인 준비 (커밋되지 않음 — 담당자 A 가 비공개로 전달 / 직접 생성)
공식 PDF·청크·색인·캐시·평가표는 이 PR 에 없다. 작업 폴더 `$W` (= `.cache/b2-chunk-optimization` 구조)가 필요하다.
| 필요한 것 | 위치(`$W` 기준) | 만드는 법 |
|---|---|---|
| 도구 사본 | `tools/` | `af_ultimate/tools_local/*.py` 를 복사 |
| D0 청크(SHA `68b2adc8…`, 1,108) | `D0-baseline/chunks.jsonl` | 기존 인제스트 결과 |
| AF 데이터·AF-07d 청크/색인 | `af/p2/data/…`, `hybrid/af_p2/AF-07d/` | A 전달(재생성: `af_pkg`) |
| 캐시(질의 임베딩·질문 분해) | `hybrid/query_embeddings.json`, `hybrid/rewrite_cache.json` | A 전달 |
| 오프라인 캡처 | `af_ultimate/capture/capture_AF-07d.json` | `python -m af_ultimate.capture --arm AF-07d --out …` |
| C0 청크 | `data/processed/chunks_sub400o3p_tf.jsonl` (SHA `8c7ddcba…7e88fc`) | C 담당자 전달 |
| C0 색인 | `data/index.sub400o3ptf/` (86배치, 1536차원) | C 담당자 전달 |
| C1 청크 | `data/processed/chunks_c1.jsonl` (SHA `2a77ee13…99d6`) | `python -m af_ultimate.tablefacts_af <out>` 후 `python -m af_ultimate.build_c1_chunks <C0청크> <표사실> <출력>` |
| C1 색인 | `data/index.c1/` | `python -m brag.retrieve.build_index --config configs/experiments/AF_C1_aftf.yaml --reuse-index data/index.sub400o3ptf --reuse-chunks data/processed/chunks_sub400o3p_tf.jsonl --index-dir data/index.c1` (72청크만 임베딩, 약 $0.0002) |
환경: `AF_WORK=<$W 절대경로>`, `PYTHONPATH=src;.`, 실제 호출 시 `OPENAI_API_KEY`(본인 환경에서만 설정, 출력·커밋 금지). 선택: `AF_OPS_INDEX`, `AF_MOCK100_CSV`(MOCK100 평가표).

## 3. 실행 (PowerShell, 이 브랜치 소스로 **모든 팔을 같은 코드**에서 실행)
```powershell
$env:AF_WORK = "<$W>"; $env:PYTHONPATH = "src;."; $PY = "<venv>\Scripts\python.exe"
$env:AF_ULT_SESS_ROOT = "$env:AF_WORK\af_ultimate\live_sessions"   # 세션별 executor_out 이 그 아래 격리됨
# 0) 계획만(API 0): 예상 비용·호출·상한 검증
& $PY -m af_ultimate.live_run --arms AF-07d C0-121 --qids T-023 T-022 T-009 T-013 T-010 --max-usd 0.03 --max-calls 200
# 1) 무료 mock(키 불필요): 연결·인용 계약 확인
& $PY -m af_ultimate.live_run --mock --approve-live --session MOCK --arms AF-07d C1C2-121 --qids T-023 T-022 --max-usd 0.05 --max-calls 100
# 2) 실제 Stage 1 (대표 5문항 × 후보): 팔은 한 터미널에 최대 2~3개, C 계열(7~10)은 팔마다 자동 분리 호출
& $PY -m af_ultimate.live_run --arms AF-07d AF-ULT-LITE AF-U1-LITE-SEL --qids T-023 T-022 T-009 T-013 T-010 --max-usd 0.05 --max-calls 250 --session S1A --approve-live
& $PY -m af_ultimate.live_run --arms C0-121 C2-121 C1-121 C1C2-121 --qids T-023 T-022 T-009 T-013 T-010 --max-usd 0.05 --max-calls 250 --session S1C --approve-live
# 3) DEV40 (터미널 4개 권장, 세션 이름·팔 분할은 아래 그대로; 각 --max-usd 0.15 --max-calls 750)
#    P1: AF-07d AF-ULT-ACC / P2: AF-ULT-BAL AF-ULT-LITE / P3: AF-U1-LITE-SEL AF-U1-BAL-SEL / P4: C0-121 C2-121 / P5: C1-121 C1C2-121
& $PY -m af_ultimate.live_run --eval dev40 --arms <팔 둘> --rounds 1 --max-usd 0.15 --max-calls 750 --session DEV40-Px --approve-live
# 중단·재개(완료 문항 재호출 없음, 같은 키 2회 실패 시 사람 확인까지 중단)
& $PY -m af_ultimate.live_run --resume DEV40-Px --approve-live
```
세션 산출물: `<세션>/{summary.json(DEV30·ADD10 분리 집계), checkpoint.jsonl, failures.jsonl, raw_responses.jsonl, executor_out/}`. **병렬 실행기 오류 수정 포함**: 이전 버전은 실제 실행이 공유 `af_generation` 을 써서 병렬 세션이 서로의 실행 폴더·호출 수를 집계했다(예: AF-07d 실제 266호출이 797로 집계되어 상한 중단). 이제 세션별 `executor_out`, 팔 불일치 폴더 흡수 차단, `incident_repair` 복구 도구, 회귀 시험(`tests/test_parallel_isolation.py`)이 있다.
채점은 기존 블라인드 채점 절차(팔 이름 가림)를 쓴다. AI 채점은 잠정이며 공식 점수가 아니다. STRUCTURE-100 은 Gold 미승인(`DRAFT_NOT_APPROVED`)이라 실행하지 않는다. ADD10 은 draft Gold → 분리·잠정 표기.

## 4. 결과 구분
### 4-1. 실측 (실제 API 호출, DEV40 1회, 진행 중 중간 집계 — **정확도는 아직 채점 전**)
| 팔 | n | 거부 | LLM tok/q (입력+출력) | 임베딩 tok/q | $/q | 호출/q | P95 지연 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| AF-07d | 40 | 4 | 4,754 | 144 | 0.000632 | 6.7 | 8,445 |
| AF-ULT-ACC | 5* | 1 | 4,619 | 138 | 0.000610 | 6.6 | 7,374 |
| AF-ULT-BAL | 40 | 4 | 4,201 | 145 | 0.000578 | 6.7 | 8,199 |
| AF-ULT-LITE | 32* | 3 | 3,755 | 139 | 0.000525 | 6.8 | 7,245 |
| AF-U1-LITE-SEL | 40 | 5 | 3,515 | 143 | 0.000502 | 6.6 | 8,031 |
| AF-U1-BAL-SEL | 40 | 5 | 3,835 | 146 | 0.000531 | 6.7 | 8,485 |
| C0-121 | 40 | 5 | 3,745 | 141 | 0.000463 | 6.7 | 7,975 |
| C2-121 | 40 | 3 | 3,690 | 146 | 0.000465 | 7.0 | 9,388 |
| C1-121 / C1C2-121 | — | — | 미실행 | | | | |
(*부분: ACC 는 Stage 1 5문항 재사용·나머지 미실행, LITE 는 8문항 남음.) 문항 수가 달라 토큰 평균은 같은 qid 로 맞춰 다시 비교해야 한다. **AF 팔 실측은 병합 기준 소스(d80561c)에서 실행**되었고 C 계열은 #121 소스(6b4fa98)에서 실행되었다 — 이 브랜치는 모든 팔을 #121 소스로 통일하므로 재실행 시 값이 달라질 수 있다(미검증). 거부 수는 정답 여부와 무관한 상태값이다.
### 4-2. 오프라인 진단 (캐시 replay, 185문항 개발 검증셋, API 0 — 실제 정확도 아님)
| 구성 | 검색 MRR | Hit@5/8 | 컨텍스트 tok/q | 사실 회수 | 절차 단계 | 기준 대비 나쁜 문항 |
|---|---:|---|---:|---:|---|---:|
| AF-07d | 0.7926 | 169/175 | 4,225 | 0.838 | 247/269 | 0 |
| U0 ACC / BAL / LITE | 0.7926 | 169/175 | 3,869 / 3,714 / 3,425 | 0.838 | 247/269 | 0 (17개 구성 모두 회귀 0) |
| C0 재현(캐시된 질문 분해 사용) | 0.7349 | 162/171 | 3,453 | 0.803 | 238/269 | 23 (vs AF-07d) |
| U1 LITE+줄선택(번호 단계 보존) | — | — | 2,773 | 0.838 | 247/269 | 1 |
| C1 표 사실(400자, **검색 프록시**) | — | — | 3,522 | 0.817 | 238/269 | 0 (vs C0) |
| C2 중복 제거 + F08 | — | — | 3,323 | 0.803 | 238/269 | 0 (vs C0) |
| C1+C2 | — | — | 3,392 | 0.817 | 238/269 | 0 (vs C0) |
C1 의 새 표 사실 청크 검색 효과는 오프라인에 없다(프록시: C0 가 고른 칸을 같은 쪽·모델의 AF 청크로 대체).
### 4-3. 미검증 항목
Answer/Evidence 정확도 전부, C1·C1C2 의 실제 검색·생성, 로컬 리랭커와의 결합, 독립 홀드아웃·승인 Gold(없음 → 일반화 미검증), 반복 편차(독립 2회), 운영 VM 지연/메모리, C2 의 F12/F10 조각 ID 이식(미구현), 소스 트리 통일 효과.

## 5. 검증 요청
- **@lsh0555 (서현님, B)** — 검색 성능·로컬 리랭커 결합: (1) 같은 캡처에서 `python -m af_ultimate.c0 capture <out>` 후 `python -m af_ultimate.c0_compare <capture> <out>`(C0 재현)와 `rerank_contract` 시험으로 검색 MRR·Hit@k 재확인, (2) 로컬 AI 리랭커가 `rerank(query, hits, top_k) -> list[RetrievalHit]` 시그니처를 지키면 조립기·인용 계약이 그대로인지(`af_ultimate/tests/test_rerank_contract.py`), (3) F11·F12 는 순위 의존이므로 리랭커 교체 후 F12 확신 규칙 재측정, (4) 표 사실 청크 ID·사이드카 재매핑(`sidecar_remap.py`) 검토.
- **@hodumaru111 (성호님, C)** — C1·C1C2 실제 성능·운영 적용: (1) Stage 1 → DEV40 에서 C0 대비 Answer/Evidence/거부/토큰/P95, (2) `citation.finalize`(근거 전용 단위·관계 청크 인용 → 앵커 치환 + 최종 hits 덧붙임)를 API 서버 경로에 둘 수 있는지(코드 변경은 이 PR 에 없음), (3) 색인 크기·메모리·지연(1GB VM), (4) `build_tablefacts` 결함(모델 한정 공통 값 오귀속 3청크, 각주 본문 부재, 검증 전 출력 쓰기, `model_tag_source`) 반영 여부.
테스트: `$PY -m pytest tests -q` (저장소) 와 `$PY -m pytest af_ultimate/tests -q` 는 **따로** 실행(mock 시험이 임베딩·분해 함수를 프로세스 전체에서 바꿔 두 묶음을 한 번에 돌리면 `tests/` 일부가 실패). 데이터가 없으면 해당 시험은 skip.

## 6. 비교 양식 (팀원이 채워 댓글로 남김, 후보별 1행; 채점은 블라인드·같은 기준)
| 후보 | Answer 정확도 | Evidence 정확도 | Abstention(정상 거부) | False Answer(없는 근거에 답함) | False Refusal(있는 근거를 거부) | 전체 토큰(LLM+임베딩)/q | P95 지연 | 비고(데이터 세트·회차·소스 트리) |
|---|---|---|---|---|---|---|---|---|
| AF-07d | | | | | | | | |
| AF-ULT-ACC / BAL / LITE | | | | | | | | |
| AF-U1-LITE-SEL / BAL-SEL | | | | | | | | |
| C0-121 / C2-121 | | | | | | | | |
| C1-121 / C1C2-121 | | | | | | | | |
DEV30 과 ADD10(draft Gold, 잠정)은 분리해서 기입한다.

## 7. 알려진 결함
오프라인 회귀 0 ≠ 실제 정확도 회귀 0 · 중간 집계 표본 불균형 · 소스 트리 불일치(위) · U1 잔여 회귀 1문항(사실 줄이 예산 밖) · C0 재현은 캐시된 질문 분해 사용 · #121 표 사실 청크의 모델 오귀속·각주 부재(AF 표 사실로 보완, 검색 효과 미측정) · `tests/` 와 `af_ultimate/tests` 동시 실행 시 상호 오염 · 실제 공급자 응답 형식 변화는 실행기가 감지 시 중단.
