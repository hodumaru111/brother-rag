# A/B/C 기술 계약 및 v0 데이터 인수인계 기준

> 상태: **팀 리뷰 요청** · 역할: A(데이터·평가·PM) / B(검색·최적화) / C(생성·API·운영)
>
> 이 문서는 기존 `docs/ROLES.md`, `docs/SCHEMAS.md`, `docs/API.md`, `docs/EXPERIMENTS.md`, `AGENTS.md`를 **대체하지 않는다.** 원본 계약 및 공식 Runner v1 규격이 우선하며, 아래에서 **기존 확정 규칙 / A 제안 / 담당자 미확정**을 구분한다. 합의되지 않은 값은 확정으로 간주하지 않는다.

## 1. 구현 목표와 작업 경계

**팀 결정 방향:** 첫 연결 목표는 **최소 RAG + 공식 API 정상 동작**. 데이터 → 검색 → 생성 → 근거 반환을 먼저 연결하고, 필수 Vector / Hybrid / Re-ranking 및 생성 모델 2종 비교를 같은 조건에서 진행한다.

| 역할 | 모듈 소유 | 먼저 제공할 인터페이스·산출물 |
|---|---|---|
| **A** @wjs0951467-wq | `src/brag/ingest/`, `data/manifest.json`, `eval/` | 공식 PDF 출처·해시 검증 → 기존 `Chunk` 형식의 v0 JSONL → v1 개선 → 평가셋 |
| **B** @lsh0555 | `src/brag/retrieve/`, `configs/` | `Chunk` 입력 → 단계별 `RetrievalHit`, 모델 필터, Vector → BM25/RRF Hybrid → Re-ranking |
| **C** @hodumaru111 | `src/brag/generate/`, `src/brag/pipeline.py`, `src/brag/app/` 등 | `RetrievalHit` + `ChunkStore` → 근거 기반 생성·거부 → Runner v1 `/agent/invoke` |

**경계:** `src/brag/schemas.py` 및 `src/brag/evaluate/metrics.py`는 이 작업에서 수정하지 않는다. 변경 필요 시 별도 `schema-change` 이슈·PR과 전원 동의를 거친다. 역할별 소유 모듈은 담당자 리뷰를 거친다.

## 2. A → B: v0 청크 계약

### 2.1 데이터 처리 방식

- **[A 제안]** PyMuPDF로 **페이지 단위 v0**를 생성한다. v0는 B의 검색기 연결을 위한 **기준선 데이터**로, 모델별 세부 기능의 정확성을 보장하는 최종 데이터가 아니다.
- **[기존 계약]** 출력은 `data/processed/chunks.jsonl`의 **기존 Pydantic `Chunk` 스키마**를 따른다. JSONL 한 줄이 `Chunk` 하나이며, 중간 결과는 로컬 또는 허용된 팀 공유 방식으로 전달한다.
- **[기존 계약]** `document_id`는 `inkjet_ko` / `laser_ko`; `page_start`와 `page_end`는 **PDF 파일 기준 1부터** 센 페이지. v0는 같은 페이지 번호로 채운다.
- **[기존 계약]** `chunk_id` 형식은 `{document_id}:p{page_start:04d}:{seq:04d}`이며 유일해야 한다. `model_tag_source=document`는 문서 단위 태깅의 한계를 명시한다.
- **[안전 기준]** `applicable_models`에는 지정된 10개 제품 중 **해당 설명서 계열의 대상 모델만** 들어간다. 페이지에 실제로 등장하는 적용 모델이 더 좁은 경우 v0가 과도하게 태깅될 수 있으므로 **모델별 사실 검증은 v1에서 수행**한다.
- `source_url`, `version`, `collected_at`, `document_type`, `title`, `section`, `chunk_type`, `text` 등 **스키마에서 요구하는 모든 필드**를 원본 규칙에 맞춘다. `collected_at`은 실제 수집 기록을 확인해 채우며 만들어 내지 않는다.
- v0 전달 전: JSONL 파싱·Pydantic 검증, 파일 SHA-256, 문서별 페이지/청크 수, 빈 페이지·추출 누락, 모델/문서 계열 혼합 여부를 검사한다.
- **[A v0 현황 · 로컬 확인]** A의 v0 작업(Manifest 보완 + 페이지 단위 청킹, 별도 후속 PR)은 로컬에서 다음까지 확인했다. 코드·Manifest는 해당 PR이 머지되기 전까지 이 문서 PR에 포함되지 않으며, 청크 JSONL은 Git에 올리지 않는다.
  - Manifest `source_url`에 **공식 PDF URL** 반영 (`inkjet_ko`: `.../cv_dcpt830dw/kor/PDF/PDF.pdf`, `laser_ko`: `.../cv_dcpl2508dw/kor/PDF/PDF.pdf`).
  - **잉크젯 466페이지 + 레이저 633페이지 = 1,099개 청크** 생성, `Chunk` 스키마 검증 완료 (`chunk_id` 1,099개 모두 유일, 페이지는 문서별 1~466 / 1~633을 빠짐없이 1회씩).
  - **한계:** 모든 청크가 `model_tag_source=document`, 즉 **문서 단위 모델 태깅**이다. 같은 설명서 계열이면 모든 대상 모델이 `applicable_models`에 들어가므로 페이지 안의 절·표·모델별 차이는 반영되지 않는다. 절·표·모델별 정확한 태깅은 **v1 개선 예정**이다. 따라서 v0는 검색기 연결용 기준선이며, 모델별 사실의 정확성(인용 검증의 교차 모델 차단 포함)은 v1 전까지 보장하지 않는다.
- **절대 금지:** PDF 원본, 추출 텍스트, 청크 JSONL, 임베딩/색인 파일을 Git에 커밋하지 않는다. Git에는 **재현 가능한 코드·설정·문서·수치 요약만** 남긴다.

### 2.2 v1 개선 방향

- **[A 제안 / B 검토]** 절·소제목·절차·표 행·각주에 맞춰 청크 경계를 개선하고, 표 제목·열 이름·단위·모델별 예외를 함께 보존한다.
- `관련 모델:` 문구와 표의 모델별 행/열 등으로 `applicable_models`를 좁히고, `model_tag_source=section|table_row|manual_fix` 등 근거를 기록한다.
- 대상 10종 밖의 형제 모델은 대상 모델의 기능·사양에 섞지 않는다.
- 청크 크기·중복/오버랩·표 전개 방식은 **검색 Hit@5와 인용 정확도 측정 후** A/B가 정한다. 임의의 고정 토큰 수를 확정 규칙으로 선언하지 않는다.

## 3. B → C: 검색기와 생성기 연결

- **[기존 계약]** B 검색 단계는 `RetrievalHit`(`chunk_id`, `rank`, `score`, `document_id`, `page_start`, `page_end`, `applicable_models`)를 반환한다. **검색 로그에는 청크 본문을 넣지 않는다.**
- Vector·BM25·Hybrid·Re-ranking 단계별 후보·순위·점수는 `PipelineResult.retrieval`에 보존한다.
- **[팀 방향]** NumPy 벡터 검색을 단순 기준선으로 삼고, 기존 발제문 요구에 따라 BM25+Vector Hybrid, Re-ranking 구현·비교를 진행한다. 다른 벡터 DB 제품 비교는 **추가 실험 후보**이며 현재 본 계약에서 필수로 선언하지 않는다.
- **[기존 설계]** C의 `ChunkStore`가 `chunk_id → Chunk`로 원문을 조회해 생성 프롬프트를 구성하며, **최종 검색 단계에서 실제 선택된 청크만** 답변 근거로 허용한다.
- **[기존 계약 · `docs/API.md` "모델 코드 처리" 참조] 모델 필터 입력 규칙** (B 검색기 호출 전에 C의 `pipeline.py`가 질문의 모델 언급을 판정한다):

  | 질문 속 모델 | `Retriever.search(query, models, top_k)` | 비고 |
  |---|---|---|
  | 모델명 없음 | `models=[]` → 필터 없이 검색 | 근거가 모든 대상 모델에 공통일 때만 답변, 아니면 거부하며 모델명 안내 |
  | 대상 10개 중 1개 이상 | `models=[대상 모델들]` → 해당 모델 청크만 검색 | 범위 밖 모델이 섞여 있으면 **대상 모델만** 넘긴다 |
  | 범위 밖 모델만 | **검색기를 호출하지 않고 거부** | `retrieved_chunk_ids: []` |

  `models=[]`는 오직 "모델명 없음"을 뜻한다. 범위 밖 모델만 있는 질문이 빈 목록으로 검색기에 전달되어 필터 없이 검색되면 안 된다. 두 경우의 구분에는 대상 모델 코드만 돌려주는 `in_scope_codes`가 아니라 범위 밖 언급까지 알려 주는 `extract_models`(`ModelMention.in_scope`)가 필요하다.
- **`retrieved_chunk_ids` / `evidence` 규칙** (`docs/API.md`, `src/brag/app/convert.py` 기준):
  - 검색을 수행했다면 답변을 거부(정상 거부, 생성 오류, 타임아웃 등)해도 **최종 검색 단계 hits를 순위 순서대로 담는다. 최대 20개.** 이 경우 `evidence`는 `[]`.
  - 검색 전 거부(범위 밖 모델만)와 검색 실패(`retrieval_error`)는 **빈 목록 `[]`**.
  - `evidence`는 최종 hits에 있고 `ChunkStore`에 실재하며 질문 모델에 적용되는 인용만, (문서, 페이지) 중복 제거 후 **최대 5개**.
- **[B 결정 필요]** 임베딩 모델명·버전/벡터 차원, 한국어 BM25 토크나이저, 리랭커, 후보 `top_k`, RRF 결합 설정. 모델·숫자는 `configs/*.yaml`에서 관리한다.
- **[B/C 공동 확인]** 최초 Vector 검색기부터 실제 v0 `Chunk`를 읽어 C 생성기까지 연결하는 **최소 end-to-end 테스트**를 만든다.

## 4. C: 공식 Runner API 변환 계약

- 공식 평가 API는 **`GET /health`와 `POST /agent/invoke`**, 인증 없음, `question`·`request_id` 요청, `answer`·`evidence` 필수 반환. `/agent/invoke`는 정상 형식의 HTTP 200 JSON, 64KB 이하로 응답하며 제한은 **Runner 시점부터 전체 60초**다.
- **내부 데이터 ID는 변경하지 않고 C의 API 계층에서 공식 ID로 변환**한다:
  - `inkjet_ko` → `MAN-INKJET-CVT830`
  - `laser_ko` → `MAN-LASER-CVL2508`
- `evidence[].pdf_page = Chunk.page_start` (PDF 파일 기준 1부터; 인쇄 쪽번호 아님). 각 문서 페이지 범위는 잉크젯 1~466, 레이저 1~633.
- **청크 ID 변환** (`src/brag/app/convert.py`): 내부 `{document_id}:p{page_start:04d}:{seq:04d}` ↔ 응답용 `{공식 document_id}#p{page}#{seq:02d}`. 응답 쪽 **페이지 번호는 0으로 채우지 않고**, 순번만 2자리로 채운다. 예: `laser_ko:p0622:0001` → `MAN-LASER-CVL2508#p622#01`. 역변환(`to_internal_chunk_id`)도 구현돼 있다. 두 방향을 실제 v0 청크로 검증한다.
- **오류 구분과 기록 경로** (`docs/API.md` "기록 경로"): 내부 `insufficient_evidence`·`retrieval_error`·`generation_error`·`timeout`은 평가 러너 `run.py`(공개 DEV·팀 평가셋)의 `RunRecord` 또는 API 서버 로그에서 구분하고, 응답에서는 모두 거부 형식으로 변환한다.
  - **`RunRecord`는 평가 러너(`run.py`)에서만 만든다.**
  - Runner가 호출하는 **`/agent/invoke`에서는 `RunRecord`·파일을 만들지 않는다.** 비공개 평가 문항을 기록해서는 안 되기 때문이다.
  - `/agent/invoke`의 서버 로그에는 호출마다 한 줄로 **허용된 메타데이터만** 남긴다: `request_id`, 내부 status, `error_stage`, 지연(ms), `abstained`, 근거·버린 인용·검색 결과·LLM 호출 개수. **질문 원문·답변·청크 본문은 남기지 않는다.**
- 공식 Runner 경로는 이전 질문의 Memory를 읽거나 쓰지 않는다. Memory는 별도 시연용 `/chat`으로 분리한다(`docs/MEMORY.md`).
- **[C 결정 필요]** 생성 모델 2종, 프롬프트 버전·인용 방식, 응답 형식·예외 테스트, 배포 환경. 동일 검색 결과·프롬프트로 생성 모델을 비교한다.

## 5. A ↔ B ↔ C 통합 확인 및 실험 원칙

1. **A → B:** v0 `Chunk` JSONL + 생성 명령·의존성·해시·검증 요약 전달(원문/청크는 Git 외 허용 방식으로 전달).
2. **B → C:** 최종 검색 hits + 단계별 검색 결과, 실제 v0 문서·페이지 검증.
3. **C → A:** 공개 DEV 문항을 사용한 API 응답·`RunRecord` 및 진단 결과 제공. 비공개 Runner 질문·답변은 보관·공유하지 않는다(`/agent/invoke`는 `RunRecord`를 만들지 않으므로 C→A 전달은 `run.py`로 돌린 공개 DEV·팀 평가셋 기록에 한한다).
4. **A:** 공개 DEV 10문항의 정답 근거 페이지 확인, 팀 평가셋(목표 50: dev 40 / holdout 10) 작성. 평가셋 작성자와 근거 검수자를 분리한다.
5. 검색 전략 비교는 평가 질문·생성 모델·프롬프트·top_k를 고정해 수행하고, 각 실험에서 한 변수만 바꾼다. Hit@5, Answer/Evidence Accuracy, P95, 토큰·비용·오류를 별도로 기록한다.
6. **배포(미확정 · C 제안):** 서버 위치는 구현 전에 고정하지 않는다. KANT_16F 내부 IP는 **사전 테스트용으로 먼저 검증**하되 한계가 있다 — IP가 바뀌면 Portal Endpoint를 다시 등록하고 사전 테스트를 다시 해야 하며, Wi-Fi/VLAN 구성에 따라 PC 간 접속이 막힐 수 있다(운영진 긴급 공지). 따라서 **외부 HTTPS(무료 VM 등)를 최종 후보로 함께 준비**하고, 접근성·안정성 검증 결과로 최종 결정한다. 어느 쪽도 현재 확정된 것이 아니다.
7. 캐시는 운영진 Q&A 결과와 공식 규격을 우선한다. **팀 결정: Runner 제출 서버의 답변 캐시는 현재 기본 off**, 로컬/팀 평가에서는 별도 실험. Memory와 캐시는 서로 다른 기능이다.

## 6. 담당자가 정해서 공유할 기술 항목

| 항목 | 주담당 | 현 상태 | 결정·검증 기준 |
|---|---|---|---|
| v0 PDF 파서·기본 청킹 | A | **PyMuPDF·페이지 단위 제안** | 실제 2개 PDF 추출·스키마 검증 |
| v1 청킹·모델 적용 범위 | A + B | 미확정 | 표·각주·모델 차이 검수 및 Hit@5 |
| 임베딩 모델·벡터 차원 | B | 미확정 | 한국어 모델/사양 질문 검색 및 재현 |
| BM25 토크나이저·RRF 설정 | B | 미확정 | 모델 코드·숫자·단위 검색 성능 |
| Re-ranking 모델 | B | 미확정 | Hit@5/EvAcc 대비 CPU P95 |
| 후보 검색 수·최종 Top-K | B + C | 미확정 | 정확도·토큰·시간 비교 |
| 생성 LLM 2종·프롬프트 | C | 미확정 | 동일 검색 결과 replay 비교 |
| Memory → 모델 필터 → 리라이트 순서 | B + C | **설계 문서 반영** | 모델·조건 보존, Runner 무상태 |
| Runner 배포·API 사전 테스트 | C | **미확정** (내부 IP 사전 테스트 + 외부 HTTPS 후보 준비) | 다른 PC에서 /health·/agent/invoke 호출, IP 변경·VLAN 차단 위험 확인 |
| 평가셋 50문항(dev 40/holdout 10) | A | 팀 방향 | 작성·검수 분리, 원문 근거 검증 |

## 7. 본 PR 범위와 후속 실행

- **이 PR은 문서만 추가한다.** `schemas.py`, `metrics.py`, `configs/`, 실제 코드·데이터 파일을 변경하지 않는다.
- A의 v0 구현은 별도 브랜치에서 로컬 검증까지 진행 중이며(위 §2.1 현황), 이 문서의 합의 사항(공식 `source_url`, 유일한 `chunk_id`, 페이지 범위)을 따른다. 문서 리뷰에서 계약을 합의한 다음 A는 별도의 **Manifest 보완 → PyMuPDF 페이지 청크 v0 생성·검증 → B 인수인계** 구현 이슈로 진행한다.
- B/C의 모델·토크나이저·LLM 선택은 각 소유자가 실험 결과를 근거로 결정하고 `docs/DECISIONS.md`·설정에 반영한다.

**리뷰 요청:** B는 `Chunk` 인수인계·검색 계약/미결정 기술 항목을, C는 `ChunkStore`·Runner 응답 ID 변환·evidence 규칙을 중점 확인해주세요.
