# AGENTS.md — AI 코딩 도구용 작업 규칙

이 저장소에서 일하는 AI 에이전트(Claude Code, Codex, Cursor 등)는 아래 규칙을 따른다.
사람 팀원 규칙은 CONTRIBUTING.md, 역할은 docs/ROLES.md 에 있다.
과제(발제문) 요구사항과 각 요구가 지켜지는 위치는 **docs/BRIEF.md**, 튜터가 호출하는 질의응답 API의 계약·배포 규칙은 **docs/API.md** 에 있다. 작업 전에 해당 절을 확인하고, 이 문서와 어긋나면 BRIEF(발제문)가 우선한다.

## 프로젝트
Brother 프린터·복합기 10개 모델(`src/brag/models.py`)의 기술지원 질문에 공식 한국어 PDF 4종(설명서 2종·QSG 2종, 1,108쪽)의 근거를 인용해 답하는 RAG Agent.
흐름: PDF → Chunk(A) → 검색 Vector/Hybrid/Rerank(B) → 근거 기반 생성·거부(C) → RunRecord → 지표.

## 반드시
- 데이터는 `brag.schemas` 의 모델(Chunk, RetrievalHit, PipelineResult, RunRecord, EvalItem, Grade)로만 주고받는다.
- 모델 코드 추출은 `brag.models.extract_models / in_scope_codes` 를 쓴다. 새로 만들지 않는다.
- LLM 호출은 `brag.runtime.call_with_retry` 를 거치고, 재시도를 포함한 모든 호출을 `LLMCall` 로 기록한다.
- 설정값(모델명, top_k, 임계값, 단가 등 바꿔 볼 수 있는 매개변수)은 `configs/*.yaml` 에서 읽는다. 코드에 이런 숫자·모델명을 하드코딩하지 않는다.
- 로그(`RetrievalHit`, `RunRecord`)에는 청크 본문을 넣지 않는다. 스키마가 정의한 필드(chunk_id·문서·페이지·점수·토큰·비용·지연 등)만 넣는다.
- 작업을 끝내기 전에 `make check` 를 실행해 통과시킨다.
- 새 의존성은 `pyproject.toml` 의 해당 그룹에 `==` 버전으로 추가한다.

## 절대 금지
- `src/brag/schemas.py`, `src/brag/evaluate/metrics.py` 수정 (사람이 schema-change 절차로만 변경)
- `eval/` 의 정답·근거를 결과에 맞춰 수정
- qid나 특정 질문 문구를 조건으로 분기하는 코드 (질문별 수동 보정 금지)
- 파이프라인 안에서 인터넷 검색·외부 URL 호출 (LLM API 제외)
- 자료 수집 중 HTTP 403·CAPTCHA 등 접근 제한 우회, robots.txt·이용 조건을 벗어난 자동 수집 (미확보로 기록한다)
- 유사 제품(범위 밖 모델)의 FAQ·기능을 대상 10개 모델에 그대로 적용
- usage·로그·호출 기록을 조작하거나, 실제 호출을 누락해 보고하기
- API 응답에 청크 본문을 넣거나 PDF·청크·색인을 내려받을 수 있는 엔드포인트 만들기
- PDF·청크·색인·`.env`·API 키를 커밋하거나 코드·테스트·문서에 붙여 넣기
- 실패·타임아웃 레코드를 지우거나 지표 분모에서 빼는 코드
- `git push --force`, main 브랜치에 직접 커밋

## 운영 로그·usage (Day-3 토큰 효율 평가 이후)
- **허용**: 서버·API 운영 로그 조회, 오류·타임아웃·실패 원인 분석, 호출별 원본 usage 확인·보관, 모델별·단계별 토큰 분석, 검색·생성 단계 성능 통계, `request_id`·호출 시각·모델명 확인, 비용·응답 시간·캐시 적중률 분석, 운영진 감사에 필요한 사용량 검증. 스키마가 정의한 필드(`request_id`, status, 단계, 모델, 토큰, 지연, 비용, 오류 단계 등)를 쓴다. 서버 로그 접근은 C 와 범위를 정한다(`docs/DEPLOY.md`).
- **유지**: 비공개 평가 문항·정답을 이용한 질문별 최적화 금지, 질문·응답 원문과 청크 본문을 저장소·보고서·로그 산출물에 남기지 않기, API 키·인증정보 노출 금지, usage·로그 조작과 호출 누락 금지.
- **팀 VM 보관**: 튜터 Q&A에서 본인 팀의 평가 문항과 답변을 서버에 저장할 수 있음을 확인했다. 전용 비공개 경로에만 보관한다. 공식 문항의 회귀셋 편입과 질문별 튜닝은 적용하지 않는다.

## 공식 평가 정책 버전 (2026-11-25 정정)
- 사용자 전달 공지(12:24:49 작성, **12:27 이후 공식 접수분 적용**)의 확정 내용과 미확정 세부는 `docs/OFFICIAL_POLICY_2026-11-25_1227.md`를 따른다. Portal 독립 조회는 하지 않았다.
- 답변 가능한 전체 문항의 Evidence·오거부0, 동일 문항 독립2회·문항별 낮은 점수, `.90×기본+.10×재현성` 뒤 토큰 효율 조정을 구분한다. 실제 usage는 보정값으로 덮어쓰지 않는다. Day-1·2 기록은 불변이다.
- 현재 공용 metrics.py의 Evidence는 answered+graded만 포함하는 **기존 내부 정의**다. 문서 정정이 코드 반영을 뜻하지 않는다. 공용 지표/스키마는 전원 승인 절차 전 변경하지 않는다.
- min 결합·재현성 분모/부분정답·cache 특례 등 미확정 사항을 공식 규칙으로 만들지 않는다. 기존 Hidden 제한·소유권·Git 훅·PR/CI/승인 조건은 유지한다.

## 모듈 소유

| 경로 | 소유 역할 | 다른 역할이 고칠 때 |
|---|---|---|
| `src/brag/ingest/`, `data/`, `eval/` | A | PR에 이유 명시 + A 승인 |
| `src/brag/retrieve/`, `configs/` | B | PR에 이유 명시 + B 승인 |
| `src/brag/generate/`, `src/brag/pipeline.py`, `src/brag/run.py`, `src/brag/app/` | C | PR에 이유 명시 + C 승인 |
| 공용: `src/brag/runtime.py`, `models.py`, `io.py`, `config.py`, `settings.py`, `scripts/`, `tests/` | 없음 | PR에 영향 범위 명시 + 다른 역할 1명 이상 승인 |

**역할 지정**: 세션을 시작할 때 사용자가 A/B/C 중 맡은 역할을 알려 준다. 지정되지 않았으면 작업 전에 물어보고, 자기 역할의 소유 경로만 수정한다.

**동시 작업**: 다른 세션과 같은 작업 폴더를 쓰지 않는다. 별도 브랜치·별도 worktree에서 작업하고, 공유 폴더에서 `checkout`·`rebase`·`reset` 하지 않는다 (CONTRIBUTING §1).

## 자주 쓰는 명령
```bash
make doctor                                 # 환경 점검
make check                                  # PR 전 필수
make smoke                                  # 데이터·API 없이 하네스 점검
make run CONFIG=configs/experiments/C_rerank.yaml EVAL=eval/dev_public.jsonl
make score RUN=runs/<run_id> EVAL=eval/dev_public.jsonl
```
