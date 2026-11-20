# 질의응답 API 계약 (튜터 호출용)

운영 공지 변경(2026-11-20): **튜터가 팀의 API를 직접 호출해 평가**한다. 이 문서는 그 API의 요청·응답 형식과 배포·운영 규칙이다.

- 소유: C (구현·배포). 계약 변경은 A·B·C 전원 합의 후 이 문서를 먼저 고친다 (공동 보완 업무 ①).
- **운영 공지에 요청·응답 형식이 정해져 있으면 그 형식이 우선한다.** 아래는 공지가 형식을 정하지 않았을 때의 팀 기본안(초안)이다.
- 응답 모델은 `brag.schemas.PipelineResult` 에서 변환해 만든다. `schemas.py` 는 고치지 않고, API 전용 모델은 `src/brag/app/` 안에 둔다.

## 엔드포인트 (초안)

### `POST /ask`
요청
```json
{ "question": "MFC-L2805DW에서 용지 걸림 오류가 나면 무엇부터 확인하나요?", "qid": "선택" }
```
- `question` 필수. 모델 코드는 질문에서 `brag.models.extract_models` 로 찾는다.
- 튜터 규격에 모델 필드가 따로 있으면 그 값을 우선한다 (대상 10개 모델 안의 값만). 질문 속 모델과 다르면 필드 값을 따르고 로그에 남긴다.
- `qid` 는 튜터가 보내면 그대로 돌려준다. **qid로 분기하는 코드 금지** (AGENTS.md).

응답 (HTTP 200, 파이프라인 결과는 모두 200으로 돌려주고 `status` 로 구분)
```json
{
  "qid": "선택",
  "status": "answered | insufficient_evidence | retrieval_error | generation_error | timeout",
  "answer": "...",
  "citations": [
    {
      "chunk_id": "laser_ko:p0412:0003",
      "document_id": "laser_ko",
      "title": "온라인 사용자 설명서 (흑백 레이저)",
      "source_url": "https://...",
      "page_start": 412, "page_end": 413,
      "section": "용지 걸림",
      "applicable_models": ["MFC-L2805DW"]
    }
  ],
  "detected_models": ["MFC-L2805DW"],
  "latency_ms": 2310.5,
  "usage": { "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "cache_hit": null },
  "version": { "git_sha": "abc1234", "config_name": "C_rerank" }
}
```
- `citations` 는 **실제로 검색해 답변에 쓴 청크**만, 제목·URL·페이지(또는 절)를 포함한다 (발제문 STEP 4).
- `status` 는 `brag.schemas.Status` 값을 그대로 쓴다. 근거 부족은 정상 거부(`insufficient_evidence`)이고, 검색·생성 오류와 구분한다.
- 청크 본문은 응답에 넣지 않는다.

### 응답 필드 구성 기준
| 필드 | 기준 |
|---|---|
| `latency_ms` | 서버가 요청을 받은 시점부터 응답을 보내기 직전까지 (검색·재정렬·생성·재시도 포함) |
| `usage` | 재시도를 포함한 **모든** `PipelineResult.llm_calls` 의 토큰·비용 합계. `cache_hit` 로 캐시 적중(실제 호출 없음)과 구분 |
| `qid` | 요청에 있으면 그대로 돌려줌. 없으면 생략 |
| `version` | 배포한 git SHA와 config 이름 (`RunRecord.git_sha`, `config_name` 과 같은 값) |

## 모델 코드 처리
| 질문 속 모델 | 처리 |
|---|---|
| 대상 10개 중 1개 이상 | 그 모델들로 메타데이터 필터를 걸어 검색하고, 여러 모델이면 모델별로 구분해 답한다 |
| 범위 밖 모델만 | `insufficient_evidence` 로 거부 (발제문: 범위 밖 모델 제외) |
| 모델명 없음 | 필터 없이 검색. 근거가 모든 대상 모델에 공통으로 적용될 때만 답하고, 아니면 `insufficient_evidence` 로 거부하며 모델명을 알려 달라고 안내 |

## 인용 구성 (chunk_id → 본문·출처)
- `RetrievalHit` 에는 본문·제목·URL이 없다. 공용 **`ChunkStore`** 가 서버 시작 시 `data/processed/chunks.jsonl` 을 읽어 `chunk_id → Chunk` 로 보관한다.
  - 본문(`text`)은 생성 프롬프트에만 쓰고 응답에는 넣지 않는다.
  - 제목·`source_url`·페이지·절·적용 모델은 `citations` 에 쓴다.
  - 구현은 C, 청크 파일 형식을 만드는 A가 리뷰한다 (공용 파일이라 다른 역할 1명 승인).
- **검색된 근거만 인용**: 답변이 인용한 `chunk_id` 가 최종 검색 결과(`FINAL_STAGE_ORDER` 기준 마지막 단계의 hits)에 없거나 `ChunkStore` 에 없으면 그 인용은 버리고 로그에 남긴다.
- 유효한 인용이 하나도 남지 않은 답변은 `status: generation_error` 로 돌려준다 (근거 없는 단정 방지).

### `GET /health`
`{"status": "ok", "git_sha": "...", "config_name": "...", "index_ready": true}` — 튜터 호출 전 동작 확인용.

### 오류 응답
| HTTP | 경우 |
|---|---|
| 401 | 인증 토큰 없음·틀림 |
| 422 | 요청 형식 오류 (`question` 없음 등) |
| 429 | 호출 한도 초과 |
| 500 | 처리되지 않은 서버 오류 (파이프라인 오류는 200 + `status` 로 돌려준다) |

## 실행·평가 조건 (발제문과 동일)
- 한 요청은 **요청 수신부터 검색·재정렬·생성·재시도·응답까지 전체 60초** 안에 끝낸다. 넘으면 `status: timeout` 으로 돌려준다 (`brag.runtime.Deadline` 을 요청 수신 시점에 시작).
- `retrieval_error`·`generation_error`·`timeout` 응답도 평가 대상 문항이다. 내부 지표에서는 누락·오류를 0점으로 세고 분모에서 빼지 않는다 (`metrics.py`).
- HTTP 오류(401·422·429·500)도 서버 로그에 상태·시각·qid(있으면)를 남긴다. 질문 원문은 남기지 않는다.
- 네트워크·5xx 오류에 한해 LLM 호출 1회 재시도, 재시도도 60초·비용에 포함.
- 파이프라인 안에서 인터넷 검색 금지 (LLM API 제외). 요청마다 같은 설정으로 처리하고 질문별 보정 금지.

## 배포·운영 규칙
- **고정 버전만 배포**: 튜터 평가용 서버는 프리즈 커밋(`v1.0-final` 후보)을 그대로 띄운다. 배포한 git SHA·config를 `docs/DECISIONS.md` 에 기록하고 `/health`·응답의 `version` 으로 확인할 수 있게 한다.
- **API 키**: LLM API 키는 서버 환경 변수로만 넣는다. 저장소·이미지·로그·문서에 넣지 않는다.
- **접근 제어**: 요청 헤더 토큰(예: `X-API-Key`)을 요구하고, 토큰은 저장소가 아닌 별도 경로로 튜터에게 전달한다. 호출 한도(초당·총량)와 LLM 비용 한도를 둔다.
- **자료 보호**: PDF·청크·색인은 서버 안에만 두고 내려받을 수 있는 경로를 만들지 않는다. 응답에는 인용 위치만 넣고 청크 본문은 넣지 않는다. 외부 서버에 자료를 올리기 전 수업 정책·이용 조건을 확인한다 (BRIEF §8).
- **튜터 요청 기록**: 튜터가 보내는 질문은 비공개 평가 문항이다.
  - 질문 원문·응답이 담긴 서버 로그는 **저장소·보고서·시연에 넣지 않는다**.
  - 그 질문을 보고 프롬프트·설정·코드를 고치지 않는다 (질문별 수동 보정 금지).
  - 성능 기록은 qid·status·지연·토큰·비용 등 스키마 필드만 남긴다.
- **가용성**: 평가 기간 동안 서버를 켜 두고, 평가 전에 `/health` 와 공개 10문항 호출로 점검한다 (공동 보완 업무 ⑤).

## 통합 테스트 항목 (⑤, 공개 질문·자체 테스트 데이터만 사용)
- 정상 질문 → 답변과 출처 반환
- 근거 없는 질문 → `insufficient_evidence` 로 정상 거부
- 범위 밖 모델, 여러 모델, 모델명 없는 질문 → 위 "모델 코드 처리" 대로 동작
- 검색·생성 오류와 타임아웃 → 해당 `status` 반환, 60초 안에 응답
- 인증 실패(401)와 요청 형식 오류(422)
- 응답의 문서·페이지·적용 모델이 실제 검색 결과·질문 모델과 일치
