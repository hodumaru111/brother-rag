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
- 한 요청은 **60초 안에** 응답한다. 넘으면 `status: timeout` 으로 돌려준다 (`brag.runtime.Deadline`).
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
