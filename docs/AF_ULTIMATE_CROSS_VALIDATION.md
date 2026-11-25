# AF Ultimate 및 #121 통합 후보 교차 성능 검증 (검증 전용 — main 병합·운영 배포 대상 아님)

운영 코드(`src/`)·운영 설정·기존 색인은 **수정하지 않는다**. 모든 후보는 `af_ultimate/` 의 런타임 훅(`RagPipeline._search_queries`·`generate_answer`·`answer` 패치)과 실험 설정으로만 동작한다. 공식 평가 문항·정답은 어디에도 쓰지 않았고, 개발 검증셋(DEV40, 185문항 캡처) 진단값은 일반화 근거가 아니다.

## 0. 한 번에 환경 구성 (권장)
```powershell
# PR #123 브랜치 체크아웃 루트에서. 데이터 패키지(ZIP 2개)는 팀 공유 드라이브에서 받아 폴더를 지정 (Git/Release 로 배포하지 않음: CONTRIBUTING §5)
. .\scripts\setup_af_ultimate.ps1 -PackageDir "<팀 공유 드라이브 폴더>"
```
Python·의존성 확인 → 패키지 SHA256·내부 manifest 검증 → 정확한 경로에 설치(기존 파일과 SHA 가 다르면 **덮어쓰지 않고 중단**, 이미 정상이면 생략) → `AF_WORK`·`PYTHONPATH`·`PYTHONUTF8`·`AF_ULT_SESS_ROOT` 설정 → 10개 후보 계획 + 무료 mock. **API 0회·신규 임베딩 0회**, 키는 읽지 않음. 패키지: `BROTHER_RAG_PR123_TEAM_DATA_CORE.zip`(청크·색인·AF 데이터·설정), `…_OPTIONAL_CACHES.zip`(질의 캐시·캡처 — 팀 개발/모의 세트 질문 포함, 공식 세트와의 비혼입을 증명할 수 없어 **팀 승인 후에만** `-IncludeCaches`). 계획·mock 에는 캐시가 필요 없다. 이후 §3 의 실제 실행 명령은 그대로.

## 0-1. 비교 기준 구분 (C 검토 반영)
- **최종 제출 구성은 #122 `xrr20_k5_mx`(main `2072370`, 로컬 cross-encoder 리랭커)** 이며, 이 PR 의 10개 후보(AF 계열, 리랭커 전 #121 `6b4fa98` 기반 C0/C1/C2/C1C2)와 **다른 구성**이다. 표의 수치를 제출 구성과 직접 비교하지 않는다.
- C 보고 기준(k5_mx): 문항당 약 2.57k tok(서버 로그 total_tokens, 회차당 약 77k), P95 약 14.9초. 이 PR 의 BAL 4,345/q·LITE 3,912/q 는 이보다 토큰이 많아(약 +69%/+52%) Answer 상승분이 토큰 가감점을 넘는지는 **같은 DEV40·같은 채점으로 k5_mx 를 측정한 뒤** 판단한다. k5_mx 기준선 평가는 C 담당자가 수행한다(이 PR·환경 자동화는 중복 실행하지 않음).
- 이 PR 은 교차 검증 전용이며 main 병합·운영 배포 대상이 아니다. 로컬 리랭커 통합·실험 코드의 `src/` 전환은 범위 밖.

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

## 8. 운영 전환 전 후속 개선 항목 (C 검토, 이번 PR 범위 밖)
1. **런타임 몽키패치**: `hook.installed()`/`live.py` 가 `generate_answer`·`_search_queries`·`answer` 를 프로세스 전체에서 교체 → 서버 경로에는 켤 방법이 없음. 운영하려면 `src/` 의 `optimization.*` 옵션(기본 꺼짐)으로 이동.
2. **동시 요청 안전성**: `Recorder`(last_ids·assembled)와 `live.py` 의 `cur` 상태가 프로세스 단위 공유 → 요청이 겹치면 후보·인용 매핑이 섞일 수 있음. 요청 단위 상태(지역 변수·trace)로 이동 필요.
3. **usage 계약**: `capture.py`·`live.py` 가 openai SDK 메서드를 감싸는 부분은 실험 전용. 운영 경로는 `call_with_retry` → `LLMCall` 기록만 거쳐야 함(AGENTS 규칙) — 확인 필요.
4. **인용 계약**: `citation.finalize`(근거 전용 ID·관계 청크 → 원본 청크·쪽, hits 끝 덧붙임)가 API `evidence`·`retrieved_chunk_ids`·Hit@5 계산과 맞는지 서버 경로 테스트 필요.
5. **데이터 재현**: AF-07d 청크·색인 SHA 와 생성 스크립트(`af_pkg`)를 서버 PC 에서 재현 가능하게 정리.

## 부록 R. 로컬 리랭커 통합 후보 (exp/A-af-ultimate-local-rerank-integration, main 2072370 기준)

데이터는 위 CORE 패키지를 그대로 쓴다(신규 데이터·임베딩 없음). 리랭커 모델(BAAI/bge-reranker-v2-m3)은 각자 로컬 HF 캐시에 있어야 하며 실행 중 내려받지 않는다(`local_files_only`).
순서: ① `python -m af_ultimate.rr_preflight` (실패=중단, 하이브리드 대체 없음) → ② `r_study --stage run/analyze`(API 0) → ③ `R3-ADAPT-RR` → ④ BAL/LITE/ACC `-RR` vs `-K5` → ⑤ 승인 후 `--approve-live`.
`R0-K5MX` 기준선은 C 담당자가 실행하므로 중복 실행하지 않는다. 리랭커 실패 시 `live_run` 은 `RerankAbort` 로 중단·`--resume` 가능하다.
`hybrid_Hit@K`=검색 단계(조립 전) 정답 쪽 포함, `variants.hit/full`=최종 컨텍스트(조립·압축 후) 기준이며 서로 다를 수 있다(`r_study.json` 의 `definitions` 참고). 내부 지표는 공식 Evidence 점수가 아니다(근거 있는 문항의 부당 거부는 Evidence 0점으로 별도 채점).

## 부록 F. F14 근거 보존 (exp/A-af-phase3-evidence-preservation, 로컬 실험 — 옵트인, 기본 비활성, 조건부 유지·미채택)

**데이터 사용 범위(정정)**: 새 분석·실행은 저장소 `eval/dev_team.jsonl` 의 팀 DEV30 중 정답 근거가 있는 **27문항**만 쓴다(30문항 중 근거 없음 3 제외). 교수자 공개 DEV_PUBLIC10(근거 있는 8)은 개발용 공개 문항이나 명시적 사용 승인 기록을 찾지 못해 제외했다. 초안·홀드아웃·탐침·MOCK100 등 승인 확인 불가 150문항(185−35)은 사용하지 않으며, 이 문항이 섞인 이전 집계(185문항 수치, 35문항 수치)는 **검증된 성능 지표·후보 선정 근거에서 제외**한다(기록 파일은 삭제하지 않음). OPTIONAL_CACHES(질의 캐시·캡처)는 매니페스트상 '팀 승인 후에만' 설치 대상이며 공식 세트 비혼입을 증명할 수 없다.

- 진단(DEV30 27문항): 검색 Top5 정답 쪽 Hit → 최종 컨텍스트에서 탈락 2문항(T-008, T-028), 신규 회수 0. 조립 단계(F10/F12/F13)의 탈락은 0이고, 손실은 조립 이전(파이프라인 `doc_coverage.into_context` 슬롯이 검색 5위 근거를 밀어냄)에서 발생했다.
- F14: 검색 상위 K 밖에서 들어온 슬롯이 상위 K 근거를 밀어낸 경우, ①질문 모델 커버리지가 줄지 않고 ②밀려난 근거가 질문 모델에 적용되며 ③글자 수가 늘지 않을 때만 되돌린다(신규 검색·LLM·임베딩 0, Gold·qid 미사용). `Assembler(..., {"F14"})`, `assemble(..., ranked_ids=검색 순서)`.
- 재현(API 0): `python -m af_ultimate.e_trace <r_study 폴더> <출력.json> --flags EP0,EP1 --compare EP0,EP1` (EP0=LITE, EP1=LITE+F14, EP2/3=ACC, EP4/5=BAL). 실제 생성 평가용 팔: `EP1-LITE-F14`, `EP3-ACC-F14`, `EP5-BAL-F14`.
- DEV30 27문항 진단: Hit/Full 23→25(개선 2, 악화 0), 핵심사실·사실 변화 없음, 절차 28→35(2문항이 전부), 모델 오귀속·인용 앵커 오류 0. 표본이 매우 작아 일반화 불가.
- **알려진 한계**: (1) `doc_coverage` 는 빠른 설정 가이드(QSG)처럼 작은 문서가 큰 설명서에 밀리지 않게 하는 **문서 커버리지** 보장인데, F14 는 모델 커버리지만 보고 슬롯을 되돌려 QSG 근거를 제거할 수 있다. 개발셋의 정답 근거는 전부 설명서(inkjet_ko/laser_ko)이고 QSG 정답 문항이 없어 이 위험을 **측정하지 못했다**. (2) 각주·조건 슬롯, 복합 질문의 요구사항 단위, 밀려난 근거의 중복·무관 여부는 판단하지 않는다(`KnownRisks` 특성화 시험). (3) 예산은 '글자 수 불증가'이며 실제 토큰 예산과 같지 않다: 컨텍스트 토큰 상한 계약은 코드에 없고(`top_k_final` 개수뿐) 토큰은 `(글자+90)×0.72` 추정치다. F14 단계는 입력 글자 수를 늘리지 않지만 이후 F10·F12 상호작용으로 EP1 최종이 EP0 최종보다 큰 문항이 1문항(+98 tok 추정) 있었다.
