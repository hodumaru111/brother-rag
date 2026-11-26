# exp_day5 — PR-TableRAG (Provenance-aware Relational TableRAG) 실험 패키지

Day-5 PUBLIC-v3 신규 브로슈어 2종(`BRO-INKJET-T830`, `BRO-LASER-L2805`)용 **후보 전용** 도구. `src/` 와 운영 기본값은 건드리지 않는다.
기존 데이터·색인은 읽기만 하고, 모든 산출물은 `.cache/`·`data/processed/`·`data/index.*`(커밋 금지)에 만든다.
논문 방법 전체를 재현했다고 주장하지 않는다 — 논문에서 가져온 것은 원리뿐이다(보고서 `docs/DAY5_PR_TABLERAG_FINAL.md` 2절).

## 구성

| 파일 | 역할 |
|---|---|
| `grid.py` | 사양표 셀 복원(벡터 선 → 병합 셀, 열 귀속, 각주 표식·범례) |
| `facts.py` | 출처 추적형 관계 사실 저장소(sidecar JSONL) 생성 · 값 정규화(한정어·모드 보존) |
| `curated.py` | 비표 쪽의 모델 귀속 사실(열 기하 글머리 + 원문 인용 검증 홍보 문구) |
| `chunks.py` | 사실 → D0/D1 청크 (번호대: 0001 원문 · 0201 사실 · 0301 비교 행 · 0501 소개 · 0801 범례 · 0901 제외 안내) |
| `build.py` | manifest 항목 + facts + D0/D1 청크 + v3 청크 파일(기존 바이트 앞에 그대로) |
| `index_v3.py` | 증분 색인(기존 벡터 재사용, 신규 청크만 임베딩) |
| `verify_v3.py` | 기존 불변·색인 메타·ID 매핑·사실↔청크·범위 밖 모델 검증 |
| `build_evalset.py` | MAXIMUM 개발 평가셋 30문항 생성 + 원문 쪽 자동 대조 |
| `relation_retrieval.py` | 스키마·셀 인식 관계 검색 옵션(`retrieval.factory` 로 연결) |
| `evidence_matrix.py` | SUPPORTED/CONTRADICTED/UNKNOWN/CONFLICT, AND/OR/NOT, 최대·최소(동률 보존), 필요 칸 확보율 |
| `retrieval_eval.py` / `gen_report.py` | 오프라인 검색 비교 / 생성 실행 집계 |
| `test_*.py` | 21개 테스트 (`PYTHONPATH=".;src" python -m pytest exp_day5`) |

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

## 한계 (정직하게)

- 운영 구성의 로컬 cross-encoder(`bge-reranker-v2-m3`)는 이 PC 에 torch·모델이 없고 신규 다운로드가 금지라 **재현하지 못했다**. 검색 비교는 재정렬 이전 Hybrid 후보까지다.
- 사람(A·B·C)의 교차 검수 전이다. `verification_status=auto_grid|quote_verified`, 평가셋 `gold_status=DRAFT_A`.
- 평가셋은 이 브로슈어 사실에서 만든 개발용이며 공식 비공개 문항을 추측·하드코딩하지 않았다.
- `data/manifest.json` 과 `configs/base.yaml` 의 문서 ID 2줄은 `add_doc.py` 절차와 같은 변경이다(B 승인 필요 항목).
