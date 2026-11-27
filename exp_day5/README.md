# exp_day5 — PR-TableRAG (Provenance-aware Relational TableRAG) 실험 패키지

Day-5 PUBLIC-v3 신규 브로슈어 2종(`BRO-INKJET-T830`, `BRO-LASER-L2805`)용 **후보 전용** 도구. `src/` 와 운영 기본값은 건드리지 않는다.
기존 데이터·색인은 읽기만 하고, 모든 산출물은 `.cache/`·`data/processed/`·`data/index.*`(커밋 금지)에 만든다.
논문 방법 전체를 재현했다고 주장하지 않는다 — 논문에서 가져온 것은 원리뿐이다(보고서 `docs/DAY5_PR_TABLERAG_FINAL.md` 2절).

## 구성

| 파일 | 역할 |
|---|---|
| `grid.py` | 사양표 셀 복원(벡터 선 → 병합 셀, 열 귀속, 각주 표식·범례) |
| `facts.py` | 출처 추적형 관계 사실 저장소(sidecar JSONL) 생성 · 값 정규화(한정어·모드 보존) |
| `curated.py` | 비표 쪽의 모델 귀속 사실(열 기하 글머리 + 홍보 문구는 **원문 문구를 코드에 두지 않고** PDF 쪽·줄 좌표·텍스트 해시 앵커로 추출·검증) |
| `chunks.py` | 사실 → D0/D1 청크 (번호대: 0001 원문 · 0201 사실 · 0301 비교 행 · 0501 소개 · 0801 범례 · 0901 제외 안내) |
| `build.py` | manifest 항목 + facts + D0/D1 청크 + v3 청크 파일(기존 바이트 앞에 그대로) |
| `index_v3.py` | 증분 색인(기존 벡터 재사용, 신규 청크만 임베딩) |
| `verify_v3.py` | 기존 불변·색인 메타·ID 매핑·사실↔청크·범위 밖 모델 검증 |
| `build_evalset.py` | MAXIMUM 개발 평가셋 30문항 생성 + 원문 쪽 자동 대조 |
| `relation_retrieval.py` | 스키마·셀 인식 관계 검색 옵션(`retrieval.factory` 로 연결). 운영 검색기(RuleReranker)를 감싸고 `search_stages` 지원. 옵션 `cross_doc`: 브로슈어 사양+설명서 근거 연결 |
| `evidence_matrix.py` | SUPPORTED/CONTRADICTED/UNKNOWN/CONFLICT, AND/OR/NOT, 최대·최소(동률 보존), 필요 칸 확보율 |
| `retrieval_eval.py` / `gen_report.py` | 오프라인 검색 비교(Hybrid 후보까지, 재정렬 미포함) / 생성 실행 집계(Answer·Evidence·Composite 대리 지표 포함) |
| `audit_quality.py` | 관계 사실·D1 청크 품질 점검(열 귀속·비교 행·병합 셀·수치·각주·대시·API 인용 2쪽 전달) |
| `dev30_regress.py` / `gen_triage.py` | DEV30 문항별 회귀 분석(단계별 정답 쪽 생존) / 생성 실패 분류(컨텍스트 충분 여부) |
| `xdoc_probe.py` | 교차 문서 연결이 어떤 질문에서 무엇을 잇는지 오프라인 점검 |
| `review_sheet.py` | 평가셋 교차 검수 시트(`docs/DAY5_EVALSET_REVIEW_SHEET.md`) 생성 |
| `test_*.py` | 31개 테스트 (`PYTHONPATH=".;src" python -m pytest exp_day5`) |

## 재현 순서 (API 는 ⑥·⑧ 에서만)

```powershell
$PY = "<brag-a-v7-regression>\.venv\Scripts\python.exe"   # openai·kiwipiepy 가 이미 설치된 기존 venv (신규 설치 없음)
$env:PYTHONPATH = ".;src"; $env:PYTHONUTF8 = "1"
# ① 원본 확보·대조 (공식 URL → .cache/day5/raw, SHA-256·쪽수 일치해야 진행)
# ② 테스트
& $PY -m pytest exp_day5 -q
# ③ 사실·청크·v3 청크 파일 (기존 청크 파일은 읽기 전용 기준)
& $PY -m exp_day5.build --raw .cache/day5/raw --out .cache/day5/build --base-chunks <기존 chunks_sub400o3p_tf_af.jsonl> [--write-manifest]
# ④ 평가셋 (원문 쪽 자동 대조)
& $PY -m exp_day5.build_evalset --raw-brochure .cache/day5/raw --raw-manual <data/raw> --out eval/day5_dev_v3.jsonl
# ⑤ 증분 색인 사전 점검 (API 0)
& $PY -m exp_day5.index_v3 --dry-run --chunks <v3 청크> --reuse-index <기존 index> --reuse-chunks <기존 청크> --index-dir <새 index>
# ⑥ 증분 색인 (신규 청크만 임베딩: D0 44개·13천 토큰, D1 244개·34천 토큰)
& $PY -m exp_day5.index_v3 --env-file <.env> ...
# ⑦ 무결성 검증 (API 0)
& $PY -m exp_day5.verify_v3 --tag d1 --base-chunks ... --base-index ... --v3-chunks ... --v3-index ... --facts .cache/day5/build/facts.jsonl --config configs/experiments/DAY5_v13_bro_v3_d1.yaml
# ⑧ 오프라인 검색 비교 (질의 임베딩만 API)
& $PY -m exp_day5.retrieval_eval --config configs/experiments/DAY5_v13_bro_v3_d1.yaml --eval eval/day5_dev_v3.jsonl --out .cache/day5/retr_d1.json --env-file <.env>
```

## 운영 리랭커 재사용 (신규 설치·다운로드 없음)

`C:\dev\brag-a-rr-env`(torch 2.15 CPU, `site`)와 `hf` 캐시(`BAAI/bge-reranker-v2-m3`, revision `953dc6f6`)를 재사용한다.

```powershell
$env:HF_HUB_CACHE = "C:\dev\brag-a-rr-env\hf"; $env:HF_HUB_OFFLINE = "1"; $env:TRANSFORMERS_OFFLINE = "1"   # HF_HOME 이 아니라 HF_HUB_CACHE (캐시가 hf\ 바로 아래)
$env:PYTHONPATH = "<worktree>\src;<worktree>;C:\dev\brag-a-rr-env\site"
# 생성 실행: .env 를 읽는 래퍼(.cache/day5/run_with_env.py)로 brag.run 호출. 운영 구성은 local_rerank·doc_coverage 를 끄지 않는다.
```

## 한계 (정직하게)

- 생성 비교는 모두 LLM 비결정성이 있는 **1회(또는 문서에 적힌 횟수)** 실행이다. 1~2문항 차이는 잡음일 수 있다.
- `relation_retrieval` 의 교차 문서 규칙은 개발셋 5문항을 보며 세 번 고쳤다(부정 표현·QSG 제외·출처 지시어 제거). 독립 검증이 아니다.
- 사람(A·B·C)의 교차 검수 전이다. `verification_status=auto_grid|quote_verified`, 평가셋 `gold_status=DRAFT_A`.
- 평가셋은 이 브로슈어 사실에서 만든 개발용이며 공식 비공개 문항을 추측·하드코딩하지 않았다.
- `data/manifest.json` 과 `configs/base.yaml` 의 문서 ID 2줄은 `add_doc.py` 절차와 같은 변경이다(B 승인 필요 항목).
