# Brother 기술지원 RAG Agent

Brother 프린터·복합기 **10개 모델**의 사양·설정·오류 질문에, 공식 한국어 PDF 2종(잉크젯 466p / 흑백 레이저 633p)에서 **해당 모델의 근거를 찾아 인용**해 답하고, 자료로 확인할 수 없으면 그 한계를 알리는 RAG Agent.

> 🚧 팀 하네스 단계. 각 역할이 구현하면서 이 README의 `TODO`를 채운다 (최종 책임: C).

## 빠른 시작 (팀원 10분)
사전 준비: Python 3.12 (3.14도 가능), Git (Windows는 Git for Windows 권장)
```bash
git clone https://github.com/<owner>/<repo>.git && cd <repo>
bash scripts/setup_env.sh                 # macOS / Linux / Git Bash
# Windows PowerShell: powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1
source .venv/bin/activate                 # Windows: .venv\Scripts\activate
make smoke                                # 데이터·API 없이 하네스 전체 흐름 확인
```
- 공식 PDF 두 개를 `data/raw/`에 넣고 `python scripts/doctor.py --fix-names` → 해시로 찾아 `inkjet_ko.pdf`, `laser_ko.pdf`로 이름을 맞춘다.
- `doctor` 결과에 ❌ 가 없으면 준비 끝. 결과 화면을 팀 채널에 올린다 (재현 증빙).
- Linux + GPU 없음: `TORCH_CPU=1 bash scripts/setup_env.sh` 로 CPU용 torch를 받아 용량을 줄인다.

**pip 설치만 따로 할 때** (버전은 `pyproject.toml` 한 곳에서 관리):
```bash
pip install -r requirements.txt        # 전체 (= pip install -e ".[all]") — torch 포함이라 용량이 크다
pip install -r requirements-dev.txt    # 검사 도구만 (= CI 구성)
```
**역할별 최소 설치** (처음에는 이것을 권장):
```bash
pip install -e ".[dev,ingest]"                    # A 데이터·평가 — torch 등 검색·생성 라이브러리 없음
pip install -e ".[dev,retrieve]"                  # B 검색·최적화
pip install -e ".[dev,retrieve,generate,api,app]" # C 생성·API·운영 (파이프라인이 B의 검색을 호출)
```
pip 밖에서 필요한 도구: Python 3.12(3.14 가능), Git, (선택) make, (PM) GitHub CLI `gh`.

**설치 검증 현황** — CI는 `.[dev,api,generate]` 를 설치해 기본 검사, Runner API 형식 테스트, 생성 모듈 테스트(가짜 LLM, 네트워크 호출 없음)를 돌린다. 역할별·전체 설치와 실제 실행은 각자 확인한 결과를 이 표에 갱신한다.

| 그룹 | 검증 범위 | 결과 | 확인 |
|---|---|---|---|
| `dev` | 설치 + `make check` 4단계 | ✅ CI(Python 3.12), ✅ Windows·3.14.6 로컬 | C, 2026-11-20 |
| `ingest` (A) | 설치 + PDF 읽기 | ⬜ 미확인 (A가 3.14에서 확인 예정) | |
| `retrieve` (B) | 고정 의존성 4개 설치·`pip check`·import·작은 BM25/FAISS 예제 | ✅ Windows·3.14.6 (최소 동작). `-e .[retrieve]`·`requirements.txt` 명령, 실제 PDF·임베딩 모델, Linux는 미확인 | B, 2026-11-20 |
| `api` (C) | 설치 + 서버 기동 + `/health`·`/agent/invoke` 호출 (dummy 파이프라인, **응답 형식만** — ChunkStore·검색 미연결이라 답변·근거 정확도는 미검증) | ✅ Windows·3.14.6 로컬, ✅ CI(3.12) 테스트 | C, 2026-11-20 |
| `generate` (C) | 설치 + SDK 클라이언트 생성(재시도 off) + 가짜 LLM 생성 테스트. **실제 LLM 호출은 제공사·모델 확정 후** | ✅ Windows·3.14.6 로컬 (실제 호출 ⬜) | C, 2026-11-20 |
| `app` (C) | 설치 + Streamlit 시연 | ⬜ 미확인 | |
| `all` | `pip install -r requirements.txt` 전체 | ⬜ 미확인 | |

최종 재현 Python 버전(3.12 유지 또는 3.14 통일)은 이 표가 채워진 뒤, 늦어도 코드 프리즈 전에 정한다 (`docs/DECISIONS.md`).

| 명령 | 용도 |
|---|---|
| `make doctor` | Python·패키지 버전·훅·.env·PDF 해시 점검 |
| `make check` | PR 전 필수 (금지 파일·lint·스키마·테스트) |
| `make smoke` | 하네스 흐름 점검 |
| `make serve CONFIG=configs/experiments/smoke.yaml` | Runner API 서버 기동 (`docs/API.md`). make 없으면 `python -m brag.app.server --config ...` |

## 전체 재현 (최종 제출용 — TODO)
```bash
# 1. 공식 PDF를 data/raw/ 에 넣고 해시 확인 (URL·sha256은 data/manifest.json)
python scripts/doctor.py --fix-names
# 2. 청킹 → 색인
make ingest && make index
# 3. 평가 실행 → 지표
make run CONFIG=configs/experiments/C_rerank.yaml EVAL=eval/dev_public.jsonl
make score RUN=runs/<run_id> EVAL=eval/dev_public.jsonl
# 4. 시연
make app
```
### 고객지원 웹 챗봇

지원 모델 10종과 문의 유형 6종에서 시작할 수 있습니다. 모델이나 문의 범위가 모호하면 질문을 보관하고 추가 선택을 받습니다. 답변에 공식 근거가 없으면 카테고리와 세부 항목을 골라 한 번 더 검색할 수 있습니다.

웹 화면을 열려면 기존 Agent API를 실행한 다음 아래 명령을 실행하세요.

```bash
python -m pip install -e ".[api]"
python -m uvicorn brag.app.web_chat:app --host 127.0.0.1 --port 8502
```

브라우저에서 `http://127.0.0.1:8502`를 엽니다. 웹 서버는 기본적으로 `http://127.0.0.1:8006`의 Agent API를 호출합니다. 다른 기본 주소를 쓸 때는 `BRAG_CHAT_API_URL`을 지정하세요. 위의 `make app`은 Streamlit 화면을 실행합니다.


<details><summary>make 없이 직접 실행 (Windows)</summary>

```bash
python -m brag.run --config configs/experiments/smoke.yaml --eval eval/dev_template.jsonl
python -m brag.evaluate.report --run runs/<run_id> --eval eval/dev_template.jsonl
python scripts/check_forbidden_files.py
python scripts/validate_jsonl.py --type eval eval/dev_template.jsonl
pytest -q
```
</details>

## 구조
```
configs/            base.yaml + experiments/(A_vector, B_hybrid, C_rerank, smoke)
data/               manifest.json 만 커밋 (raw·processed·index 는 커밋 금지)
eval/               공개 10문항, 팀 평가셋, 형식 예시
src/brag/
  models.py         대상 10개 모델 + 모델 코드 정규화
  schemas.py        팀 데이터 계약 (Chunk → RetrievalHit → RunRecord → Grade)
  runtime.py        60초 제한 · 네트워크/5xx 1회 재시도
  pipeline.py       질문 → PipelineResult (dummy / rag)
  run.py            평가 러너 → runs/<run_id>/records.jsonl
  ingest/  [A]      PDF → chunks.jsonl
  retrieve/[B]      Vector · BM25 · RRF · Rerank
  generate/[C]      프롬프트 · 근거 기반 생성 · 거부
  evaluate/         발제문 지표 그대로 (metrics.py)
  app/     [C]      Runner API 서버 (server.py · contract.py · convert.py) + Streamlit 시연
scripts/            setup_env · doctor · bootstrap_repo · 금지 파일 검사 · JSONL 검증
results/            보고서에 쓰는 공식 run 로그 (청크 본문 없음)
docs/               ROLES · SCHEMAS · EXPERIMENTS · DECISIONS · SETUP_GITHUB
```

## 팀 문서
- [역할 분담·일정](docs/ROLES.md) · [팀 규칙](CONTRIBUTING.md) · [데이터 계약](docs/SCHEMAS.md)
- [실험 기록](docs/EXPERIMENTS.md) · [결정 로그](docs/DECISIONS.md) · [저장소 개설](docs/SETUP_GITHUB.md)
- AI 코딩 도구 규칙: [AGENTS.md](AGENTS.md) (Claude Code는 CLAUDE.md 가 이를 불러옴)

## 최종 구성 (TODO)
| 항목 | 값 |
|---|---|
| 임베딩 / BM25 토크나이저 / 리랭커 | |
| 생성 모델 (최종 / 비교) | |
| 최적화 | |
| 최종 태그 | `v1.0-final` |

## 자료 이용
원문 PDF, FAQ 본문, 정제 결과, 청크, 색인은 재배포 허가가 없어 저장소에 포함하지 않는다. 공식 URL·버전·sha256(`data/manifest.json`)과 위 재현 절차로 대신한다.
