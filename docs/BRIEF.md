# 발제문 요구사항 → 저장소 규칙 매핑

발제문(과제 공지)의 요구사항을 요약하고, 이 저장소에서 **어디서 지키는지**를 연결한다.
원문은 저장소에 넣지 않는다. 요구사항이 바뀌면 이 문서를 먼저 고치고, 관련 규칙 문서를 같은 PR에서 맞춘다.

- **새 발제문·공지가 오면**: ① 새 요구를 아래 표에 추가 → ② 빈틈(⚠)은 이슈로 등록 → ③ 관련 규칙 문서(AGENTS·CONTRIBUTING·ROLES·API)를 같은 PR에서 맞춘다.
- **우선순위**: 발제문 > 이 문서 > AGENTS.md·CONTRIBUTING.md. 서로 어긋나면 발제문 쪽으로 고치는 PR을 연다.
- **상태 표기**: ✅ 규칙·코드에 반영 / 🔧 담당 역할이 구현 예정 / ⚠ 빈틈·확인 필요

## 1. 과제 범위

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| 대상은 지정 10개 모델 (잉크젯 5, 흑백 레이저 5) | `src/brag/models.py`, `Chunk.applicable_models` 검증 | ✅ |
| 공식 한국어 PDF: 기존 설명서·QSG 4종 유지 + Day-5 PUBLIC-v3 브로슈어 2종(8p·6p), 총 6종 1,122쪽. 한 파일은 한 번만 보관 | `data/manifest.json` (sha256), `scripts/doctor.py` | ✅ |
| 표지의 범위 밖 모델은 색인·응답 대상에서 제외 | manifest `cover_models` vs `models`, `docs/DECISIONS.md` | ✅ (청킹 구현은 🔧 A) |
| 페이지와 절 번호가 다르면 인용 기준을 명시 | manifest `page_citation_rule` (PDF 페이지 기준) | ✅ |
| 공식 FAQ는 선택. 미확보 자체는 감점 없음 | manifest `faq`(2026-11-22 A 확인: robots.txt 조회, 한국어 FAQ 상단 페이지 HTTP 200, 인쇄용 등 일부 경로 Disallow, **이용 조건 미확인 → 자동 수집 불가로 취급**, 본문 미수집, DCP-T830DW 112건은 11-20 기록·재확인 안 함, 나머지 9개 모델 미확인) | ✅ 현재 미사용 (수집 시작은 이용 조건 확인 + 팀 승인 필요) |
| (대비) 고정 평가 자료는 PDF 2종으로 유지. 상세 발제문·공지가 추가 공식 자료를 허용할 때만 정해진 절차로 넣고 같은 품질로 처리 | `docs/DECISIONS.md` 확장성 원칙 1~4(제안), 스키마 일반화 설계 이슈 #13 | ⚠ 팀 합의 대기 |

## 2. 평가 조건 (어기면 안 되는 규칙)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| 문항당 60초, 네트워크·5xx 오류에만 최대 1회 재시도. 재시도도 시간·비용에 포함 | `src/brag/runtime.py`, `configs/base.yaml` `timeout_s`·`max_retries`, AGENTS.md | ✅ |
| 모든 과금 호출·재시도를 기록 | `LLMCall`, AGENTS.md "반드시" | ✅ |
| 실패·누락·타임아웃을 지우지 않고 상태·단계·원인·재시도 횟수·분모를 기록 | `Status`, `RunRecord.error_stage/retries`, AGENTS.md 절대 금지 | ✅ |
| 정답형에 대한 부당 거부는 오답 | `metrics.py` `false_refusal_rate`, Answer Accuracy 0점 처리 | ✅ |
| 최종 평가 중 인터넷 검색 금지 | AGENTS.md 절대 금지 (LLM API 제외) | ✅ |
| 질문별 수동 보정 금지 | AGENTS.md 절대 금지 (qid·문구 분기) | ✅ |
| (공지 11/22) 공식 모델 고정: 생성 `gpt-6-luna`, Embedding `text-embedding-3-small`. 다른 생성·임베딩 모델 금지, 추가 LLM 호출도 `gpt-6-luna` (11/23 09:00 KST부터) | `docs/API.md` §공식 모델·Token Usage, `configs/base.yaml` | ✅ 설정 반영(#22·#35) / 🔧 B 색인·질의 임베딩, B·C 실제 호출 대조 |
| (공지 11/22) `/agent/invoke` 응답에 실측 `usage`(model·tokens·embedding_model) 반환 (11/23 미반환 경고, 11/24 09:00 KST부터 Preflight 필수) | `docs/API.md` §공식 모델·Token Usage, `src/brag/app/` | ✅ 반환 구현(#35) / ⚠ 토큰 집계 예외의 v2 상세 규격 및 실제 Preflight 확인 필요 |
| 비공개 100문항·정답표는 교수자만 관리. 저장소·보고서·시연에 넣지 않음 | `scripts/check_forbidden_files.py` 파일명 검사, CONTRIBUTING §5 | ✅ |

## 3. 데이터 (평가표 1·2, 데이터 담당)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| 필수 메타데이터: document_id, chunk_id, applicable_models, document_type, source_url, title, page/section, version, collected_at | `Chunk` 스키마 | ✅ |
| 수집 목록에 URL·파일 해시·버전·수집 일시 기록 | `data/manifest.json` | ⚠ `source_url`, `collected_at` 이 비어 있음 |
| 텍스트·표·각주 추출, 페이지 경계의 표·각주 누락 점검 | `src/brag/ingest/` | 🔧 A |
| 절·표 행 단위로 적용 모델 구분, 모델명이 있는 절은 관련 모델 목록으로 교차 검증 | `Chunk.model_tag_source`, 계열 불일치 검증 | ✅ 스키마 / 🔧 A 구현 |
| 주장을 원문 위치와 해당 모델로 역추적 | `chunk_id` 형식 `{document_id}:p{page}:{seq}` | ✅ |
| FAQ 가용성 기록 (ID·제목·분류·게시/수정일·URL·적용 모델) | manifest `faq` (상태·확인 시점·제한 사항 기록 완료) | ⚠ 항목별(ID·제목·게시일 등) 목록은 이용 조건 확인 전이라 미작성 |

## 4. 검색 (평가표 3, 검색 담당)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| A. Vector: 후보 수·순위·점수·청크 ID 기록 | `RetrievalHit`, `configs/experiments/A_vector.yaml` | ✅ 스키마 / 🔧 B |
| B. Hybrid: BM25+Vector, 결합 방식(RRF 등)·중복 제거·후보 수 기록 | `configs/experiments/B_hybrid.yaml`, `tests/test_rrf.py` | ✅ 설정 / 🔧 B |
| C. Re-ranking: 재정렬 전후 순위·점수 기록 | `PipelineResult.retrieval` 단계별 보존 | ✅ 스키마 / 🔧 B |
| A/B/C 비교 시 생성 모델·프롬프트·평가 질문 고정 | CONTRIBUTING §6 | ✅ |
| Hit@5 = 정답형 전체 분모, 검색 실패·누락은 0 | `metrics.py` | ✅ |

## 5. 생성·인터페이스 (평가표 4, 생성·인터페이스 담당)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| 실제 검색된 청크로만 답하고 제목·URL·페이지 또는 절을 인용 | `PipelineResult.citations` | 🔧 C |
| 근거 부족·검색 오류·생성 오류를 구분해 표시 | `Status` (insufficient_evidence / retrieval_error / generation_error / timeout) | ✅ 스키마 / 🔧 C |
| Streamlit 또는 웹/API에서 질문·모델별 답변·근거 문서·페이지 확인 | 질의응답 API(FastAPI) `docs/API.md`, 시연 화면은 선택 | 🔧 C |
| **(운영 공지 변경 2026-11-20) 주최측 Runner가 팀 API를 직접 호출해 평가** | `docs/API.md` 계약(규격 v1: `POST /agent/invoke`, `GET /health`)·배포 규칙, ROLES 공동 보완 업무 ①⑤ | ✅ 계약 / 🔧 C 구현, 전원 |

## 6. 최적화·비교 (평가표 5·6·7)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| 캐싱 또는 쿼리 리라이트 중 1개 이상 필수 | `configs/base.yaml` `optimization` | 🔧 B/C |
| 캐싱: 적중·미적중의 응답·지연·토큰·비용 분리 기록 | `LLMCall.cached`, `PipelineResult.cache_hit`, `metrics.py` `cache.hit/miss` | ✅ |
| 리라이트: 원질문·변환 질의의 검색 결과 비교, 제품 코드·조건 보존 여부, 추가 시간·비용 기록 | `PipelineResult.rewritten_query`, `LLMCall.purpose="rewrite"` | ✅ 스키마 / 🔧 |
| 지연 평균·P50·P95(완료 n 표시), 오류·타임아웃 별도 건수 | `metrics.py` `latency_ms`, `n_error`, `n_timeout` | ✅ |
| 토큰 입력·출력·합계, 문항 평균 분모는 전체 시도 문항, 실측·추정 표시 | `metrics.py` `tokens`, `LLMCall.token_source` | ✅ |
| 비용: 재시도 포함, 단가·통화·기준일 표기 | `configs/base.yaml` `pricing.as_of/source` | ⚠ 값 미기입 (모델 확정 후 C) |
| 생성 모델 2개 이상을 **같은 검색 결과·프롬프트**로 비교 | CONTRIBUTING §6 (replay) | ✅ 규칙 / ⚠ 공지 11/22(다른 생성 모델 금지)와 관계 운영진 확인 필요 (`docs/API.md`) |
| 외부 모델로 자료를 보내기 전 수업 정책·이용 조건 확인, 유료 모델 예산은 운영 공지 따름 | 이 문서, CONTRIBUTING §6 예산 보호 | ✅ |

## 7. 협업·재현 (평가표 8)

| 요구사항 | 반영 위치 | 상태 |
|---|---|---|
| README에 최종 버전·의존성·실행 명령·산출물 위치 | `README.md` 전체 재현 절 | 🔧 C (TODO) |
| 모든 팀원이 구현·실행 검증에 참여하고 PR·실험 리뷰 기록 | CONTRIBUTING §4, ROLES 리뷰·재현 매트릭스 | ✅ |
| 다른 팀원이 같은 조건으로 재실행 | CONTRIBUTING §8 프리즈 절차, ROLES 5단계 | ✅ |
| 재배포 불가 원문·정제 결과·색인은 URL·버전·해시·재현 절차로 제출 | `.gitignore`, pre-commit, CI 금지 파일 검사 | ✅ |

## 8. 자료 이용 규칙

- 공식 URL과 이용 조건을 확인한다. 자동 수집은 이용 조건과 robots.txt가 허용하는 범위에서만 한다.
- HTTP 403, CAPTCHA 등 접근 제한이 나오면 **우회하지 않고** 해당 자료를 미확보로 manifest에 기록한다.
- FAQ는 허용될 때만 수동 열람하고, 질문·해결 절차·조건을 구분하며 같은 ID와 PDF와의 중복을 확인한다.
- 유사 제품의 FAQ 기능을 고정 대상 모델에 그대로 적용하지 않는다.
- FAQ 본문, PDF, 청크, 색인, API 키, `.env`, 개인정보는 저장소·보고서·시연에 넣지 않는다.

## 9. 배점과 순위

| 영역 | 배점 | 세부 |
|---|---|---|
| 답변 정확도 및 근거 신뢰성 | 45 | 정답 충족 25, 근거 적합성 15, 근거 없음 대응 5 |
| RAG 기술 구현 | 20 | Vector, BM25 Hybrid, Re-ranking, 최적화 구현·비교 |
| 응답 속도·토큰·비용 효율성 | 15 | 응답 시간 5, 토큰 효율 5, 비용·안정성 5 |
| 데이터 수집·처리 품질 | 10 | 파싱, FAQ 가용성·처리 기록, 메타데이터, 모델 범위·출처 추적 |
| 모델 비교·실험 분석 | 5 | 같은 검색 근거·프롬프트로 생성 모델 2개 이상 |
| 협업·재현성 | 5 | GitHub 기여, 실험 기록, 팀원 재실행, 시연 |

- **Answer Accuracy가 0.40 미만이면 효율성 15점이 0점**이다. 지연·비용 최적화보다 정확도를 먼저 0.40 위로 올린다. ⚠ 리포트에 이 경고가 아직 없다.
- **최종 순위(공식 점수, 100점)**: 11/23~11/29 일별 확정 Composite 평균 56 + 11/30 Final Composite 24 + 발표·질의응답 20. **11/25 12:27 개정 전** 일별·Final Composite = `100 × (0.70 × Answer Accuracy + 0.30 × Evidence Accuracy)`. Hit@5·P95·비용은 이 기본식에 직접 반영되지 않는다. **토큰은 Day-3(11/25)부터 별도 가감점으로 조정 후 점수에 반영**(아래 11/25 공지, Day-1·2 확정 점수 불변). 12:27 이후 공식 접수분은 아래 정정을 함께 적용한다 (11/22 19:11 공지 전문을 대화로 제공받았으며 Portal 독립 조회 미실시, `docs/EVALUATION_GUIDE.md` §1.1).
- **11/25 12:24:49 정정(12:27 이후 공식 접수분)**: 전체 정답형을 Evidence 분모에 포함하고 부당 거부는 Answer/Evidence0, 무근거 정상 거부는 Answer 인정/Evidence 제외. 70/30은 유지하되 동일 시험지 독립2회·문항별 낮은 점수 및 재현성을 반영한 `S=.90B+.10R` 뒤 토큰 조정(가점 문턱 S≥70, 최종0~100)을 적용한다. 완성 답변 cache 문항의 2회차 효율 사용량은 1회차로 대체하되 실제 usage는 보존한다. 공지 확정/현재 코드 불일치/미정 세부/출처 한계는 [정책 정정 문서](OFFICIAL_POLICY_2026-11-25_1227.md). **문서 정정만이며 공용 metrics.py/schema 및 운영 코드 미변경**, 후속 구현은 전원 승인 절차가 필요하다. 제출 횟수·쿼터·Day-1/2 점수·기존 합산 규칙을 임의로 바꾸지 않는다.
- **운영 리더보드 정렬 기준**(최종 점수 계산식이 아님): Answer Accuracy → Evidence Accuracy → P95 Latency(낮을수록) → …. 뒤의 Abstention Accuracy(근거 없음 대응 정확도) → False Answer Rate(근거 없이 답한 비율, 낮을수록)는 이전 공지 요약(PR #33)의 내용이며 19:11 공지에도 남아 있는지는 미확인이다.
- Hit@5는 내부 검색 진단에 쓴다. 비용은 참고 지표로 별도 보고하고, **토큰은 Day-3부터 공식 점수에 영향**을 주므로 실험마다 문항당 토큰·단계별 토큰·usage 완전성을 함께 보고한다(`docs/TOKEN_EFFICIENCY_POLICY_ANALYSIS_2026-11-25.md`).
- 비공개 평가 문항 구성: 기능·사양 25, 사용법·설정·오류 25, 유사 제품 구분 20, 복합 조건·예외 20, 근거 없음 10 → `Category` 비율과 같다. 팀 평가셋도 이 비율을 따른다.

## 10. 확인 필요

- ✅ (2026-11-20 운영진 Q&A 답변 → PR #17 합의) **Memory 기능은 교과 과정 필수 항목**이다. 세션 대화 메모리로 구현하고, Runner 경로(`/agent/invoke`)는 무상태로 두며 시연용 `/chat` 에서만 쓴다. C 구현, A 다턴 평가(`eval/memory/`), B 모델 필터·리라이트·설정 검토 → `docs/MEMORY.md`, `docs/DECISIONS.md`.

- ✅ (2026-11-20 결정: ROLES.md A/B/C 유지, `docs/DECISIONS.md`) **3인 팀 역할 구성**: 발제문은 3인 팀을 "데이터 / 검색·생성 / 인터페이스·평가"로 겸임하라고 안내한다. `docs/ROLES.md`는 "데이터·평가 / 검색 / 생성·운영"으로 나눴다. 평가표의 역할별 체크리스트(데이터·검색·생성·인터페이스·평가재현)를 모두 누가 맡는지 보이면 되는지, 발제문 구성을 따라야 하는지 팀이 정해 `docs/DECISIONS.md`에 기록한다.
- ✅ (2026-11-20 공지 "Team Agent API 규격 v1", #10 종료) 호출 API의 요청·응답 형식, 호출 방식, 배포 주소 요구를 `docs/API.md` 에 반영했다. 규격 새 버전이 공지되면 다시 맞춘다.
- 튜터가 보내는 질문은 비공개 평가 문항이다. 질문·응답 원문이 담긴 서버 로그를 저장소·보고서에 넣거나 그 질문에 맞춰 질문별로 고치지 않는다. 운영 로그 조회와 usage·토큰·오류 분석은 허용이다 (`docs/API.md` 배포·운영 규칙, `AGENTS.md` '운영 로그·usage').
- **11/22 19:11 최신 공지 우선**: 11/23~29 KST 09:00~22:00 매일 2회, **모든 평가일(11/23 포함)에 당일 유효한 공식 1·2차 중 FINALIZED 최고 점수 반영**(2026-11-24 10:31 공지로 정정: 이전 판은 '11/23은 1차 FINALIZED 만 반영'이었다. 동점이면 먼저 제출한 건, 기존 점수 자체는 불변). **11/30 Final KST 09:00~12:00 1회, 제출 순간 Commit SHA 고정**, 14:00 발표·질의응답. 이전 `docs/DECISIONS.md`의 'Final Freeze 11/30 09:00' 표현은 최신 공지와 불일치하며 C 문서 정정 요청 중. 팀 내부 프리즈일은 미정.
- ✅ (2026-11-24 09:43:57 공지) `/agent/invoke` 응답의 `abstained` 는 **필수 Boolean**: 답변 불가·거절 시 `true`, 정상 답변 시 `false`, 누락 시 `false` 로 처리. 새 채점 조건이 아니라 기존 채점 기준 재안내다 → `docs/API.md`. 코드는 이미 모든 응답에 bool 로 채운다(`src/brag/app`, `tests/test_api.py`).
- 🔧 (2026-11-24 18:49:05 공지, 18:45 적용) 사전 테스트 통과 후 **10분 이내** 공식 제출(만료 시 `PRECHECK_EXPIRED`, 횟수 미차감). **평가가 끝날 때까지 서버 종료·재시작·배포 금지**, 502 등은 제출 번호·시각과 함께 Portal Q&A → `docs/API.md` 제출 절차, `docs/DEPLOY.md`. 평가 중 배포가 필요한 변경의 반영 시점은 팀에서 별도 합의한다.
- 2026-11-25 팀 담당자가 공유한 문길래 튜터의 Q&A 답변에서 본인 팀의 평가 문항과 답변을 서버에 저장할 수 있음을 확인했다. 확인된 범위는 팀 VM 비공개 보관이다. 원문 반출과 질문별 최적화 제한은 유지한다(`docs/API.md`, `AGENTS.md`).
- 🔧 (2026-11-25 공지, 08:24:07 작성·09:15:58 수정) **Day-3부터 토큰 효율 가감점**: 조정 후 점수 = 기본 점수 + 가감점, 0~100. T ≤ M 이면 가점 `5×(1−T/M)`(기본 70점 이상·필수 응답·usage 충족 시만), T > M 이면 감점 `15×log₂(T/M)`(−5점 제한 없음, 가점 조건 무관). M = 같은 날짜·조건의 일반 참가팀 대표 제출(조정 전 기본 점수 최고, 동점이면 먼저 접수)의 독립 2회 실행 토큰 합산 중앙값, 비교 가능 팀 3팀 미만이면 집계 대기. Day-1·Day-2 확정 점수는 소급 변경하지 않는다. 자세한 해석·시뮬레이션: `docs/TOKEN_EFFICIENCY_POLICY_ANALYSIS_2026-11-25.md` 조정 후 점수 기준 일일 대표 선택·Final 적용 여부·최종 합산식은 확인 전이다(합산식은 변경됐다고 가정하지 않음).
- ✅ (2026-11-25 09:01:50 공지) 11/26(Day-4)에도 `BROTHER10-PUBLIC-v2` 공식 PDF 4종을 유지하며 신규 FAQ·웹·영상 전사 자료는 추가하지 않는다. 신규 다운로드·전체 재색인은 하지 않는다(#77 문서에도 같은 내용 기록, 아직 미병합).
