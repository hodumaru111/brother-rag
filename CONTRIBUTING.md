# 팀 규칙

> 처음 합류하면: `docs/BRIEF.md`(과제 요구사항) → `docs/ROLES.md` → 이 문서 → `docs/SCHEMAS.md` 순서로 읽고 `make setup && make smoke` 를 통과시킨다.

## 0. 다섯 가지 원칙
1. **main은 항상 돌아간다.** 직접 push 금지, PR + CI 통과 + 1명 승인으로만 머지한다.
   이 저장소는 GitHub 브랜치 보호를 쓸 수 없어 **규칙으로 운영**한다. 대신 `pre-commit install` 로 설치되는 훅이 main 직접 커밋·push를 막고, CI(`main-via-pr`)가 PR 없이 main에 들어온 커밋을 감지한다. 훅을 `--no-verify` 로 건너뛰지 않는다.
2. **데이터 계약(`schemas.py`)을 통해서만 주고받는다.** 바꾸려면 3명 전원이 승인한다.
3. **원문·청크·색인·키·비공개 문항은 저장소에 절대 넣지 않는다.**
4. **모든 실행은 기록이 남는다.** 설정 파일 + run_id + 지표가 없으면 그 결과는 없는 것으로 본다.
5. **특정 질문에 맞춘 수동 보정은 하지 않는다.** 일반 규칙만 허용한다.

## 1. 브랜치
```
main                      ← 보호됨. PR로만 머지 (squash merge)
feat/<역할>-<요약>-#이슈   예) feat/B-hybrid-rrf-#12
fix/<요약>-#이슈           예) fix/table-row-tagging-#20
exp/<요약>-#이슈           예) exp/rrf-k30-#25      (설정·튜닝 실험)
data/<요약>-#이슈          예) data/team-evalset-v2-#18
docs/<요약>
```
- 브랜치는 작게 만들어 오래 끌지 않는다. 오래 살아남는 브랜치는 충돌의 원인이다.
- 작업 시작 전 항상 `git pull --rebase origin main`.
- **동시 작업(사람·Claude·Codex)**: 작업자(에이전트 세션)마다 별도 브랜치와 별도 worktree(`git worktree add ../brag-<이름> <브랜치>`)를 쓴다. 다른 사람이 쓰는 작업 폴더에서 `checkout`·`rebase`·`reset` 하지 않는다.

## 2. 커밋 메시지
```
<type>(<scope>): <한국어 요약> (#이슈)

type : feat | fix | exp | data | docs | test | refactor | chore
scope: ingest | retrieve | generate | app | eval | harness
```
예) `feat(retrieve): BM25에 kiwi 형태소 토크나이저 적용 (#14)`

## 3. 작업 흐름
1. 이슈 생성 (작업/실험/버그 템플릿) → 담당자 지정(마감은 필요할 때만) → 보드에 올림
2. 브랜치 생성 → 작업 → `make check`
3. PR 생성 (템플릿 작성) → CODEOWNERS 리뷰어 자동 지정
4. 리뷰 반영 → CI 통과 → **squash merge** → 브랜치 삭제

## 4. PR·리뷰 규칙
- PR 하나에 목적 하나. 400줄 이상이면 나눈다.
- 검색·생성·설정을 바꾼 PR은 **지표 변화 표가 필수**다 (공개 10문항 + 팀 평가셋).
- 리뷰어는 가능한 빨리 응답한다 (승인 / 변경 요청 / "보는 중"). 막히면 PR에 `[질문]`으로 남기거나 팀 채널에 공유한다.
- 리뷰어는 재현 명령을 직접 실행해 본 뒤 승인한다 → 이것이 발제문의 "팀원 재실행 근거"가 된다.
- 리뷰 코멘트 앞에 강도를 붙인다: `[필수]` 머지 전 반드시 / `[제안]` 해도 되고 안 해도 됨 / `[질문]`
- `schema-change` 라벨 PR은 3명 모두의 동의가 필요하다. 작성자는 PR 작성으로 동의한 것으로 보고, 나머지 2명이 승인한다. 이 조건은 자동 검사가 없는 **수동 규칙**이므로 머지 전에 PR 작성자가 확인한다.

## 5. 절대 금지
| 금지 | 이유 | 차단 장치 |
|---|---|---|
| PDF 원본, `chunks*.jsonl`, 색인 파일 커밋 | 재배포 허가 없음 | .gitignore + pre-commit + CI |
| `.env`, API 키, 개인정보 | 보안 | 위와 같음 + 키 패턴 검사 |
| 비공개 100문항·정답표 | 평가 공정성 | 파일명 검사 + 신뢰 |
| qid·특정 질문 문구로 분기하는 코드 | "질문별 수동 보정 금지" 위반 | 리뷰 |
| 결과에 맞춰 평가셋 정답 수정 | 지표 조작 | 정답 수정은 별도 PR + 사유 |
| 파이프라인 안에서 인터넷 검색 | 최종 평가 규칙 위반 | 리뷰 |
| 실패·타임아웃 기록 삭제 | 보고 규칙 위반 | 러너가 자동 기록 |

원본 PDF·청크 파일은 팀 공유 드라이브로 주고받고, **sha256이 같은지 확인**한 뒤 쓴다.

## 6. 실험 규칙
- 한 실험에서 **바꾸는 것은 하나**. 나머지(평가셋·생성 모델·프롬프트·top_k)는 고정한다.
- A/B/C 검색 비교 동안 생성 모델과 프롬프트 버전은 바꾸지 않는다.
- 생성 모델 비교는 **저장된 같은 검색 결과**를 두 모델에 넣는다.
- 실행: `make run CONFIG=configs/experiments/<새파일>.yaml EVAL=eval/dev_team.jsonl` → `make score RUN=runs/<id>`
- 한 번 실행에 쓴 설정 파일은 수정하지 않는다. 새 파일을 만든다.
- 결과 한 줄을 `docs/EXPERIMENTS.md` 에 추가한다. 보고서·발표에 쓸 run은 `results/<run_id>/` 로 복사해 커밋한다 (청크 본문이 없는 로그만).
- 비용이 드는 전체 평가 실행은 이슈나 PR에 한 줄 남기고 돌린다 (예산 보호).

## 7. 데이터 계약·지표 변경
대상: `src/brag/schemas.py`, `src/brag/evaluate/metrics.py` (AGENTS.md의 사람 전용 변경 대상과 같다).
1. `schema-change` 라벨 이슈를 먼저 연다 (무엇을, 왜, 누가 영향받나).
2. `schemas.py` 변경은 `docs/SCHEMAS.md` + 관련 테스트를, `metrics.py` 변경은 지표 정의 설명 + `tests/test_metrics.py` 를 한 PR에서 같이 고친다.
3. 3명 승인 후 머지, 각 담당자가 자기 모듈을 맞춘다.

## 8. 통합 규칙 (시간표 대신 이벤트 기준)
- PR은 작게 만들어 자주 머지한다. 머지 시간 마감은 두지 않는다.
- **회귀 평가 트리거**: main에 머지된 PR이 파이프라인 결과에 영향을 준다면 회귀 평가를 돌린다. 대상은 `ingest/`, `retrieve/`, `generate/`, `pipeline.py`, `models.py`, `runtime.py`, `configs/`, 프롬프트, 의존성 변경이다. 문서·테스트만 바꾼 PR은 제외한다.
- **평가셋**: 공개 10문항을 항상 돌리고, 팀 평가셋(`eval/dev_team.jsonl`)이 준비된 뒤에는 둘 다 돌린다.
- **실행 담당**: 머지한 PR의 작성자가 머지 직후 실행한다 (`make run` → `make score`).
- **기록**: `docs/EXPERIMENTS.md` 에 머지 SHA, config, 평가셋 버전, run_id와 지표를 한 줄로 남긴다.
- **실패 시**: 지표가 기준보다 나빠졌거나 실행이 실패하면 `type:bug` 이슈를 열고, 원인을 고치거나 되돌릴 때까지 마일스톤 태그를 달지 않는다.
- 마일스톤(`v0.1`~`v0.3`)을 달성하면 PM이 태그를 단다.
- 확정할 날짜는 **코드 프리즈일**과 **최종 마감일** 두 개뿐이다 (`docs/DECISIONS.md` 에 기록).
- **프리즈 절차**: 프리즈 커밋 지정 → clean clone 전체 재현 성공 → `v1.0-final` 태그. 재현이 실패하면 수정 PR을 머지하고 새 프리즈 커밋으로 재현을 다시 한다. 프리즈 이후에는 재현 수정 외 변경을 하지 않는다.

## 9. 버전·의존성
- Python: 지원 범위는 `pyproject.toml`의 `>=3.11,<3.15`, **팀 실행 기준은 3.12** (`.python-version`, CI). 3.14도 쓸 수 있지만 `retrieve` 그룹·배포 환경 검증 전이며, `faiss-cpu` 는 3.14용 Linux·macOS 패키지가 없다 (`docs/DECISIONS.md` 2026-11-20). 새 의존성은 `pyproject.toml`에 `==` 버전으로 추가하고 PR에 이유를 적는다. `requirements*.txt` 는 pyproject 그룹을 가리키기만 하므로 버전을 적지 않는다.
- 임베딩·리랭커·생성 모델 이름과 버전은 `configs/`에만 적는다 (코드에 하드코딩 금지).
- 생성 temperature 0, seed 고정.
- 태그: `v0.1`(검색 동작) → `v0.2`(end-to-end) → `v0.3`(비교표 초안) → `v1.0-final`(프리즈 커밋 재현 성공 후).

## 10. AI 코딩 도구
Claude·Codex 등 AI 도구로 작업할 때도 `AGENTS.md` 규칙이 그대로 적용된다. AI가 만든 코드도 작성자 본인 책임이며 똑같이 리뷰받는다.
