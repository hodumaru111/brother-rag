# AGENTS.md — AI 코딩 도구용 작업 규칙

이 저장소에서 일하는 AI 에이전트(Claude Code, Codex, Cursor 등)는 아래 규칙을 따른다.
사람 팀원 규칙은 CONTRIBUTING.md, 역할은 docs/ROLES.md 에 있다.

## 프로젝트
Brother 프린터·복합기 10개 모델(`src/brag/models.py`)의 기술지원 질문에 공식 한국어 PDF 2종의 근거를 인용해 답하는 RAG Agent.
흐름: PDF → Chunk(A) → 검색 Vector/Hybrid/Rerank(B) → 근거 기반 생성·거부(C) → RunRecord → 지표.

## 반드시
- 데이터는 `brag.schemas` 의 모델(Chunk, RetrievalHit, PipelineResult, RunRecord, EvalItem, Grade)로만 주고받는다.
- 모델 코드 추출은 `brag.models.extract_models / in_scope_codes` 를 쓴다. 새로 만들지 않는다.
- LLM 호출은 `brag.runtime.call_with_retry` 를 거치고, 재시도를 포함한 모든 호출을 `LLMCall` 로 기록한다.
- 설정값(모델명, top_k, 임계값, 단가)은 `configs/*.yaml` 에서 읽는다. 코드에 숫자·모델명을 하드코딩하지 않는다.
- 로그(`RetrievalHit`, `RunRecord`)에는 청크 본문을 넣지 않는다. chunk_id·문서·페이지·점수만 넣는다.
- 작업을 끝내기 전에 `make check` 를 실행해 통과시킨다.
- 새 의존성은 `pyproject.toml` 의 해당 그룹에 `==` 버전으로 추가한다.

## 절대 금지
- `src/brag/schemas.py`, `src/brag/evaluate/metrics.py` 수정 (사람이 schema-change 절차로만 변경)
- `eval/` 의 정답·근거를 결과에 맞춰 수정
- qid나 특정 질문 문구를 조건으로 분기하는 코드 (질문별 수동 보정 금지)
- 파이프라인 안에서 인터넷 검색·외부 URL 호출 (LLM API 제외)
- PDF·청크·색인·`.env`·API 키를 커밋하거나 코드·테스트·문서에 붙여 넣기
- 실패·타임아웃 레코드를 지우거나 지표 분모에서 빼는 코드
- `git push --force`, main 브랜치에 직접 커밋

## 모듈 소유
| 경로 | 소유 역할 | 다른 역할이 고칠 때 |
|---|---|---|
| `src/brag/ingest/`, `data/`, `eval/` | A | PR에 이유 명시 + A 승인 |
| `src/brag/retrieve/`, `configs/` | B | PR에 이유 명시 + B 승인 |
| `src/brag/generate/`, `pipeline.py`, `run.py`, `app/` | C | PR에 이유 명시 + C 승인 |

## 자주 쓰는 명령
```bash
make doctor                                 # 환경 점검
make check                                  # PR 전 필수
make smoke                                  # 데이터·API 없이 하네스 점검
make run CONFIG=configs/experiments/C_rerank.yaml EVAL=eval/dev_public.jsonl
make score RUN=runs/<run_id> EVAL=eval/dev_public.jsonl
```
