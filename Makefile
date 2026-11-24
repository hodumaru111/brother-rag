# Windows 사용자는 README의 '직접 실행 명령'을 쓰세요.
PY ?= python
CONFIG ?= configs/experiments/C_rerank.yaml
EVAL ?= eval/dev_team.jsonl

.PHONY: setup doctor check lint test forbidden validate smoke ingest index add-doc release-data run score serve app

setup:      ## 최초 1회: venv + 고정 버전 설치 + 훅 + .env + 점검
	bash scripts/setup_env.sh
doctor:     ## 환경 점검 (Python·패키지 버전·훅·.env·PDF 해시)
	$(PY) scripts/doctor.py
check: forbidden lint validate test   ## PR 전 필수
lint:
	ruff check src tests scripts && ruff format --check src tests scripts
test:
	pytest -q
forbidden:
	$(PY) scripts/check_forbidden_files.py
validate:
	$(PY) scripts/validate_jsonl.py --type eval eval/*.jsonl
smoke:      ## 데이터·API 없이 하네스 점검
	$(PY) -m brag.run --config configs/experiments/smoke.yaml --eval eval/dev_template.jsonl --out /tmp/brag-smoke
ingest:     ## [A] PDF → chunks.jsonl
	$(PY) -m brag.ingest.pipeline --config configs/base.yaml
	$(PY) scripts/validate_jsonl.py --type chunk data/processed/chunks.jsonl
index:      ## [B] chunks → 색인
	$(PY) -m brag.retrieve.build_index --config configs/base.yaml
add-doc:    ## 새 공식 PDF 추가: make add-doc PDF=... SHA=... PAGES=... URL=... [ARGS=--dry-run]
	$(PY) scripts/add_doc.py --pdf $(PDF) --sha $(SHA) --pages $(PAGES) --url $(URL) $(ARGS)
release-data: ## [C] 머지 후 VM 반영 (코드 → 청크·색인 → 확인): make release-data [REF=origin/main]
	PYTHON=$(PY) bash scripts/release_data.sh $(or $(REF),origin/main)
run:        ## 평가 실행: make run CONFIG=... EVAL=...
	$(PY) -m brag.run --config $(CONFIG) --eval $(EVAL)
score:      ## make score RUN=runs/<id> [GRADES=...]
	$(PY) -m brag.evaluate.report --run $(RUN) --eval $(EVAL) $(if $(GRADES),--grades $(GRADES),)
serve:      ## [C] Runner API 서버: make serve CONFIG=...  (docs/API.md)
	$(PY) -m brag.app.server --config $(CONFIG)
app:        ## [C] 시연 UI
	streamlit run src/brag/app/streamlit_app.py
