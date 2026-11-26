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
- 필수 사실(Gold, 36 정답형): Full(AND) 34~36, 핵심 사실 회수 C 0.79~0.80 / AF 0.60~0.70 — **ACC·BAL·U1-BAL 은 근거 전용 단위 56~60개 본문을 찾지 못해 하한값**.
- 호출별 정확도 기여도·cached input tokens: **UNMEASURED**(호출 단위 제거 실험·공급자 보고 없음).

**A0~A4 (P44, 같은 run·순서, 하이브리드 순서/합성 재정렬 — 실제 성능 아님)**: A1(수정)은 C0 에서 A0 대비 Full +1~2·핵심 사실 +0.01~0.03(보충 칸 복원), 추정 토큰 +240/문항. A2(중복 보충 칸 제거) 6건 제거·−24 tok·회귀 0. A3(모델·숫자 보존) 발동 0. A4(유형별 최소 K) 핵심 사실 회귀 1·Full 회귀 1(AF) → 미채택. AF 는 A0=A1.

**V2·Evaluation Lab 요구사항**: ① 파이프라인 trace 에 `context_main`·`context_supplemental`·`context_final` 분리(현재 `trace.context` 의미가 구성마다 다름, C) ② 실행 기록에 단계별 `selected_k`·`final_context_count`·추정/실측 토큰 분리 저장 ③ `llmops_metrics.v1` 을 Evaluation Lab 수집 형식으로(문항×팔×회차) ④ 근거 전용 단위 본문을 trace 에 ID→본문 해시로 남겨 오프라인 재현(현재 unresolved) ⑤ rewrite effort 를 팔 설정에서 명시·비교(출력 토큰 5배 차) ⑥ 호출별 기여도 측정용 제거 실험 설계(유료, 승인 필요).
