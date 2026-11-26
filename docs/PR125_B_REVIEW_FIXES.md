# PR #125 — B 독립 검증 결함 6건 수정 인계 (A → B)

기준: PR #125 `d32dca9`. 수정 브랜치 `fix/A-pr125-b-review` (커밋은 아래 §2). 운영 청크·색인·Gold·`schemas.py`·`metrics.py` 불변, 유료 API·모델 다운로드 0회.
**실제 cross-encoder 는 작성자 PC 에서 실행하지 못했다**(Windows 애플리케이션 제어 정책이 torch DLL 차단) → 재정렬 관련 시험은 모두 합성 재정렬기(`rerank_fake`, 토큰 겹침)로만 확인했다. 실제 모델 동작은 B 환경에서 확인 필요.

## 1. 결함별 원인과 수정
| # | 증상(B 보고) | 원인(코드) | 수정 |
|---|---|---|---|
| 1 | T-012 에서 `r_study --stage run` 전체 중단 → `analyze`·`r_adaptive` 연쇄 실패 | `r_study.run_variant` 가 `local_rerank_ok is not True` 를 모두 실패로 처리. 파이프라인은 후보 ≤ K 면 재정렬을 설계상 생략하고 키를 남기지 않음(None). T-012: 모델 필터 뒤 후보 5 = K 5 | `af_ultimate/rr_status.py` 로 상태 분류(§3). 정상 생략은 검색 순위 보존 후 계속, 실제 실패(False=fallback)만 중단. 문항별 `rr_status`·`rr_skip_reason`·`n_candidates` 기록, 변형별 상태 집계 `run_meta.rr_status`, 지연은 실제 실행만 집계. `analyze`·`r_adaptive` 는 run 결과가 없으면 원인을 알리고 멈춤. live 경로도 trace 에 `af_rr_status` 기록 |
| 2 | `rr_preflight.py:75` HF 캐시 경로 | `cache_dir=HF_HOME` 을 그대로 넘김 → HF 는 `HF_HOME/hub/models--…` 구조라 모델을 못 찾음 | `af_ultimate/hfcache.py`: 우선순위 `--hf-cache` > `AF_HF_CACHE` > `HF_HUB_CACHE` > `HF_HOME/hub` > `~/.cache/huggingface/hub`. 가장 우선 지정값 하나만 사용(몰래 다음 순위로 넘어가지 않음). HF_HOME 형태를 줘도 `hub` 를 찾고 `hub/hub` 로 잇지 않음. 스냅샷 없으면 **BLOCKED(종료코드 2)**, torch 를 불러오기 전에 판정, 내려받지 않음 |
| 3 | 작성자 PC 경로 하드코딩 | `r_study.py`(`C:/dev/brag-a-rr-env/hf`·`site`), 데이터 패키지 `tools/bm25_compare.py`(`brag-a-af-integration`·`brag-main`·`brag-tagging-trial-v1`), `ctx121.py`, `integ121_data_check.py` | 평가셋은 `af_ultimate/evalsets.py`(저장소 상대 경로 + `AF_EVAL_DIR`)로 읽고 `capture.load_items`·`ablate.load_meta` 가 이를 사용(패키지의 `tools/bm25_compare.py` 는 더 이상 실행하지 않음). `AF_RR_SITE`·`AF_INTEG121` 은 지정할 때만 사용. 저장소 사본 `af_ultimate/tools_local/bm25_compare.py` 도 같은 방식으로 수정. 하드코딩 재발 방지 시험 추가 |
| 4 | `setup_af_ultimate.ps1:136` 모델 로딩 진행 표시(stderr)로 초기화 중단 | Windows PowerShell 5.1 은 `$ErrorActionPreference='Stop'` 에서 `2>&1` 로 받은 stderr 한 줄을 오류로 보고 멈춤(종료코드 0 이어도) — 작성자 PC 에서 재현(`RemoteException`) | `Invoke-Py`: 실행 동안만 `Continue`, 성공은 **종료코드 + 결과 파일**(`rr_preflight.json` 의 `pass`)로만 판정, stderr 내용은 출력에 합쳐 보존. 사전 점검 전 이전 결과 파일 삭제(이전 PASS 재사용 방지), BLOCKED(2)·FAIL 구분. `-SkipPlan` 이 R 팔 계획에도 적용되도록 수정 |
| 5 | Windows `rss_mb` 가 0 | `GetCurrentProcess()` 의사 핸들(-1)을 ctypes 기본 32비트 int 로 넘겨 64비트에서 잘못된 핸들 → `GetProcessMemoryInfo` 실패, 반환값 미확인 → 0 으로 채워진 구조체를 읽음(작성자 PC 재현: 0.0) | `af_ultimate/procmem.py`: `argtypes`/`restype` 지정, 실패 시 `None`(`status: UNAVAILABLE`) — 0 과 구분. `rss_mb`(현재 작업 집합)와 `peak_rss_mb`(최대)를 다른 지표로 기록. 기존 `rss_mb_peak`(실제로는 현재값) 명칭 오류 수정. 신규 의존성 없음 |
| 6 | 185문항 오프라인 데이터 재현 불가 | 평가셋 파일이 작성자 PC 의 다른 작업 트리·실행 폴더에 흩어져 있고 MOCK100 평가표는 비공개 | 평가셋 프로필·해시·누락 점검(§5). P44 프로필용 팀 패키지 `BROTHER_RAG_PR125_TEAM_EVAL_P44.zip` |

## 2. 변경 파일
신규: `af_ultimate/rr_status.py`, `hfcache.py`, `procmem.py`, `evalsets.py`, `tests/test_pr125_fixes.py`, 이 문서.
수정: `af_ultimate/r_study.py`, `r_adaptive.py`, `rr_preflight.py`, `live.py`(trace 상태 기록), `capture.py`·`ablate.py`(평가셋 로더), `ctx121.py`, `integ121_data_check.py`, `tools_local/bm25_compare.py`, `scripts/setup_af_ultimate.ps1`.

## 3. 재정렬 상태 규칙 (`rr_status.classify`)
| 상태 | 조건 | 처리 |
|---|---|---|
| `ok` | `local_rerank_ok=True` | 재정렬 효과·지연 집계 대상 |
| `failed` | `local_rerank_ok=False`(예외 → 검색 순위 fallback) | **중단**. 재정렬 결과로 기록하지 않음 |
| `skipped_le_k` | 키 없음 + 모델 필터 뒤 후보 1..K(`trace.k_final` 우선) | 정상 생략. 검색 순위 그대로, 검색·근거 지표 유효, 다음 문항 계속 |
| `skipped_empty` | 후보 0 | 근거 없음·빈 후보. 계속 |
| `unmeasured` | 키 없음 + 후보 > K(시간 초과 등) 또는 trace 에 후보 정보 없음 | 성공·실패 어느 쪽으로도 세지 않음. 기록 후 계속, `analyze` 의 `rerank_effect_n`(ok 만)에서 제외 |
| `disabled` | 재정렬을 쓰지 않는 변형 | — |

## 4. 실행 방법 (Windows PowerShell 5.1)
```powershell
cd <PR #125 체크아웃>
# 데이터: CORE(필수) + OPTIONAL_CACHES(질의 캐시, 팀 승인분) + EVAL_P44(DRAFT10). 패키지 SHA 는 스크립트가 대조
.\scripts\setup_af_ultimate.ps1 -PackageDir <팀 공유 폴더> -IncludeCaches -IncludeEvalP44 -EvalProfile P44 -RerankPreflight -HfCache <hub 또는 HF_HOME 폴더> -SkipMock
#   리랭커 사전 점검: 0 PASS / 1 FAIL / 2 BLOCKED(모델 캐시 없음, 내려받지 않음) — PASS 가 아니면 이후 단계 안 함
$env:AF_WORK=".cache\b2-chunk-optimization"; $env:PYTHONPATH="src;."; $env:PYTHONUTF8="1"; $env:AF_EVAL_PROFILE="P44"
$PY=".venv\Scripts\python.exe"; $OUT="$env:AF_WORK\af_r_p44"
& $PY -m af_ultimate.evalsets check                       # 누락·해시 불일치가 있으면 종료코드 2
& $PY -m af_ultimate.rr_preflight "$env:AF_WORK\rr_preflight.json" --hf-cache <폴더>   # 실제 cross-encoder 활성화 확인(1회)
& $PY -m af_ultimate.r_study $OUT --stage run --hf-cache <폴더>   # API 0, 실제 모델
& $PY -m af_ultimate.r_study $OUT --stage analyze
& $PY -m af_ultimate.r_adaptive $OUT
```
- 캐시 경로: `--hf-cache`/`-HfCache`/`AF_HF_CACHE` 에 hub 폴더(…\hub) 또는 HF_HOME 폴더 어느 쪽이든 지정. `run_meta.json.hf_cache` 에 실제 사용 경로와 출처가 남는다.
- 실제 재정렬 확인: `run_meta.json` 의 `reranker` 가 `BAAI/bge-reranker-v2-m3 (cpu)` 이고 변형별 `rr_status.ok > 0`, `rerank_calls == rr_status.ok`. `FAKE (…)` 이면 합성(측정 아님).
- 흐름만 점검(모델 없이): `r_study $OUT --stage run --fake-reranker` — 결과를 성능으로 해석하지 말 것.
- PowerShell 7: 같은 스크립트를 쓰도록 작성했으나 **작성자 PC 에 PowerShell 7 이 없어 미검증**.

## 5. 평가셋 프로필 (`af_ultimate/evalsets.py`)
| 프로필 | 구성 | 평가 가능 문항 |
|---|---|---|
| **P44** (B 임시) | DEV30 정답형 27 + DEV_PUBLIC10 8 + DRAFT10 9 | 44 |
| P185 (기존) | 위 + SPLIT 7 + TAG_PROBES 20 + MOCK100 90 + OPUS_HOLDOUT15 15 + V4_HOLDOUT_B 9 | 185 |

평가 가능 = `answerable` 이고 `gold_evidence` 가 있는 문항(근거 없음 문항은 Hit/Full 분모에서 제외: DEV30 3, DEV_PUBLIC10 2, DRAFT10 1, TAG_PROBES 4).
`run_meta.json` 에 `eval_profile`·`items`·`items_digest`(set:qid 목록 해시) 기록 → **프로필·digest 가 다르면 수치를 직접 비교하지 않는다**(기존 185문항 결과와 P44 결과 포함).

185문항 재현에 필요한 파일(SHA-256 전체):
| 세트 | 파일 | SHA-256 | 공유 |
|---|---|---|---|
| DEV30 | `eval/dev_team.jsonl` | ac2e9ef1ce7cc8fba3ac576bd02470d0a8fdfb8f06fb131a583aa3c439baff57 | 저장소 |
| DEV_PUBLIC10 | `eval/dev_public.jsonl` | 3dc04e92e27ef9597a02304fa1d746a345c371b488275c521319ecf8c1c7471d | 저장소 |
| DRAFT10 | `dev_team_add10_issue49.draft.jsonl` | 0809675ca21774250b4aae367aa55e3933d413dd0c80d70d3d2381405542cf2a | 팀 패키지 EVAL_P44 |
| SPLIT_T007_T022 | `diag_set.jsonl` | 576b09860748759339897cabcc391d1623ee8bdf432a8a70ab2f44cfe0a72ee0 | 보유자만(미패키징) |
| TAG_PROBES | `tagging_probe_questions.jsonl` | f8cf192a82e04d5dc0c5d32a5d1376b0a411e95cd4b985e01e0941ffe3b69eb5 | 보유자만(미패키징) |
| OPUS_HOLDOUT15 | `OPUS_HOLDOUT_15.draft.jsonl` | e54b7275e0ac885cb5ef0b9f79d8f1afbe2ffdaba5d4744fa6d18dd7f0936b72 | 독립 Holdout — 접근 권한 유지, 미패키징 |
| V4_HOLDOUT_B | `V4_HOLDOUT_B.draft.jsonl` | 04cd70c3f861f10c4126d0e07a5800f0700631df78d8fc78c452ea62b4533c7a | 독립 Holdout — 접근 권한 유지, 미패키징 |
| MOCK100 | 비공개 평가표 CSV(`AF_MOCK100_CSV`) | **기준 해시 미등록 — 작성자 PC 에도 원본 없음** | 비공개 |

**누락**: MOCK100 평가표 원본(작성자 PC 에 없음, 기존 185 결과는 당시 원본으로 만든 것). 새 문항으로 대체하지 않았다. 따라서 P185 는 현재 누구도 그대로 재현할 수 없고, P44 가 재현 가능한 프로필이다.
평가셋 폴더: `AF_EVAL_DIR`(기본 `$AF_WORK\evalsets`). 저장소 밖 파일은 위 이름 그대로 이 폴더에 둔다. 누락·해시 불일치는 평가 시작 전에 목록으로 안내하고 멈춘다.
팀 패키지: `BROTHER_RAG_PR125_TEAM_EVAL_P44.zip` SHA-256 `c4b6f2e5a5bf9acb716aa98fa8638b7cb5816d63a71be55256b004554b0f4951` (DRAFT10 1개 파일, 팀 내부 전용). 공식 Hidden·비공개 정답·Holdout·MOCK100 미포함.

## 6. 순서
무료 mock(`setup … -SkipPlan` 없이 기본 mock) → 오프라인 분석(§4, API 0) → 승인 후 유료 생성 평가(`live_run … --approve-live`, 계획 모드 먼저).

## 7. 시험 결과
작성자 PC(Windows 11, Windows PowerShell 5.1.26100, Python 3.12), API·다운로드 0회:
- 수정 전 재현: ① `d32dca9` 코드 + 합성 재정렬기로 `[중단] 로컬 리랭커 미적용(local_rerank_ok=None) qid=T-012` ② `rr_preflight.rss_mb()` = 0.0 ③ PS 5.1 에서 stderr 진행 표시 한 줄로 `RemoteException` 발생(종료코드 0).
- 수정 후: `tests/test_pr125_fixes.py` 21건 PASS(상태 분류 6·T-012 재현/실패 중단 2·HF 캐시 4·하드코딩 1·PS 5.1 2·메모리 2·평가셋 4). T-012 = 후보 5 = K 5 → `skipped_le_k`, 다음 T-013 `ok`.
- 종단 실행(P44, `--fake-reranker`): `r_study run`(7변형, 약 4분) → `analyze` → `r_adaptive` 모두 완료. C0_k5 `ok 42 / skipped_le_k 2`, C0_k8 `31/13`, C0_k10 `24/20`, AF_k5·k8 `ok 44`, `rerank_calls == ok`. RSS 263~374MB(0 아님). **합성 재정렬이라 성능 수치는 의미 없음.**
- `af_ultimate/tests` 전체: **77 PASS / 4 SKIP / 0 FAIL** (B 보고 45/15 → SKIP 11건 해소):
  - `test_pipeline_hook` 6건: 이전 실행 산출물(`live_AF-07d.yaml`) 요구 → `capture.build` 가 실행기와 같은 방법(기본 설정 + 팔 데이터 경로)으로 설정을 만들어 실행됨.
  - `test_ctx121` 1건: 작성자 PC 경로로 #121 소스 유무를 판단 → 현재 소스의 `brag.generate.select` 로 판단해 실행됨.
  - `test_c1c2` 4건: `af_c0/capture_C0.json`(파생 산출물, 패키지에 없음) 요구 → `AF_EVAL_PROFILE=P44 python -m af_ultimate.c0 capture $AF_WORK\af_c0\capture_C0.json`(API 0, 약 1분)으로 만들면 실행됨.
  - **남은 SKIP 4건 `test_tablefacts_af`**: `af_ultimate/integ121/chunks_tablefacts*.jsonl` 은 공식 PDF 원본으로 #121 표 사실을 다시 만들어야 해서(원본 PDF 는 패키지·저장소에 없음) 정당한 SKIP.
- 저장소 `tests/`: 776 PASS / 1 SKIP. ruff check·format 통과.
- 불변성: `setup_af_ultimate.ps1 -CheckOnly -IncludeCaches` 로 설치된 CORE·OPTIONAL 파일 전부 매니페스트 SHA 일치. `src/`·`eval/`·`data/`·`configs/` 변경 없음.

## 8. 남은 문제·미검증
- 실제 cross-encoder 실행(순위 변화·지연·메모리·`ok` 비율) — 작성자 PC 정책 차단, B 환경 필요.
- PowerShell 7 호환 — 미검증.
- P185 재현 — MOCK100 원본 부재로 불가.
- 데이터 패키지(CORE)에 들어 있는 `tools/bm25_compare.py` 는 예전 하드코딩 사본 그대로(이제 코드가 실행하지 않음). 패키지 재발행은 하지 않았다.
- `unmeasured`(후보 > K 인데 실행 안 됨)는 계속 진행한다. B 환경에서 0건이 아니면 원인(시간 초과) 확인 필요.

## 9. 후속 감사 — 적응형 K 상한·생성 근거 예산 (`fix/A-adaptive-k-audit`, 로컬)

**평균 k=9.05 (확정, P44 합성 재정렬 run 재현)** — 오프라인 `r_adaptive` 의 C0 결과만의 문제.
1. 상한을 `kmax=8` 대신 `len(trace.context)` 로 썼다. local_rerank 를 켠 C0 파이프라인은 `trace.context` 에 사양 행 보충 칸(extra_rows, 최대 2)도 넣어 상한이 최대 10.
2. 보충 칸을 주 근거처럼 뒤에서 잘라 θ가 낮으면 보충 칸이 먼저 빠지고(근거 손실), θ=1.0 이면 주 8 + 보충 2 를 'k'로 셌다. 수정 후 θ=1.0: 선택 K 평균 7.61(최대 8, 초과 0), 최종 생성 근거 평균 **9.05** → 9.05 는 '선택 K'가 아니라 '최종 생성 근거 수'.
3. 별도 결함: `r_study.units_c0` 가 보충 칸을 두 번(전문 + 줄 선택본) 넣어 C0 추정 토큰을 문항당 약 318(8~13%, 44문항 중 33) 부풀림. **local_rerank 를 켠 run 에서만**(하이브리드 전용 run 은 `trace.context` 에 보충 칸 없음) → B 의 실제 cross-encoder run 의 R0/R1/R2 C0 추정 토큰은 과대, Hit·Full 영향 없음.
- 근거: `src/brag/pipeline.py` 는 local_rerank 가 있을 때만 보충 칸을 붙인 뒤 `trace.context` 를 다시 쓴다 → 같은 필드의 뜻이 구성에 따라 달라짐(src 미변경, C 확인 필요).
- AF-07d 경로·live `R3-ADAPT-RR` 은 영향 없음(보충 칸 없음, live 는 `min(kmax, len(units))`).

**수정**: `r_adaptive` 주 근거에만 적응형 K(상한 8)·보충 칸은 K 밖 유지·따로 집계, `choose_k` 는 근거 수보다 큰 K 를 돌려주지 않음, `units_c0` 보충 칸 1회, live 적응형 팔 trace 에 `af_adaptive_k`(설정 kmin·kmax·θ, 조립 단위 수, 선택 K, 파이프라인 근거 수, 실제 생성 근거 수) — 생성 입력 불변.
**도구**: `python -m af_ultimate.k_audit <r_study 폴더> [출력]` (단계별 개수, A0~A4), `python -m af_ultimate.llmops_audit <출력> --sessions <세션…> [--work-af-generation …] [--graded …]` (문항별 `llmops_metrics.v1` JSONL + 팔별 요약, 실측·태그·본문·휴리스틱·Gold 구분).

**B 실측(d32dca9, DEV40 1회) 반영**: R3-ADAPT-RR '근거 수 8 고정'은 9.05 와 **다른 원인 후보**. live 경로에서 `trace.context` 는 적응형 자르기 **전**(파이프라인 근거 8), 실제 생성 근거는 `trace.af_ultimate_context`(무료 mock 7문항: 8 / 5). B trace 의 `af_ultimate_context` 길이가 5~8 로 다르면 표기 차이, 모두 8 이면 실제 미적용 결함 — **B trace 확인 전 미확정**. 지연 11.1초 vs K5 4.1초는 K5 팔에 재정렬이 없어(20쌍 약 2.3초) 같은 조건 비교가 아님 → 재정렬 팔(`R1-BAL-RR` 등)과 비교 필요.

**LLMOps (기존 실측 DEV40 400기록, 10팔×40, A 잠정 채점)** — `token_source=measured` 만 실측:
- 호출: 모든 팔 문항당 2회(rewrite 1 + generate 1), 재시도·오류·검증 호출 0 → 반복 호출 후보 없음. 임베딩 호출은 `llm_calls` 밖(채점표 `emb`).
- **rewrite 출력 토큰**: AF 6팔 약 245/호출(40문항 9.0k~10.2k) vs C 4팔 약 48/호출(1.9k~2.0k) — AF 기본 설정의 rewrite 추론 effort 차이(k5_mx 는 none). 문항당 약 200 출력 토큰 절감 후보(정확도 영향 미측정).
- 문항당 실측 토큰: AF-07d 4,754 / ACC 4,392 / BAL 4,201 / LITE 3,767 / U1-LITE 3,515 / U1-BAL 3,835 / C0 3,745 / C1 3,695 / C2 3,690 / C1C2 3,614. 상위 10% 평균: AF 계열 5.9~6.9k, C 계열 4.2~4.6k.
- 생성 근거 수(실측 ID): AF-07d 8, LITE 5.6(최대 8), ACC 7.3·BAL 7.1(최대 13 — F08/F09 확장 포함), C 계열 9.6~10.3(주 8 + 보충 칸).
- 줄 중복률(본문): AF 8~11%, C 12.6~13.6%(겹침 3줄 조각 + 사양 행). 같은 ID 중복 0.
- 대상 외 모델 혼입(태그): C0 6문항 7단위, C2 9문항 10단위, 나머지 0.
- 질문 핵심어 없는 근거(검수 후보, 휴리스틱): AF-07d 22, LITE·ACC 9, BAL·U1-BAL 6~8, C 0~3.
- 필수 사실(Gold, 36 정답형): Full(AND) 34~36, 핵심 사실 회수 C 0.79~0.80 / AF 0.60~0.70 **[SUPERSEDED: 아래 '본문 사전 ID 충돌 정정' — AF 는 0.85~0.89]** — **ACC·BAL·U1-BAL 은 근거 전용 단위 56~60개 본문을 찾지 못해 하한값**.
- 호출별 정확도 기여도·cached input tokens: **UNMEASURED**(호출 단위 제거 실험·공급자 보고 없음).

**A0~A4 (P44, 같은 run·순서, 하이브리드 순서/합성 재정렬 — 실제 성능 아님)**: A1(수정)은 C0 에서 A0 대비 Full +1~2·핵심 사실 +0.01~0.03(보충 칸 복원), 추정 토큰 +240/문항. A2(중복 보충 칸 제거) 6건 제거·−24 tok·회귀 0. A3(모델·숫자 보존) 발동 0. A4(유형별 최소 K) 핵심 사실 회귀 1·Full 회귀 1(AF) → 미채택. AF 는 A0=A1.

**V2·Evaluation Lab 요구사항**: ① 파이프라인 trace 에 `context_main`·`context_supplemental`·`context_final` 분리(현재 `trace.context` 의미가 구성마다 다름, C) ② 실행 기록에 단계별 `selected_k`·`final_context_count`·추정/실측 토큰 분리 저장 ③ `llmops_metrics.v1` 을 Evaluation Lab 수집 형식으로(문항×팔×회차) ④ 근거 전용 단위 본문을 trace 에 ID→본문 해시로 남겨 오프라인 재현(현재 unresolved) ⑤ rewrite effort 를 팔 설정에서 명시·비교(출력 토큰 5배 차) ⑥ 호출별 기여도 측정용 제거 실험 설계(유료, 승인 필요).

## 10. AF Ultimate V2 (`exp/A-af-ultimate-v2`, 로컬 — push·PR 보류) — 상태 PARTIAL_COMPLETE

**기준**: `eab1cdc`(Adaptive K 감사) + 로컬 F14 커밋 2건 cherry-pick(`bf287f4`·`3d4bdfb`, 충돌 없음). 새 청킹·임베딩·API·모델 0, 기존 결과 불변.
**BLOCKED**: `B_PR123_125_TRACE_PKG.zip` 이 Downloads 및 /c/dev·홈 폴더(깊이 4)에 없음 → SHA 기록 불가, R3-ADAPT-RR·R2-TOP10 trace(01~03)·AF-U1-LITE-SEL B 문항별(04)·FMT-20 H08~H10(05)·QSG 10문항(06) **전부 미확보**. FMT·QSG 효과와 B 실제 실패 사례(T-001 부당 거부 등)의 단계별 원인은 확정하지 않는다. B 가 전달하면 `llmops_audit`·`e_trace` 로 바로 이어서 분석 가능.

**재사용**: `rr_status`·`k_audit`·`llmops_audit`·`evalsets`·`af_adaptive_k`·F14(`assembler._f14`)·`e_trace`·`citation.AnchorIndex`.

**실제 증빙으로 확인한 것 (A 의 DEV40 실측 400기록, 기존 trace)**
- T-007(복합: 용지 종류·크기 + 본드지): A 의 AF 팔에서도 변동 — 질문 재작성(서브쿼리)이 실행마다 달라 정답 쪽(75·462)의 검색 순위가 3~4위 ↔ 상위 12 밖으로 흔들림(AF-U1-LITE-SEL·C0·C1 은 정답 쪽이 최종 근거에 없어 거부/오답, ACC·BAL 은 정답 쪽이 있고 핵심 사실 3/3 인데 일부 점수 낮음). → 검색 단계(재작성 변동) + 생성 단계 혼재. B 의 R-arm trace 와는 별개이며 B trace 확보 전 R-arm 원인 미확정. T-001(B 의 R3-ADAPT-RR 부당 거부)은 A 의 10팔 모두 정답·정답 쪽 포함 → A 데이터로는 재현되지 않음.
- 재작성 effort: AF 기본 설정(v8)은 `reasoning_effort: medium`(재작성 포함), C0 설정은 `rewrite: none` → 재작성 출력 245 vs 48 토큰(실측). 문항당 약 200 출력 토큰(≈5%) 절감 후보이나 **정확도 기여도 미측정이라 운영 변경하지 않음** — `V2-U1-LITE-RW0` 팔로 분리.
- ACC·BAL·C2 의 근거 전용 단위 본문 미조회(56~60개) 해결: `RelIndex.evidence_only_index()`(결정적 재생성, 충돌 ID 분리) → 미조회 0. 사실 회수 하한값 → 확정값 **[SUPERSEDED: ID 충돌 정정 전 수치]**: BAL 0.5976→0.6098, 단계 27→28/48, ACC 단계 25→26/48(나머지 불변). 본문 미확보를 실패로 세지 않음.

**구현(옵트인, 기본 비활성)**
- `FST`(`structure.py`): PDF outline 에는 사양 하위 표가 없고(사양 절 자식 0) 청크 `section_path` 는 3단계까지 → **기존 청크의 표 제목 줄('… 사양')을 쪽 순서로 읽어** 구조·순서 질문(순서·목차·구성·나열·하위 표)에만 '구성 순서' 단위를 추가. 잉크젯 사양 11개·레이저 9개 표 복원(본문은 청크 제목 줄과 쪽만, 요약·추정 없음), `…:96xxx` 근거 전용 단위(부분 앵커, 시험 통과). P44 44문항에서는 발동 0(구조 질문 없음) → 회귀 0, **효과는 FMT H08·H09 trace 없이는 UNMEASURED**(가설: 사양 절 표 순서 복원).
- `F14Q`: F14 에 질문 관련성 가드(슬롯이 밀려난 근거보다 질문 핵심어와 더 관련되면 유지 — 문서 커버리지·QSG 보호 시도).
- 팔: `V2-U1-LITE`(U1-LITE-SEL + F14 + FST), `V2-U1-LITE-Q`(+F14Q), `V2-U1-LITE-RW0`(V2-U1-LITE + 재작성 none).

**무료 비교 (P44, items_digest `bdf7dbdaed9b909a`, 하이브리드 순서·재정렬 없음 — 실제 성능 아님)**
| | Hit/Full | 핵심사실 | 절차 | 토큰/q | 회귀 |
|---|---|---|---|---|---|
| EP0 LITE | 39/39 | 79 | 39 | 2,070 | — |
| EP1 +F14 | 42/42 | 80 | 46 | 1,806 | 0 |
| EP6 +F14+F14Q | 40/40 | 79 | 44 | 1,923 | 0 (EP1 대비 Hit −2) |
F14Q 는 슬롯 교체 33→23건으로 줄이지만 EP1 이 얻은 T-028·DEV-01 을 잃는다. P44 에는 QSG 정답 문항이 없어 가드의 이득(QSG 보존)은 **측정 불가**, 손실만 보인다 → 기본 채택하지 않음. Parent-Child 중복·대상 외 모델·앵커 오류는 EP1 과 동일(0). STRUCTURE·QSG·REASONING 신규 효과는 UNMEASURED.

**미채택·보류**: F14Q(위), 유형별 최소 K(A4, 핵심 사실 회귀 1), 휴리스틱 무관 근거 제거(검수 후보일 뿐 확정 불가), 재작성 제거(기여도 미측정).

**유료 평가 추천(승인 전 실행 금지, 계획 모드 API 0 확인)**: DEV40 × 독립 2회, `live_run … --rounds 2`, 문항별 최저점·재현성 평가, 실제 usage.calls 기록.
1. `AF-U1-LITE-SEL`(대조, 같은 세션 재측정) 2. `V2-U1-LITE`(F14+FST) 3. `V2-U1-LITE-RW0`(재작성 none, 토큰 절감 검증). 선택: `V2-U1-LITE-Q`.
예상(`live_run` 계획 출력): 대조+V2 160기록 ≈ $0.10 / 약 1,090콜(p95 1,280), RW0 80기록 ≈ $0.06 / 약 540콜(p95 640) → 합계 약 $0.16 / 약 1,630콜, 상한 $0.25·2,400콜 권고. 중단 기준: 부당 거부 증가, 대조 대비 Answer −2%p 이상, 문항별 최저점 하락 문항 증가. 채택 기준: Answer ≥ 대조, 부당 거부 0, 입력 토큰 감소, QSG·FMT 문항 포함 별도 집계(B 의 세트 필요).
**필수 선행**: QSG 정답 문항·FMT 구조 문항(B 패키지, DRAFT 상태 유지)이 있어야 F14 의 문서 커버리지 위험과 FST 효과를 판정할 수 있다.

**Evaluation Lab 연동 필드**: `llmops_metrics.v1`(arm·qid·measured/text/tagged/heuristic/gold), trace `af_rr_status`·`af_rr_skip_reason`·`af_adaptive_k{configured_kmin,configured_kmax,theta,assembled_units,selected_k,pipeline_context_count,final_context_count}`·`af_ultimate_context`, F14 로그 `log.f14{swapped,kept,skipped}`·`log.stage_ids`. 실행 예: `python -m af_ultimate.llmops_audit <out> --sessions <세션…> --graded <graded.json>`, `python -m af_ultimate.e_trace <r_study --hybrid-only 폴더> out.json --flags EP0,EP1,EP6 --compare EP0,EP1` (`AF_EVAL_PROFILE=P44`).
**포트폴리오용 실제 검증**: ① 평균 k=9.05 결함을 코드·실측으로 규명·수정(보충 근거 혼입) ② 근거 전용 단위 본문 복원으로 사실 회수 하한값 제거 ③ LLMOps 400기록 분석(재작성 effort 설정 차이 245 vs 48 토큰) ④ F14 P44 회귀 0·Hit +3 진단(QSG 위험 명시) ⑤ 사양 절 구조를 기존 청크로 복원하는 FST(합성·실데이터 시험).

## 11. V2 마무리 — Trace 패키지·커밋 상태·유료 호출 분해·Evaluation Lab 인계

**B Trace 패키지**: `C:\Users\wjs09\Downloads\B_PR123_125_TRACE_PKG.zip` 없음(재확인, 추가 탐색 안 함) → **BLOCKED**, SHA 미기록. §10 의 B 실패 사례(T-001 부당 거부, T-007 R-arm, R2-TOP10 추가 근거, FMT H08~H10, QSG 10문항, AF-U1-LITE-SEL B 문항별)는 전부 **UNMEASURED**. 패키지 구조(01~07)는 보고값뿐이라 검증 불가. 도착 시 순서: SHA-256 기록 → 작업 사본 → `llmops_audit`(근거 ID→본문은 `RelIndex.evidence_only_index()`) → `e_trace`/`k_audit` → FST·F14·F14Q 를 FMT·QSG 문항에 적용(문항별 규칙·하드코딩 금지).

**커밋 BLOCKED**: `git commit` 의 `no-commit-to-branch` 훅이 `[WinError 4551] 애플리케이션 제어 정책에서 이 파일을 차단` 으로 실패(2회, 재시도 중단). 우회·`--no-verify`·훅 변경 없음. 변경 10개 파일 staged 유지(+444/−22), 백업 `Downloads\AF_V2_STAGED_DIFF_4e72681.patch`(SHA-256 위). 마지막 커밋 `4e72681`. 재개: 정책이 풀리면 `cd C:\dev\brag-a-v2; git commit`(메시지 §10 참고). 이 §11 은 staged 이후 추가분(미 staged).

**유료 평가 호출 분해(승인 전 실행 금지)** — DEV40 × 독립 2회 × 3팔(대조 `AF-U1-LITE-SEL`, `V2-U1-LITE`, `V2-U1-LITE-RW0`) = 240기록. 기존 실측 DEV40(AF-U1-LITE-SEL 40기록) 단가·호출 기준:
| 종류 | 기록당 | 240기록 | 비고 |
|---|---|---|---|
| 질문 재작성(LLM) | 1 | 240 | 입력 259·출력 244 tok(RW0 는 출력 약 47 로 예상, 미측정) |
| 생성(LLM) | 1 | 240 | 입력 2,886·출력 126 tok |
| 질의 임베딩 | 약 4.6 | 약 1,110 | 원질문+서브쿼리, 143 tok/기록 → 비용 무시 수준 |
| 재시도·검증·채점 호출 | 0 | 0 | 실측 0(재시도·오류 0). 채점은 API 밖(A 잠정 채점/B 채점기) |
| 합계 | 약 6.6 | 약 1,590 | 계획 출력 약 1,630(p95 1,920)과 일치 |
비용(단가 입력 $0.10/출력 $0.50/임베딩 $0.02 per 1M, `budget.py`): 실측 기록당 약 $0.0005(재작성 $0.00015 + 생성 $0.00035 + 임베딩 $0.000003) → 대조·V2 160기록 ≈ $0.08, RW0 80기록 ≈ $0.03(재작성 출력 감소 가정) → **약 $0.11**. `live_run` 계획 추정 $0.16 은 보수적 상한값이므로 상한 $0.25·2,400콜 권고는 유지. V2 팔의 생성 입력 토큰은 F14 효과로 달라질 수 있어 실제 비용은 실행 후 usage 원장으로만 확정.

**Evaluation Lab 인계 요약**(중복 구현 금지)
- 실측: `llm_calls[].token_source=measured` 의 호출 수·입·출력 토큰·지연·재시도, trace 근거 ID. 태그 기반: 대상 외 모델 혼입. 본문 기반: 줄 중복률(근거 전용 단위 본문은 `evidence_only_index()` 로 복원, 충돌 ID 는 ambiguous 로 분리). 휴리스틱: 질문 핵심어 없는 근거·반복 호출 후보(검수 목록, 판정 아님). 추정: 오프라인 `tok_est`(공급자 토큰과 혼용 금지, C0 보충 칸 이중 집계 수정 반영). UNMEASURED: 호출별 정확도 기여도·cached input tokens·실제 cross-encoder 효과·QSG·FMT.
- 계약: `llmops_metrics.v1` 행(arm·qid·set·status·measured·text·tagged·heuristic·gold·graded) + trace `af_rr_status`·`af_rr_skip_reason`·`af_adaptive_k`·`af_ultimate_context`, `log.stage_ids`, `log.f14{swapped,kept,skipped}`. 평가 프로필 P44 = `bdf7dbdaed9b909a`(DEV30 27 + DEV_PUBLIC10 8 + DRAFT10 9). 프로필·digest 가 다르면 직접 비교 금지.
- 진단 분류(현 증빙): T-007 = 검색(재작성 변동) + 생성 혼재(A 의 DEV40), T-001 = A 데이터에서 미재현, B 사례는 trace 대기. F14 vs F14Q(P44): Hit 42 vs 40, QSG 효과 미측정, FST: P44 발동 0·사양 절 표 11/9개 복원(효과 UNMEASURED).

## 12. B Trace 패키지 분석 (2026-11-26, `trace_pkg_audit.py` — 무료 오프라인, 본문은 ID→기존 청크·근거 전용 단위 연결)

**패키지**: `B_PR123_125_TRACE_PKG.zip` SHA-256 `d6b8201b2f114d3d07ff39d8e7d6e3065a798af98a802873e49fa38fbf427480`(183,297 B, 다운로드 10:55). 구성: 01 R3-ADAPT-RR 40문항 trace, 02 부당 거부 2건, 03 R2-TOP10 개선 9건(추가 근거 ID), 04 AF-U1-LITE-SEL 40문항, 05 FMT H08~H10(5구성), 06 QSG 개선 25행(7문항·4팔, 상위10 ID), 07 P44 로그, 08 후보 지표표, 09 개선/악화, 10 로그·설정, 11 모델·조건 보존. 청크 **본문 미포함**(ID만) → 질문 본문이 필요한 항목(FMT 질문·QSG 질문)은 UNMEASURED. 본 분석 점수는 모두 B 채점기 값 인용(생성 정확도 재측정 아님).

**R3-ADAPT-RR vs AF-U1-LITE-SEL (B 1회, 40문항)** — 차이 5문항:
| 문항 | R3 / U1 | 단계별 원인(실제 trace) |
|---|---|---|
| T-001 | 0 거부 / 1.0 | **적응형 K 자르기**: 조립 전 8개 근거에는 핵심 사실 원자 `laser_ko:p0623:2003`(절전 약 4.1 W, 후보 6위)이 있었고(사실 1/1) 선택 K=5 로 잘려 최종 0/1 → 정답 쪽(623)은 최종에 있으나 필요한 사실 행이 없음 → 거부. 즉 '정답 쪽 포함 ≠ 필수 사실 전달' |
| T-007 | 0 거부 / 0.83 | **검색 단계**: R3 후보 15개에 정답 쪽 462·핵심 사실이 없음(조립 전 0/3). U1(B 실행)은 후보에 462 존재(5위) |
| T-017 | 0 / 1.0 | **검색 단계**: R3 후보에 `p0622:2010/2011`(두 모델 인쇄 전력 사실) 없음, U1 최종에는 있음 |
| T-023 | 0.25 / 0.5 | 핵심 사실 회수 동일(1/2) → 생성 단계 차이(실행 편차와 구분 불가) |
| T-036 | 0.6 / 1.0 | 핵심 사실 회수 동일(4/5) → 생성 단계 차이 |
- **적응형 K 영향 정량(R3 36 정답형)**: 조립 전 8 근거 대비 선택 K 근거 — 핵심 사실 69→68(T-001 1건), Hit 35→35, Full 35→35, 근거 글자 −36%. 손실은 1문항이지만 원인은 **중단 기준이 '질문 핵심어 덮임'(주제 커버리지)이지 '사실 존재'가 아님**: T-001 에서 질문 토큰 커버리지 합집합 0.86·단일 근거 최대 0.71(θ 0.6 초과)이라 5에서 멈춤. 단위별 최대 커버리지 변형은 T-001 을 고치지 못함(여전히 K=5) → 간단한 임계값 수정으로 해결 불가, n=1 이라 튜닝하지 않음.
- **재현성**: AF-U1-LITE-SEL 의 T-007 이 A 실행(거부, 정답 쪽 없음)과 B 실행(0.83)에서 갈림 → 같은 구성의 문항 단위 변동 실증. trace 에 재작성 질의가 없어 변동 원인이 재작성인지는 **확정 불가**(검색 후보 차이만 확인).
- **R2-TOP10(03)**: BAL-RR 대비 개선 5건 중 T-001(추가 근거 중 8번째에 사실 원자), T-007(2개 사실), T-028(2개 사실)은 추가 근거가 핵심 사실을 담음; TOP8 대비 개선 4건은 추가 근거 2개에 핵심 사실 없음. TOP10 은 데이터·프롬프트가 BAL-RR 과 달라 **Top-K 단독 인과 확정 불가**.
- **모델·조건(11)**: 조건·예외 9문항 핵심 사실 회수 U1-LITE 94.4%(8/9), U1-BAL 97.2%, AF-07d 85.2%.

**FMT(05)**: H09(사양 표 순서): AF 4구성 중 3개 거부(정답 쪽 p622 는 상위10 2~5위), AF-07d 는 답했으나 사실 0; H08: AF 4구성 모두 정답 쪽이 상위10 밖; k5_mx H08 80·H09 100. H10(경로)은 AF 4구성 100 > k5_mx 85. **FST 단위(레이저 사양 절)는 H09 핵심 사실 '1 일반 사양 / 2 문서 크기 사양 / 3 인쇄 용지 사양' 순서와 H08 '복사 사양→스캐너 사양' 순서를 정확히 담음**(기존 청크 제목 줄에서 복원). 그러나 질문 본문이 패키지에 없어 FST 가 발동하는지·생성이 형식을 지키는지는 **UNMEASURED**(`FMT-20.pdf` 는 출처 미확인이라 열지 않음).

**QSG(06)**: 개선 25행 모두 AF 상위10에 QSG 정답 쪽 포함(ACC 7/7·BAL·LITE·AF-07d 6/6) — k5_mx 도 21/25 포함 → 개선은 검색 순위 자체보다 **최종 근거 구성·생성**에 있음. 7문항 중 MIX-017·074·090·097 은 QSG 정답 쪽이 **상위10의 8번째 = 문서 보장 슬롯(doc_coverage)** 으로 도착해 정답을 냄(MIX-097 은 3·8번째). F14 는 바로 이런 '검색 상위 밖에서 들어온 슬롯'을 되돌리는 규칙 → **QSG 개선 문항의 4/7 이 F14 회귀 위험 [SUPERSEDED: 3/7 로 정정 — 아래 정정 기록]**(질문 본문 없어 F14/F14Q 시뮬레이션 UNMEASURED). P44 의 F14 이득(Hit +3)과 상충.

**최종 후보 재검토(코드 변경: 팔 `V2-U1-LITE-FST` 추가, RW0 기준을 FST 로 변경)**
1. `AF-U1-LITE-SEL` 대조 2. **`V2-U1-LITE-FST`**(U1-LITE + FST, F14 제외) 3. `V2-U1-LITE-RW0`(FST + 재작성 none). `V2-U1-LITE`(F14 포함)는 QSG 회귀 위험 때문에 **추천에서 내림**; `V2-U1-LITE-Q` 는 QSG 문항으로 가드 검증이 가능할 때만(조건부 4번째).
계획 모드(API 0): 대조+FST+Q 240기록 est $0.16·1,632콜(p95 1,920), 추천 3팔(대조·FST·RW0) 실측 단가 기준 약 $0.11·약 1,590콜(재작성 1·생성 1·임베딩 약 4.6/기록, 재시도·채점 API 0). 중단/채택 기준·상한($0.25·2,400콜)은 §10 과 동일. 유료 평가 세트에는 QSG 문항·FMT 구조 문항(B 세트, DRAFT)을 별도 집계로 포함해야 F14·FST 판정 가능.

**Evaluation Lab 인계 추가**: 진단 분류 체계 `adaptive_cut | retrieval(pool lacks fact) | generation(same fact coverage, score differs) | slot(doc_coverage injected)`; 위 문항 분류는 `.cache/trace_pkg_audit.json`(비공개 파생, 미커밋)에서 재생성(`python -m af_ultimate.trace_pkg_audit <압축 해제 폴더> out.json`). 실측=B trace·usage, 연결 본문=기존 청크(ID), 추정=없음, UNMEASURED=FMT 질문 발동·QSG 질문 시뮬레이션·재작성 변동 원인.

### 정정 기록 — 본문 사전 ID 충돌(llmops_audit.text_lookup) 및 QSG 슬롯 단독 의존 수

**결함**: `text_lookup()` 이 AF 단위(rel.ev, 부모 `doc:pN:0001`) 위에 C0(`chunks_sub400o3p_tf.jsonl`)·C1(`chunks_c1.jsonl`) 저장소를 덮어써 같은 ID 의 AF 본문이 C0 조각으로 바뀜(청크 세대마다 같은 ID 라도 본문이 다름) → AF 팔의 핵심 사실 회수·줄 중복·질문 핵심어 없음 등 본문 기반 지표가 왜곡.
**수정**: `text_lookup(family)` — AF=rel.ev+근거 전용 단위, C0/C1=근거 전용 단위+해당 세대 저장소(파일 없으면 None=미측정, 행 생성 안 함). `ARM_FAMILY`(C0-121·C2-121→C0, C1-121·C1C2-121→C1, 그 외 AF). 회귀 시험 `test_text_lookup_separates_chunk_families`.
**재계산**(DEV40 400기록, 입력 읽기만·API 0, 새 폴더 `.cache/llmops_dev40_v2_fixed/`; 기존 `.cache/llmops_dev40_v2/` 는 삭제·덮어쓰기 없이 `SUPERSEDED.md` 표식):
| 지표 | 기존(SUPERSEDED) | 교정 |
|---|---|---|
| AF 팔 핵심 사실 회수 | 0.61~0.70 | **0.85~0.89** (07d .854, U1-BAL .878, U1-LITE-SEL .866, ACC .878, ULT-BAL .890, ULT-LITE .878) |
| C 팔 핵심 사실 회수 | 0.79~0.80 | 불변(0.79~0.80) |
| AF 줄 중복률 평균 | 0.092~0.107 | 0.111~0.125 |
| 질문 핵심어 없는 근거(검수 후보) | AF-07d 22, LITE-SEL 6, ACC 40 | 07d 7, LITE-SEL 0, ACC 33 |
| 대상 외 모델 혼입(태그) | C0 7, C2 11, C1C2 1 | C0 0, C2 1, C1C2 1 |
Hit/Full(정답 쪽 기준)은 불변. 결론 변경: **'AF 핵심 사실 회수가 C 보다 낮다'는 측정 오류였고 AF 가 C 보다 높다**(최종 근거 필수 사실 AF 70~73/82, C 65~66/82 — Lab 가족별 계산과 일치). B 패키지 분석(AF 계열 본문)은 영향 없음.
**QSG 정정**: 슬롯(doc_coverage) 단독 의존은 7문항 중 **MIX-017·074·090 의 3개(3/7)**; MIX-097 은 2·3번째에도 정답 쪽이 있어 부분(PARTIAL). 이전 4/7 은 SUPERSEDED. F14/F14Q 실제 영향은 질문 본문 부재로 여전히 UNMEASURED.
**기록만(미구현)**: `rr_status`/`k_audit` 등 다른 감사가 `text_lookup` 을 쓰는지 점검 필요(현재 사용처는 `llmops_audit` 만 확인); `llmops_metrics.v1` 에 `lookup_family` 필드 추가 고려.

### 최종 확정 검증 (미커밋 버전, HEAD 4e72681 + staged 12파일)
- **전체 회귀(1회)**: `tests/` + `af_ultimate/tests/` → 887 passed / 2 skipped / 1 failed. 실패 1건은 `test_units.TestNoHardcoding`(문항 ID 리터럴 금지)이 `trace_pkg_audit.py` 의 케이스 문항 5개 리터럴을 잡은 **실제 규칙 위반** → 규칙 기반 선택(`R3 answer_score<1.0` 문항)으로 최소 수정(B 패키지로 확인: 기존 5문항 + T-028 부분 점수 1문항). 이후 관련 4개 파일 63 passed. SKIP 2건은 기능 결함 아님: `test_footnote_links`(로컬 청크 자산 없음), `test_f14`(라이브러리 하이브리드 결과 `AF_R_HYBRID_DIR` 없음 → 해당 시험 미수행=UNMEASURED).
- **ruff**: check 통과, format --check 207개 통과(내 변경 2파일 포맷 적용).
- **최종 평가 후보(live.py 설정, 파일 SHA-256 앞 16자 live.py 88cddf09c971872e, assembler.py 5714babf63de0c79, structure.py 4fd37cea8b7ed3fb, relidx.py dc0f093715be0920, budget.py b936a3d4d5bae461)**: 1 `AF-U1-LITE-SEL` = {{F10,F12,F13}} lite + U1 선택(700자, by_rank 1500/1200/1000/900, protect_steps) 2 `V2-U1-LITE-FST` = {{F10,F12,F13,FST}} lite + 같은 U1 선택 3 `V2-U1-LITE-RW0` = 조립은 FST 와 동일, 재작성 effort=none(팔 하나씩 실행). **F14 포함 `V2-U1-LITE`·`V2-U1-LITE-Q` 는 추천 제외 유지**(Q 는 QSG 가드 검증 가능 시 조건부). 신규 후보 없음.
- **계획 불일치**: 계획 모드 기록은 대조+FST+**Q**(240기록 $0.16·1,632콜), 확정 추천은 대조+FST+**RW0**(약 $0.11·1,590콜) → 유료 평가 실행 전 계획 모드 팔 목록을 RW0 로 갱신해 재승인 필요. `budget.py` 에 V2 팔 토큰 예산 항목 없음(AF-U1-LITE-SEL 3190 만) → V2 팔 예산 기준은 미정(UNMEASURED).
- **커밋**: Windows Application Control(WinError 4551) 차단 상태 유지, 재시도·우회 안 함. 정책 해결 후 사용할 명령(미실행): `git commit -F <메시지파일>` (후크 포함, `--no-verify` 금지). 메시지: `exp(A): AF Ultimate V2 — Adaptive K·FST·F14 구조 단위, B Trace/LLMOps 감사 도구, llmops_audit 계열별 본문 사전 정정 (로컬 커밋, push 없음)` + 공동 저자 줄.

### 최종 평가 실행 조건 확정 (미커밋·API 0·계획 모드만 실행)
**확정 후보 3종**: `AF-U1-LITE-SEL`(대조) · `V2-U1-LITE-FST` · `V2-U1-LITE-RW0`. 계획 모드의 대조+FST+**Q** 구성은 폐기(Q·F14 포함 후보는 추천 제외).
**예산 모델 정정(코드: `budget.py` PROJ/PROJ_BASIS/PROJ_ALIAS, `live_run.plan_estimate`·`validate_caps`)**: 기존에는 예산 모델에 없는 팔이 **알림 없이 기본값 $0.00075/질문**으로 계산돼 V2 팔 비용이 근거 없이 통과했다 → 이제 (a) V2 FST·RW0 는 기존 실측 모델의 `AF-U1-LITE-SEL` 항목을 **상한 가정**으로 사용(FST 의 입력 증가분·RW0 의 출력 감소분은 UNMEASURED, 0 으로 보지 않음), (b) 모델에 없고 기준 팔도 없는 팔(예: `V2-U1-LITE-Q`)은 `unmeasured_arms` 로 표시되며 `validate_caps` 가 **실행 불가**로 막는다. 시험 `test_plan_estimate_marks_unmeasured_arms_and_blocks`.
**계획 모드 결과(DEV40 40문항 × 3팔 × 독립 2회 = 240기록, API 0, 세션 미생성)**: 추정 $0.1186 · 호출 평균 1,632 · p95 기준 1,920. 최소 통과 상한: USD ≥ 추정×1.2 = $0.1423, 호출 ≥ p95×1.05 = 2,016 (미만이면 CAP VALIDATION FAILED — $0.14/2,000 으로 확인함).
**비용 구성(기록당, 모두 공급자 usage 기준)**: 재작성 chat 1콜 · 생성 chat 1콜 · 임베딩 평균 약 4.6콜(최대 6) · 재시도 = 같은 상한에서 소진(MAX_ATTEMPTS=2, 계획 추정에는 미포함) · **채점 API 비용 UNCONFIRMED**(이 실행기는 채점하지 않음; B Evidence 채점 비용은 별도 확인 전까지 0 으로 보지 않음). 기존 AF-07d 실측 상한: 질문당 최대 $0.000861 → 240기록 최악 $0.2066.
**추정 vs 강제**: 추정($0.1186 등)은 실측 모델 기반 **추정**이고, 실제 **강제**는 실행기의 호출 직전 비용 예약 + `--max-usd`/`--max-calls`(초과 시 즉시 중단)와 사전 검증(세션 상한 $1.0, 추정×1.2, p95×1.05)이다. **$0.25 / 2,400콜은 권고값이며 승인된 예산이 아니다.** DEV40 3팔 독립 2회의 안전 상한은 이 강제 구조로 설정 가능(최악 추정 $0.207 < $0.25).
**QSG·FMT 추가 평가(별도 승인)**: 질문 본문이 없어 문항 수·비용 확정 불가 → **이 승인에 포함하지 않음(BLOCKED)**. 산정식: 추가 문항 1개당 3팔×2회=6기록 ≈ +$0.0030, 호출 평균 +41·p95 +48.
**실제 실행 명령(미실행, 사용자 승인 후)**:
`set AF_WORK=<b2-chunk-optimization>` `set AF_INTEG121=<#121 worktree>` `set AF_EVAL_PROFILE=P44` `set AF_EVAL_DIR=<eval 폴더>` `set OPENAI_API_KEY=<키; 출력·저장 금지>` →
`python -m af_ultimate.live_run --eval dev40 --arms AF-U1-LITE-SEL V2-U1-LITE-FST V2-U1-LITE-RW0 --rounds 2 --max-usd <승인액> --max-calls <승인 호출수> --approve-live` (`--approve-live` 없이 먼저 PLAN ONLY 로 재확인; 중단 시 `--resume <세션>`; 팔은 실행기가 하나씩 호출, 회차마다 새 API 호출).
**사용자 승인 필요**: ① 승인 예산(USD·호출 상한) ② 실제 유료 API 호출 및 키 사용 ③ 평가 세트(DEV40, P44 `bdf7dbdaed9b909a`)·3팔·독립 2회 ④ QSG·FMT 추가 평가 여부(질문 본문 확보 후 별도) ⑤ 미커밋 코드 버전(HEAD 4e72681 + staged)으로 실행해도 되는지.
**SKIP 유지(재생성·반복 탐색 안 함)**: `test_f14` 불변식 시험 — `r_study --hybrid-only` 출력 `run_AF_nr_k5.json`(AF_R_HYBRID_DIR/af_r_hybrid) 이 로컬에 없음(`hybrid/af_p2` 에는 다른 산출물만) → UNMEASURED; `test_footnote_links` 실제 데이터 시험 — `data/processed/chunks.jsonl` 없음(`data/footnote_links.jsonl` 만 있음, 현재 청크 자산은 sub400o3p·c1 두 저장소뿐). 둘 다 기능 결함 아님.
**최종 회귀 기록**: 전체(`tests/`+`af_ultimate/tests/`) 887 passed / 2 skipped / 2 failed → 실패 2건은 내가 추가한 UNMEASURED 차단이 mock 시험(`test_r_arms`, R 계열 팔은 예산 모델에 없음)까지 막은 것이라 **mock 에서는 차단하지 않도록**(`validate_caps(mock=)`) 수정, 영향 3개 파일 18 passed. 실제(비 mock) 실행에서 R 계열 팔도 예산 모델 항목이 없으면 같은 이유로 막힌다(의도된 동작). ruff check/format 통과. 전체 회귀는 이 수정 이후 반복하지 않음.
