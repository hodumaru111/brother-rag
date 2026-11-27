# 질의응답 API 계약 (주최측 Runner 호출용)

주최측 Runner가 팀의 Agent 서버를 직접 호출해 채점한다. 이 문서는 11/20의 v1 계약과 11/22 공식 모델 공지의 `usage` 반환 요구를 함께 정리한다.

- 소유: C (구현·배포). 규격이 바뀌면 공지의 새 버전 번호를 확인하고 이 문서를 먼저 고친다. 공지와 어긋나면 **공지가 우선**한다.
- API 전용 모델·변환 코드는 `src/brag/app/` 안에 둔다. `src/brag/schemas.py` 는 고치지 않는다.
- `usage` 반환은 #35에서 `main`에 반영했다. 아래 예시는 11/22 공식 모델 공지와 현재 구현을 기준으로 한다. 제출 전 별도 v2 상세 공지와 Portal을 확인한다.

## 엔드포인트
제출하는 주소는 기본 주소(`scheme://host:port`, 경로 없음)다. Runner가 뒤에 경로를 붙여 호출한다.

| 용도 | 호출 |
|---|---|
| 상태 확인 | `GET {기본주소}/health` |
| 질문 호출 | `POST {기본주소}/agent/invoke` |

- **인증 없음.** Runner는 API Key·토큰을 보내지 않는다. 인증·헤더 토큰·호출 한도로 막으면 호출이 실패하므로 만들지 않는다.
- 리다이렉트 금지 (다른 주소로의 리다이렉트는 형식 오류).

### `GET /health`
HTTP 200, `{"status": "ok"}` 를 10초 안에 돌려준다. 다른 필드를 더해도 된다.
- LLM·색인 검색을 호출하지 않는 가벼운 응답이어야 한다.

### `POST /agent/invoke`
요청 (`Content-Type: application/json`, 질문 1개당 1회)
```json
{ "question": "MFC-L2805DW의 피크 소비 전력은 얼마입니까?", "request_id": "r-8f3c2a91d7e04b6f" }
```
- `question`: 질문 원문. 모델명은 문장 안에 있다. `model_code` 같은 별도 필드는 없고, 한 질문에 모델이 2개 이상일 수 있다. 모델은 `brag.models.extract_models` 로 찾고, B의 모델 필터는 이 추출 결과를 기준으로 적용한다.
- `request_id`: 호출마다 새로 만드는 추적용 문자열. 문항 번호가 아니며 로그에만 쓴다.
- **문항 번호(qid)는 오지 않는다.** 두 필드 외의 값이 와도 무시한다 (모델 정의에서 추가 필드 허용).

응답 (HTTP 200, `application/json`, UTF-8, **64KB 이하**)
```json
{
  "answer": "MFC-L2805DW의 피크 소비 전력은 약 920 W입니다.",
  "evidence": [
    {"document_id": "MAN-LASER-CVL2508", "pdf_page": 622, "title": "소비 전력", "section": null, "url": null}
  ],
  "abstained": false,
  "retrieved_chunk_ids": ["MAN-LASER-CVL2508#p622#01", "MAN-LASER-CVL2508#p621#03"],
  "usage": {"model": "gpt-6-luna", "input_tokens": 1234, "output_tokens": 256, "total_tokens": 1490, "embedding_model": "text-embedding-3-small", "cache_hit": false}
}
```

| 필드 | 타입 | 규칙 |
|---|---|---|
| `answer` | 문자열, **필수** | 빈 문자열 금지. 거부해도 안내 문장을 넣는다 |
| `evidence` | 배열, **필수** | 근거 위치 목록. 없으면 `[]` (형식 오류 아님). 앞 5개만 채점 |
| `evidence[].document_id` | 문자열, 항목마다 필수 | 아래 "문서 ID" 표의 값 |
| `evidence[].pdf_page` | 정수 또는 null, 선택 | **PDF 파일 기준 1부터** 센 페이지. 인쇄된 쪽번호 아님. 없으면 문서 일치만 인정 |
| `evidence[].title/section/url` | 문자열 또는 null, 선택 | 참고용, 채점 미사용 |
| `abstained` | **bool, 필수 필드**(11/24 공지, 누락 시 false 로 처리) | 정상 답변 `false`, 답변 불가·거부 `true` (JSON Boolean). 서버는 모든 경로에서 값을 명시한다 |
| `retrieved_chunk_ids` | 문자열 배열, 최대 20 | 검색 상위 결과 순서(1위 먼저). 진단용(Hit@5)이며 순위에 영향 없음 |
| `usage` | 객체 (**v2**, 11/23 경고·**11/24 09:00 Preflight 필수**) | `model`(생성, 공식 `gpt-6-luna`)·`input_tokens`·`output_tokens`·`total_tokens`(정수 ≥0, 합계 일치)·`embedding_model`(공식 `text-embedding-3-small`)·`cache_hit`(bool, **Day-2 필수**). 토큰은 **실제 API 반환값**만. `cache_hit` 은 생성형 호출 없이 캐시로 답한 경우에만 true (LLM 을 부르지 않은 거부·오류는 false) |

- 응답 시간·비용·status 는 보내지 않아도 된다 (Runner가 측정). 추가 필드는 무시될 뿐 오류가 아니다. 토큰은 v2 부터 `usage` 로 보낸다.
- 거부 예: `{"answer": "제공된 설명서에서 해당 정보를 찾을 수 없습니다.", "evidence": [], "abstained": true}`. **답할 수 있는 질문에서 거부하면 오답**이다.
- 청크 본문은 응답에 넣지 않는다 (AGENTS.md).

### 형식 오류 (해당 문항 0점)
200이 아닌 응답(4xx 포함), JSON이 아닌 응답, `answer` 누락·빈 값, `evidence` 누락 또는 비배열, `document_id` 가 문자열이 아님, `pdf_page` 가 정수·null이 아님, 64KB 초과, 다른 주소로의 리다이렉트.

**결론: `/agent/invoke` 는 어떤 경우에도 HTTP 200 + 위 형식으로 응답한다.** 요청 본문이 비정상이어도 422를 내지 말고 `abstained: true` 응답으로 돌려준다 (어차피 0점이지만 형식 오류와 같은 점수이므로 서버 안정성을 우선한다).

## 내부 모델 ↔ 응답 변환 (`src/brag/app/` 에서 수행)
내부 스키마(`PipelineResult`, `Chunk`)는 그대로 두고 응답 직전에 변환한다.

### 문서 ID
| 내부 `document_id` (manifest) | 응답 `document_id` |
|---|---|
| `inkjet_ko` | `MAN-INKJET-CVT830` |
| `laser_ko` | `MAN-LASER-CVL2508` |
| `qsg_inkjet_ko` | `QSG-INKJET-CVT830` |
| `qsg_laser_ko` | `QSG-LASER-CVL2480` |
| `bro_inkjet_t830` | `BRO-INKJET-T830` |
| `bro_laser_l2805` | `BRO-LASER-L2805` |

- 대응표는 코드에 하드코딩하지 않고 `configs/` 에 둔다 (AGENTS.md 설정 규칙).
- 새 공식 PDF는 `make add-doc`이 대응표 한 줄을 추가한다 (docs/DEPLOY.md §4-4). 이 표도 같은 PR에서 갱신한다. 테스트는 설정에서 허용 ID를 읽는다.
- 대응이 없는 문서는 근거에서 뺀다.
- 대응 근거: 공지 "초기 공개 데이터"(데이터셋 BROTHER10-PUBLIC-v1)의 SHA-256·쪽수가 manifest 와 같다 (잉크젯 `8887de50…` 466쪽, 레이저 `b53fe978…` 633쪽).
- Day-2 공지(BROTHER10-PUBLIC-v2)로 빠른 설정 가이드 2종이 추가됐다. 응답 ID는 파일명에서 `.pdf` 를 뺀 값이고 `pdf_page` 는 PDF 1부터 (잉크젯 QSG `9c48b9b7…` 7쪽, 레이저 QSG `46ae3f93…` 2쪽). 레이저 QSG 는 범위 밖 모델(HL-L2480DW 등)도 함께 다루므로, 기존 설명서처럼 대상 5개 모델만 태깅한다.

- Day-5 PUBLIC-v3 브로슈어 2종은 위 ID를 사용한다(사용자 전달 기준). 레이저 브로슈어는 PDF 1쪽이 인쇄 2쪽이다. 인용에는 항상 PDF 쪽을 사용한다. 공통 v3 경로·재현·배포 제약은 [PUBLIC_V3_HANDOFF.md](PUBLIC_V3_HANDOFF.md)를 따른다. 기존 API 변환 코드는 설정을 읽으므로 수정하지 않는다.

### 필드 대응
| 응답 | 출처 |
|---|---|
| `answer` | `PipelineResult.answer`. 비어 있으면 거부 안내 문장으로 채움 |
| `evidence` | 답변에 인용한 청크(`citations`) 중 **① 최종 단계 hits 에 있고 ② `ChunkStore` 에 실재하며 ③ 질문 모델(있으면)에 적용되는 것만** `document_id`·`pdf_page`(=`page_start`)·`title`·`section`·`url` 로 변환. chunk_id 문자열에서 페이지를 추측하지 않는다 (ChunkStore 미연결이면 `[]`). 중복(문서+페이지) 제거, 최대 5개. 버린 인용 수는 서버 로그에 남김. **`api.evidence_fill: true`**(기본 false, 실험 설정 `B_hybrid_minmax_rerank_evfill`)면 답변 시 이 인용 뒤에 최종 단계 hits 를 순위대로 같은 조건으로 채운다. **운영·공식 제출에는 적용 보류**(공식 감점 여부 확인·문항별 비교·원문 검수 후 결정, 설정 파일 주석 참고) |
| `abstained` | 정상 거부(`insufficient_evidence`)일 때 true |
| `usage` | 모델명은 `generation.model`과 `retrieval.vector.embedding_model` 설정값에서 읽는다. 토큰 집계는 아래 §공식 모델·Token Usage의 현재 구현을 따른다. |
| `retrieved_chunk_ids` | **최종 검색 단계**(`FINAL_STAGE_ORDER` 기준 마지막 단계, 구성에 따라 vector / hybrid / rerank)의 hits 를 순위대로, 최대 20개. 응답용 표기는 `{응답 document_id}#p{page}#{seq}` 로 변환. Vector·BM25·Hybrid·Re-ranking 각 단계 후보는 응답에 넣지 않고 `PipelineResult.retrieval` 에 단계별로 보존(내부 실험 로그). **거부할 때도** 검색이 실행됐으면 최종 단계 hits 를 그대로 담는다(진단용, `evidence` 는 `[]`). 검색 전에 거부(범위 밖 모델만)했거나 검색 자체가 실패했으면 `[]` |

- `pdf_page` 는 청크의 `page_start` 를 그대로 쓴다. manifest 의 `page_citation_rule` 상 `page_start` 는 **PDF 파일 기준 1부터**다. 인쇄 쪽번호(`PDF 페이지 - printed_page_offset`)로 바꾸지 않는다.
- 응답용 청크 ID(`#p622#01`)는 진단용이다. 내부 `chunk_id`(`laser_ko:p0622:0001`)와 상호 변환이 가능해야 한다.
- **근거의 출처는 최종 검색 결과뿐**: 답변이 인용하고 `evidence` 로 내보내는 청크는 `retrieved_chunk_ids` 에 들어간 최종 단계 hits 안에서만 나온다 (B의 최종 결과 → C의 생성·인용 검증).

### 내부 status → 응답
내부 `status` 는 응답에 노출하지 않는다. 내부 기록(`RunRecord`)과 지표(분모 포함)는 그대로 유지한다.

- **오류와 정상 거부를 섞지 않는다**: 응답에서는 `retrieval_error`·`generation_error`·`timeout` 도 `abstained: true` 로 보이지만, 내부 기록에는 원래 status 를 그대로 남긴다. 응답 변환은 기록용 결과가 정해진 뒤 API 계층(`src/brag/app/convert.py`)에서만 한다.
- **기록 경로는 두 가지다**:
  | 경로 | 기록 | 남기는 것 |
  |---|---|---|
  | 평가 러너 `run.py` (공개 DEV·팀 평가셋) | `runs/<id>/records.jsonl` 의 `RunRecord` | 스키마 필드 전체 (지표 계산용) |
  | API 서버 `/agent/invoke` (Runner 호출) | 호출마다 운영 로그 한 줄(JSON). `RunRecord`는 만들지 않음 | `request_id`, 내부 `status`, `error_stage`, `latency_ms`, `abstained`, 근거·버린 인용·검색 결과·LLM 호출 개수. 팀 VM 전용 문답 보관은 운영 로그와 별도 설정 |
  - Runner 질문은 비공개 평가 문항이므로 API 경로에서는 지표용 기록을 만들지 않는다. 오류·타임아웃 비율은 같은 코드로 `run.py` 를 돌려 공개·팀 평가셋에서 본다 (`metrics.py` 는 정상 거부를 `insufficient_evidence` 로만 셈).
- 내부 지표에서 이 오류들은 근거 없음 대응 성공(정상 거부)으로 세지 않는다. 정상 거부는 `insufficient_evidence` 만이다 (`metrics.py` 규칙 그대로).
- Runner 채점에서는 오류 응답이 거부로 보일 수 있으므로, 오류율은 내부 지표(`n_error`, `n_timeout`)로 따로 본다.

| 내부 `status` | `abstained` | `evidence` | `answer` |
|---|---|---|---|
| `answered` | false | 인용 변환 결과 | 생성 답변 |
| `insufficient_evidence` | true | `[]` | 거부 안내 문장 |
| `retrieval_error` · `generation_error` | true | `[]` | 거부 안내 문장 (오류 내용·스택 노출 금지) |
| `timeout` | true | `[]` | 거부 안내 문장 |

- 서버 처리 중 예외가 나도 200 + 거부 형식으로 돌려주고, 서버 로그에 `request_id`·status·단계·지연만 남긴다.
- 실패·타임아웃 레코드를 지우거나 지표 분모에서 빼지 않는다.

## 모델 코드 처리
| 질문 속 모델 | 처리 |
|---|---|
| 대상 10개 중 1개 이상 | 그 모델들로 메타데이터 필터를 걸어 검색하고, 여러 모델이면 모델별로 구분해 답한다 |
| 대상 + 범위 밖 모델 섞임 | 대상 모델만 검색기에 넘긴다 (구현됨). **답변 정책은 팀 합의 대기**: 제안 (A) 대상 모델 근거로만 답하고 범위 밖 모델은 "지원 범위 밖"이라고 명시 — 범위 밖 모델의 수치·기능을 추측하거나 대상 모델 답으로 대신하지 않는다 (A 동의, PR #32). 확정 후 프롬프트·테스트로 강제 |
| 범위 밖 모델만 | 검색 전 거부 (`abstained: true`, 내부 `insufficient_evidence` / `error_stage=out_of_scope`) (발제문: 범위 밖 모델 제외). 현 평가셋에 해당 문항이 적어 별도 테스트·보고 필요 |
| 모델명 없음 | 필터 없이 검색. 근거가 모든 대상 모델에 공통일 때만 답하고, 아니면 거부하며 모델명을 알려 달라고 안내. ⚠ **현재는 프롬프트로만 지시**하며, v0 청크는 문서 단위 태깅(`model_tag_source=document`)이라 **공통성을 보증할 수 없다**. A v1 모델별 태깅 후 코드로 강제하고 회귀 테스트를 추가한다 |

## 인용 구성 (chunk_id → 본문·출처)
- 공용 **`ChunkStore`** 가 서버 시작 시 `data/processed/chunks.jsonl` 을 읽어 `chunk_id → Chunk` 로 보관한다. 본문(`text`)은 생성 프롬프트에만 쓰고 응답에는 넣지 않는다.
- **검색된 근거만 인용**: 답변이 인용한 `chunk_id` 가 최종 검색 결과에 없거나 `ChunkStore` 에 없으면 그 인용은 버리고 로그에 남긴다.
- 답변을 생성했으나 유효한 인용이 하나도 남지 않으면 내부 `generation_error`(근거 없는 단정 방지)로 기록한다. 응답은 위 표대로 거부 형식이다.
- 구현은 C, 청크 파일 형식을 만드는 A가 리뷰한다 (공용 파일이라 다른 역할 1명 승인).

## 실행·평가 조건
- **한 문항 60초**: Runner가 요청을 시작한 순간부터 응답을 다 받을 때까지 (접속·전송·서버 처리·재시도 포함). 넘으면 0점이므로 서버 내부 한도(`brag.runtime.Deadline`)는 네트워크 여유를 두고 그보다 짧게 `configs/` 에 둔다. 한도에 닿으면 내부 `timeout` 으로 기록하고 거부 형식으로 응답한다.
- **재시도**: Runner는 연결 실패 또는 HTTP 500/502/503/504 일 때만 1번 더 시도하며, 같은 60초 안이다. 서버는 그런 오류를 내지 않도록 한다. 4xx·형식 오류·오답은 재시도하지 않는다.
- **호출 방식**: 한 번에 한 문항씩 순차 호출한다. 동시 요청은 오지 않지만 서버가 깨지지 않게 한다.
- **상태 비저장**: 질문끼리 정보를 이어 쓰지 않는다 (앞 질문의 내용·답을 다음 질문의 맥락으로 쓰지 않음). 요청마다 같은 설정으로 처리한다.
- **캐싱과 Memory (운영진 Q&A 답변 2026-11-20 확인)**: 캐싱·Memory 자체는 금지가 아니다. 금지되는 것은 **이전 평가 문항의 질문·답변 정보를 다음 문항에 전달해 답변에 영향을 주는 것**이다 (문항 독립성).
  - 허용: 정규화한 질문 + 모델 + config 해시가 **같을 때만** 적중하는 결과 재사용 캐시. 로컬 실험·공개 DEV·팀 평가에서는 자유롭게 구현·비교한다.
  - 공식 평가 서버에서 켤 경우: 캐시 키·적중 판단에 질문 순서·이전 요청 내용을 쓰지 않고, 한 문항의 처리가 다른 문항의 답변에 영향을 주지 않아야 한다. 켤지는 팀이 정한다 (비공개 문항은 서로 달라 적중 이득은 작으므로 기본값은 `optimization.cache.enabled: false`).
  - Memory를 구현할 때도 같은 원칙: 다른 평가 문항에서 얻은 정보를 저장했다가 답변에 쓰지 않는다.
- 파이프라인 안에서 인터넷 검색 금지 (LLM API 제외). 질문별 수동 보정 금지.
- LLM 호출은 `call_with_retry` 를 거치고 재시도 포함 모든 호출을 `LLMCall` 로 기록한다.

## 공식 모델·Token Usage (운영 공지 2026-11-22, 11/22 개정)
공지 "[필독] RAG League 공식 평가 모델 사용 기준 안내"를 요약했다. 공지와 어긋나면 **공지가 우선**한다.

**공식 모델 (모든 팀 동일)**

| 용도 | 모델 | 설정 위치 | 담당 |
|---|---|---|---|
| 생성 LLM | `gpt-6-luna` | `configs/base.yaml`의 `generation.model` (#22 반영) | C: 배포 설정 확인 |
| Embedding | `text-embedding-3-small` | `configs/base.yaml`의 `retrieval.vector.embedding_model` (#35 반영) | B: 색인 생성·질의 임베딩 연결 및 실제 모델 확인 |

- 공식 평가에서 **금지**: 다른 생성 LLM(다른 OpenAI 생성 모델 포함), Gemini·Claude·Local LLM 병용, 다른 Embedding·**Local Embedding** 모델.
- 질문 처리 중 **추가 LLM 호출**(Query Rewrite, LLM 기반 Reranking 등)도 `gpt-6-luna` 만 쓴다. Embedding 이 필요하면 `text-embedding-3-small` 만 쓴다.
- 목적: 모델 성능이 아니라 RAG 설계·구현(전처리·청킹·메타데이터·Vector/Hybrid·필터·Reranking·근거·거부·캐시·Agent 구조)을 비교.
- B는 색인 생성과 질의 임베딩에서 같은 `retrieval.vector.embedding_model` 값을 읽는다. 색인 메타데이터에 모델명·버전·청크 SHA-256을 남기고, B·C 통합 테스트에서 실제 임베딩 호출 모델과 `usage.embedding_model`이 일치하는지 확인한다.

**일정 (KST)**

| 시점 | 적용 |
|---|---|
| 11/23(월) 09:00 | 공식 모델 필수. Preflight 가 **보고된** 모델을 확인해 다르면 **FAIL** |
| 11/23(월) 하루 | `usage` / `usage.embedding_model` 미반환은 **경고만**, 공식 제출 가능 |
| 11/24(화) 09:00 | `usage`(model·input/output/total tokens)와 `usage.embedding_model` **필수**. 없거나 형식 오류면 Preflight **FAIL** |
| Day-2 (공지 BROTHER10-PUBLIC-v2) | `usage.cache_hit`(bool) **필수**, QSG 2종 문서 ID(`QSG-INKJET-CVT830`·`QSG-LASER-CVL2480`) 인용 허용 |
| Day-3 (11/25 공지) | 토큰 효율 가감점 적용(기본 점수 + 가감점). `usage` 누락은 0토큰으로 인정되지 않음. API 필드 변경은 없음 |
| Day-4 (11/25 09:01:50 공지) | 11/26 도 `BROTHER10-PUBLIC-v2` 공식 PDF 4종 유지, 신규 자료 없음 |

- **Preflight 다시 실행**: 11/23 09:00 이전 PASS 는 11/23 09:00 에, 11/24 09:00 이전 PASS 는 11/24 09:00 에 다시 받아야 한다.

**`usage` 현재 구현 (#35)과 확인할 항목**

- `POST /agent/invoke`는 정상·거부·오류 응답에 `usage`를 반환한다. 리라이트·재시도를 포함해 SDK가 반환한 실측 LLM 토큰(`token_source="measured"`)을 합산한다. 캐시 적중과 추정 토큰은 제외하고, 임베딩 토큰은 현재 합산하지 않는다.
- LLM 미호출 응답은 토큰을 0으로 반환한다. 호출 중 타임아웃이나 예외로 사용량을 받지 못하면 확인된 토큰만 반환하고 서버 로그의 `usage_complete=false`로 구분한다. 0이더라도 실제 사용량을 확인하지 못한 경우가 있다.
- 위 응답 예시는 11/22 공식 모델 공지의 형식을 따른다. 미호출 거부·오류의 값, 재시도와 임베딩 토큰의 합산 범위, 사용량을 받지 못한 호출의 보고 방법은 별도 API v2 상세 공지로 다시 확인한다.
- **공식 순위:** Answer Accuracy → Evidence Accuracy → P95 Latency → Abstention Accuracy → False Answer Rate. Hit@5는 내부 검색 진단 지표이며, 비용은 참고 지표이고, **토큰은 11/25(Day-3)부터 효율 가감점으로 공식 점수에 반영**된다(`docs/EVALUATION_GUIDE.md` §1.1). 공지에 따라 **usage 누락은 0토큰으로 인정되지 않는다**. 위 usage 합산 범위(임베딩 제외, 캐시 적중·추정 제외, 부분 실패 시 확인된 토큰만)가 공식 정의와 같은지는 C 가 공식 계약과 대조해 확인한다.

**확인 필요 (운영진 Q&A 후보)**
1. 발제문 "생성 모델 2개 이상 비교"와 이 공지(다른 생성 모델 금지)의 관계 — 공식 평가 밖 보고서용 실험에서는 다른 모델 비교가 허용되는지.
2. 로컬 **cross-encoder 리랭커**의 허용 범위는 운영진 답변을 확인한다. 그 전까지 공식 평가 경로에는 미확인 cross-encoder와 다른 임베딩·LLM을 사용하는 리랭커를 넣지 않는다.

## 배포·운영 규칙
- **주소**: 사설 IP(교실 Wi-Fi `KANT_16F`, 방화벽에서 포트 인바운드 허용) 또는 `https://` 공개 주소·터널(ngrok, Cloudflare Tunnel 등). `localhost`·`127.0.0.1`·`0.0.0.0`·`file://`·VPN 안쪽 주소는 불가. 서버를 `0.0.0.0` 에 바인딩하는 것은 가능하다 (`uvicorn ... --host 0.0.0.0 --port 8001`). 22·3389·5432·3306 등 관리용 포트는 쓰지 않는다. 외부 주소는 https 필수.
- **고정 버전만 배포**: 제출한 40자리 커밋 SHA(팀 저장소 main 에 push 된 커밋)와 실행 중인 서버 코드·인덱스가 같아야 하고, 평가가 끝날 때까지 바꾸지 않는다. 배포한 SHA·config 를 `docs/DECISIONS.md` 에 기록하고, `/health` 에 `git_sha`·`config_name` 을 함께 담아 확인한다 (선택 필드).
- **서버 유지**: 제출 후 결과가 Portal에 "성공/실패"로 나올 때까지 서버·터널·PC 를 끄지 않는다 (절전 주의). Final 은 12:30 까지. **11/24 18:49 공지: 평가가 끝날 때까지 서버 종료·재시작·배포 금지.** 502 등 운영 서버 문제가 의심되면 제출 번호와 시각을 포함해 Portal Q&A 로 문의한다.
- **Secret 금지**: LLM API 키는 서버 환경 변수로만 둔다. 저장소·응답·로그·제출 메모·주소(쿼리 문자열 포함)에 넣지 않는다.
- **자료 보호**: PDF·청크·색인은 서버 안에만 두고 내려받을 수 있는 경로를 만들지 않는다. 응답에는 인용 위치만 넣는다. 외부 서버에 자료를 올리기 전 수업 정책·이용 조건을 확인한다 (BRIEF §8).
- **Runner 요청 기록**: Runner가 보내는 질문은 비공개 평가 문항이다.
  - 질문 원문·응답이 담긴 서버 로그는 저장소·보고서·시연에 넣지 않는다.
  - 그 질문·정답을 보고 질문별로 프롬프트·설정·코드를 고치지 않는다.
  - 위 제한은 **원문 유출과 질문별 최적화**에 대한 것이다. 운영 로그 조회, 오류·타임아웃 원인 분석, 호출별 원본 usage 확인·보관, 모델별·단계별 토큰·비용·지연·캐시 적중 분석, 운영진 감사용 사용량 검증은 허용이다(Day-3 토큰 효율 평가, `AGENTS.md` '운영 로그·usage'). usage·로그를 조작하거나 호출을 누락해 보고하지 않는다.
  - 성능 기록은 `request_id`·status·지연·토큰·비용 등 스키마 필드만 남긴다. 튜터 Q&A에서 확인한 본인 팀 문답 저장은 `BRAG_RUNNER_ARCHIVE_DIR`를 지정했을 때만 팀 VM의 전용 경로에 적용한다. 기존 운영 로그에는 원문을 기록하지 않는다. [운영 절차](DEPLOY.md#팀-vm의-공식-평가-문답-보관)를 참고한다.

## 제출 절차
- 공식 제출은 2026-11-23(월)~11-29(일) 매일 09:00~22:00 (KST), 팀당 하루 최대 2회. Final 은 2026-11-30 09:00 까지 최종 Endpoint + main 커밋 SHA 를 제출한다.
- Portal 입력값: Team Agent Endpoint, Git Commit SHA(40자리), 제출 메모(선택, 200자 이내, secret 금지).
- 사전 확인(주소 규칙 → `/health` → 공개 질문 1개 형식 확인 → 커밋 SHA)을 통과하면 1회 차감되고, 이후 팀 쪽 원인 실패는 복구되지 않는다.
- **사전 테스트 유효기간(11/24 18:45 적용, 18:49 공지)**: 사전 테스트 통과 후 **10분 이내**에 공식 제출한다. 만료되면 `PRECHECK_EXPIRED` 이며 제출 횟수는 차감되지 않는다. (위 "사전 확인을 통과하면 1회 차감" 문장은 이 공지·`docs/EVALUATION_GUIDE.md` §1.1 의 "Preflight 차감 없음"과 표현이 어긋날 수 있어 C 가 Portal 화면 기준으로 확인한다.)
- 리더보드 대표 기록은 **가장 최근에 성공한 제출**이다 (최고 점수 아님). 이는 리더보드 표시 기준이며 **일일 점수 대표값(그날 FINALIZED 최고 점수, 11/23 포함)과 다르다** (`docs/EVALUATION_GUIDE.md` §1.1). 바뀐 버전은 공개 DEV 질문으로 충분히 확인한 뒤 제출한다.

## 제출 전 체크리스트
- [ ] `GET /health` → 200, `{"status": "ok"}` (10초 이내)
- [ ] `POST /agent/invoke` 에 위 요청을 보내면 `answer`·`evidence` 형식으로 응답
- [ ] 생성 `gpt-6-luna`, Embedding `text-embedding-3-small` 만 사용 (11/23 09:00~)
- [ ] 응답에 `usage`(model·input/output/total tokens·embedding_model·cache_hit) 포함, 실측 토큰 (11/24 09:00~ 필수, cache_hit 은 Day-2 필수)
- [ ] 11/23 09:00, 11/24 09:00 이후 Preflight 를 다시 받아 PASS
- [ ] 근거 없는 질문에서 `evidence: []`, `abstained: true` 로 오류 없이 응답
- [ ] 공개 DEV 10문항이 모두 60초 안에 응답
- [ ] 인증 없이 호출 가능
- [ ] 다른 PC(또는 LTE 등 외부망)에서 제출 주소의 `/health` 접속 확인
- [ ] 제출 주소가 `localhost`·`127.0.0.1`·`0.0.0.0` 이 아님
- [ ] 실행 중인 코드가 main 에 push 된 커밋과 같고 40자리 SHA 를 확인
- [ ] 평가 결과가 나올 때까지 서버를 켜 둘 수 있음
- [ ] 코드·응답·로그·메모에 API 키·비밀번호·토큰이 없음

## 통합 테스트 항목 (공개 질문·자체 테스트 데이터만 사용)
> 현재(PR #18) `tests/test_api.py` 는 **응답 형식·변환 규칙**만 검증한다 (DummyPipeline·가짜 ChunkStore). 아래 항목 중 실제 청크·검색이 필요한 것은 A 의 v0 청크와 B 의 검색기를 연결한 뒤 공개 DEV 질문으로 확인하며, 그 전에는 공식 제출용 품질 검증으로 보지 않는다.

- **실제 데이터 연결 (A·B·C)**: A v0 청크 → B 최종 hits → C `ChunkStore` → `document_id`·`pdf_page`·`evidence` 까지 공개 DEV 질문으로 확인
- **시간 한도 (B·C)**: 서버 한도(`api.server_timeout_s`)는 `pipeline.answer` 전체(모델 필터·Vector·BM25·Re-ranking·생성·재시도)에 적용된다. 검색 단계별 시간은 B 실험 로그에서 측정하고, 실제 구성으로 한도 안에 끝나는지 확인
- 정상 질문 → `answer` 와 `evidence`(문서 ID·PDF 페이지) 반환
- 근거 없는 질문 → `abstained: true`, `evidence: []`
- 범위 밖 모델, 여러 모델, 모델명 없는 질문 → "모델 코드 처리" 대로 동작
- 검색·생성 오류와 타임아웃 → 200 + 거부 형식, 60초 안에 응답
- 요청에 추가 필드가 있거나 비정상 본문이어도 200 + 형식 유지
- 응답이 64KB 이하, `answer` 비어 있지 않음, `evidence` 최대 5개, `retrieved_chunk_ids` 최대 20개
- 응답 문서 ID 가 설정의 여섯 허용값(설명서 2종 + QSG 2종 + v3 브로슈어 2종) 중 하나이고 `pdf_page` 가 정수 또는 null
- **ID·페이지 변환 검증** (A가 만든 실제 청크로):
  - 내부 `chunk_id` → 응답용 청크 ID → 내부 `chunk_id` 왕복 변환이 같은 값으로 돌아옴
  - `evidence[].document_id` 가 manifest `document_id` 의 대응값(`inkjet_ko`→`MAN-INKJET-CVT830`, `laser_ko`→`MAN-LASER-CVL2508`, `qsg_inkjet_ko`→`QSG-INKJET-CVT830`, `qsg_laser_ko`→`QSG-LASER-CVL2480`)과 일치
  - `pdf_page` 가 청크 `page_start`(PDF 기준 1부터)와 같고 문서 쪽수(466 / 633 / 7 / 2 / 8 / 6) 범위 안. 인쇄 쪽번호로 바뀌지 않음
  - 공개 DEV 문항의 정답 근거(문서+페이지)가 `evidence` 에 그대로 나오는지 확인
- `evidence` 의 청크가 모두 `retrieved_chunk_ids` 안에 있음
- 내부 오류·타임아웃 문항의 `RunRecord.status` 가 `insufficient_evidence` 로 바뀌지 않음
