# 범용 수집 P2 — PDF 파서 (`src/brag/ingest/universal/`)

추적 이슈: #107. **P1(#108) 위에 쌓는 별도 PR 이다**(기준 브랜치 `feat/A-universal-ingest-p1`). 운영 PDF 파이프라인(`brag.ingest.pipeline`)·`brag.schemas`·manifest·청크·색인은 변경하지 않으며, 이 문서의 청크는 운영 `Chunk` 계약을 대체하지 않는 임시 실험 구조다. **검색 정확도·공식 점수·실제 토큰 절감 효과는 미검증**이다.

## 아키텍처
```
read_and_detect ─(pdf)→ probe_pdf ─(ok)→ extract_pdf ──→ validate_pdf_source ─→ chunk_pdf ─→ validate_chunks ─→ 기록
  암호화·손상·쪽 수 한도            쪽 단위 Primary → 게이트 → 쪽 단위 Fallback        전략 4종
```
| 모듈 | 책임 |
|---|---|
| `detector._detect_pdf` / `parsers/pdf.probe_pdf` | 열기·암호화(`needs_pass`/`is_encrypted`)·손상(열기 실패·0쪽·MuPDF 가 **복구한** 파일)·쪽 수 한도 확인. 본문은 읽지 않고 **우회하지 않는다** |
| `parsers/pdf.py` | Primary `PyMuPdfExtractor`(본문·블록 bbox·이미지·목차·`find_tables`), Fallback `PdfPlumberExtractor`(줄→문단 블록, 표). 라이브러리는 지연 import |
| `pdf_pipeline.py` | 쪽 단위 추출·게이트·Fallback·상태 판정, 쪽별 이벤트 로그, 블록 생성(제목 경로·표 블록) |
| `pdf_chunker.py` | 청킹 4전략(page·section·table_row·parent_child) |
| `validator.validate_pdf_source` | 쪽 번호·순서·bbox·블록↔쪽 본문 일치·깨진 글자·민감정보 의심 |
| `bench.py` | 전략 오프라인 비교, 합성 설명서 PDF 생성기 |
의존성은 기존 `ingest` extra(`pymupdf==2.1`, `pdfplumber==0.11.10`)만 쓰며 **새 의존성은 없다**.

## Primary / Fallback 정책 (쪽 단위)
쪽마다 독립적으로 처리한다. 정상 쪽은 다시 처리하지 않고, 실패한 쪽만 대체 파서를 **한 번** 시도한다(`max_attempts_per_page=2`, 무한 재시도 없음). 대체 파서는 필요할 때만 열고, **쪽 수가 Primary 와 다르면 쓰지 않는다**(쪽 대응을 믿을 수 없음).

| 전환 조건(품질 게이트) | 사유 코드 |
|---|---|
| 쪽 추출 예외 | `page_error` |
| 본문 없음(추출 누락) | `empty_page` |
| 깨진 글자(U+FFFD·사설 영역) 비율 1% 초과 | `text_garbled` |
| 표 감지 오류 | `table_extraction_failed` |
대체 파서 결과도 **같은 게이트**를 통과해야 한다. 파서별 결과 차이는 쪽 기록(`attempts`, `parser`, `chars`, `blocks`, `tables`)에 남는다.

| 쪽 상태 | 의미 |
|---|---|
| `OK` | Primary 정상 |
| `RECOVERED` | 대체 파서로 복구(구조 종류 보존) |
| `DEGRADED` | 본문은 있으나 표 구조 불확실(`table_structure_unknown`) 또는 글자 깨짐(`text_garbled`) |
| `NEEDS_OCR` | 이미지만 있고 텍스트 없음(`image_only_page`), 또는 쪽의 50% 이상이 이미지인데 본문 30자 미만(`low_text_image_page`) |
| `BLANK` | 텍스트도 이미지도 없는 **진짜 빈 쪽**(오류 아님) |
| `FAILED` | 두 파서 모두 실패 |
**금지**: 암호화·손상·쪽 수 한도·쪽 글자 수 한도(`limit_exceeded`)는 대체 파서로 우회하지 않는다(한도 초과 쪽은 대체 파서를 호출하지 않고 `FAILED`). 암호는 시도하지 않는다. LLM API Failover 와는 별개다(C 담당·후속 통합).

**문서 상태**: 쓸 수 있는 쪽이 없으면 `NEEDS_OCR`/`FAILED`/`SKIPPED`. 일부 쪽이 `NEEDS_OCR`·`FAILED` 이면 `DEGRADED` + `incomplete_pages`(`--allow-degraded` 로도 색인 보류, 정상 쪽의 청크는 보존). `DEGRADED` 쪽만 있으면 `DEGRADED`(`--allow-degraded` 로 허용 가능), 대체 파서로 복구한 쪽만 있으면 `RECOVERED`, 아니면 `OK`. 민감정보·`restricted` 권한은 `REVIEW_REQUIRED`(P1 과 동일).

### OCR 필요 상태
이번 단계에는 OCR 이 **없다**(외부 OCR API 호출도 없음). 텍스트 레이어가 없는 쪽은 `NEEDS_OCR` 로 기록하고 본문을 만들어 내지 않는다. 빈 쪽(`BLANK`)과 이미지 쪽(`NEEDS_OCR`)은 이미지 유무(`get_image_info`)로 구분한다. 텍스트와 작은 이미지가 섞인 쪽은 `OK`(이미지 개수·넓이 비율만 기록).

## 데이터 모델 (PoC 전용)
- `Locator("pdf_page", page_start, page_end, bbox, heading_path)`: **PDF 1-based 쪽**(인쇄 쪽번호 아님), bbox = 쪽 좌표.
- 블록: `heading`(목차 제목과 일치하는 블록, `level`), `paragraph`, `table`(헤더·행 범위·`title`·추출기 기록), `page`(쪽 전체 본문 = 운영 `clean_text(get_text("text"))` 와 동일). 표 안의 텍스트 블록은 중복되지 않게 표 블록으로 대체한다.
- 제목 경로는 목차 위치 기반(블록 첫 줄이 목차 제목과 같으면 그 지점에서 갱신, 못 찾은 항목은 쪽 시작에서 적용). 쪽 단위 절 정보는 운영 `sections_by_page` 와 같은 규칙으로 따로 계산한다.
- 청크 ID: `{doc_id}:pg{page_start:04d}:{순번:04d}`(운영 `…:p####:####` 와 의도적으로 다름). `applicable_models`·Brother 모델을 만들지 않는다.
- `SourceDocument.pdf`: `page_stats`(전체·정상·빈·OCR 필요·Fallback 시도·복구·구조 손실·실패 쪽 수)와 쪽별 기록(`page`, `status`, `reason`, `parser`, `attempts`, `chars`, `blocks`, `tables`, `images`, `flags`) — **본문 없음**, 결정적.

## 청킹 전략
| 전략 | 동작 |
|---|---|
| `page`(기준선) | 쪽마다 1청크, 분할하지 않음(운영 v0 와 같은 단위) |
| `section`(실험) | 제목 경로가 바뀌면 새 청크, 문단은 목표 글자 수까지 병합, 표는 쪼개지 않음. 쪽 끝에 홀로 남은 제목만 다음 쪽 본문과 묶고 실제 쪽 범위 p→p+1을 보존한다(`heading_carried`) |
| `table_row` | `section` + 표를 행 묶음으로 나누고 **표 제목·헤더를 매 청크에 반복**(`context_header`, 원문 커버리지에는 미포함). 첫 묶음은 헤더를 원문 구간으로 포함 |
| `parent_child` | 부모 = 쪽 전체 본문, 자식 = 같은 쪽의 `section` 청크(`parent_uid`). 부모는 기본 색인 및 커버리지·중복 계산에서 제외. 이전 쪽 끝 제목은 원래 쪽에 보존해 다음 쪽 본문을 이전 부모에 연결하지 않는다 |
표는 `find_tables` 가 찾은 것만 쓰며 **셀 값을 만들어 내지 않는다**. 헤더는 근거가 있을 때만(첫 행이 헤더 모양이고 어떤 열이 나머지 행에서 숫자 위주) 인정하고, 아니면 모두 데이터 행으로 두며 `header_uncertain` 으로 남긴다. 표 제목은 바로 앞 문단이 `표 N`/`Table N` 형식일 때만 쓴다.
검증 불변식(P1 과 동일): 원문 누락 `COVERAGE_MISSING`, 선언된 overlap 은 정상, 부모-자식은 제외, 비의도적 중복 `UNINTENDED_DUPLICATE`.

## 표·각주 처리 한계
- 표는 **선이 그려진 표**(기본 lines 전략)만 감지한다. 선 없는 표·병합 셀이 많은 표·회전된 표는 놓칠 수 있고, 놓친 경우 표 구조 없이 본문 텍스트로만 남는다(구조 손실을 감지하지 못함 — 표가 있었는지 알 수 없기 때문). 감지 중 **오류**가 난 경우만 `table_extraction_failed` → `DEGRADED` 로 기록한다.
- 각주·표 연결(#105) 메타데이터와 직접 연동하지 않는다(미병합 코드에 의존하지 않음). 각주 본문은 일반 텍스트 블록이며 쪽을 넘는 표·각주 연결은 구현하지 않았다.
- CLI/`PipelineConfig`의 기본은 `page`와 표 감지 OFF다. 구조 전략도 표 구조가 필요하면 `--pdf-tables`로 명시한다. `--no-pdf-tables`도 유지하며 두 옵션은 상호 배타적이다. 명시 옵션이 기본값보다 우선하며 최종 선택은 `pdf.tables_enabled`, `pdf.chunk_strategy`에 기록한다. 저수준 `extract_pdf(PdfPolicy())` 및 `compare_strategies()`의 기존 표 ON 기본은 호출 호환성을 위해 유지하므로 직접 호출에서는 의도를 명시한다.
- 다단·세로쓰기·복잡한 읽기 순서는 PyMuPDF 의 블록 순서를 그대로 따른다.

## 구조화 로그 (쪽 단위 확장)
P1 의 이벤트 로그 필드에 `page_number` 를 추가했다(어휘: stage `page`·`extract`, event `summary`). 쪽마다 `page → attempt`(Primary/Fallback, `error_type`·`latency_ms`·`character_count`·`block_count`) → 전환 시 `fallback_switch` → `recovered`/`degraded` → `final`(`OK`·`RECOVERED`·`DEGRADED`·`NEEDS_OCR`·`FAILED`·`SKIPPED`=빈 쪽)가 남고, 문서마다 `extract → summary`(쪽 집계: `total=5 ok=2 blank=1 needs_ocr=1 fallback_attempted=2 fallback_recovered=0 degraded=0 failed=0`)가 남는다. 실패와 복구 기록은 모두 보존되고 PDF 본문·개인 경로·개인정보·예외 문자열은 기록하지 않는다(고정 오류 코드 메시지). 로그의 비결정 필드는 청크 ID·콘텐츠 SHA 에 영향을 주지 않는다.

예(쪽 2 의 Primary 오류가 Fallback 으로 복구된 경우, `tests/test_universal_pdf.py`):
```
page 2  attempt          failed   page_error       pymupdf     attempt=1
page 2  fallback_switch  switch   page_error       pdfplumber  attempt=2
page 2  attempt          ok       -                pdfplumber  attempt=2
page 2  recovered        RECOVERED -               pdfplumber  fallback_reason=page_error
page 2  final            RECOVERED                 pdfplumber
```

## 기존 PDF 파이프라인과 동등성
기존 `brag.ingest.pipeline.create_chunks` 와 universal PDF 추출을 **쪽 텍스트·쪽 번호·절 정보**로 비교한다(`tests/test_universal_pdf.py::test_equivalence_with_production_page_chunking`). 데이터 모델이 달라 JSON 전체의 바이트 동일성은 요구하지 않으며(청크 ID 형식·필드가 다름) 기존 운영 산출물은 기존 경로가 보장한다.
- 합성 PDF(빈 쪽·이미지 쪽·목차 포함): 쪽별 정제 텍스트 동일, 쪽 순서·1-based 번호 동일, 목차·절 정보 동일, 운영이 `empty` 로 보고한 쪽은 universal 에서 `BLANK`/`NEEDS_OCR` 로 구분 분류, 쪽 누락 없음.
- 기존 청크 ID 규칙(`laser_ko:p0001:0001`)·출력 형식 불변: universal 실행 전후로 `create_chunks`→`write_jsonl` 출력이 **바이트 동일**(테스트로 확인).
- 운영 `data/` 폴더 파일 목록·크기와 `schemas.py`·`metrics.py`·`ingest/pipeline.py` 해시가 universal 실행 전후로 불변.
- **실제 공식 PDF(로컬 읽기 전용 점검, 산출물 저장·커밋 없음)**: QSG 잉크젯 7쪽 — 쪽 텍스트 7/7 동일, 절 정보 7/7 동일, 쪽 집합 동일. QSG 레이저 2쪽 — 2/2·2/2 동일. **대형 매뉴얼 `laser_ko` 633쪽 — 쪽 텍스트 633/633, 절 정보 633/633 동일, 쪽 집합 동일**, 로그 필드 위반 0, 상태 `OK`(Fallback 0, 빈·OCR 필요·실패 쪽 0). 추출 결과: 블록 9,489개·제목 429개·표 207개, 청크 수(전략별 검색 단위) page 633 / section 1,277 / table_row 1,562 / parent_child 자식 1,277(+부모 633).

## 오프라인 청킹 비교 (문자 수·**추정** 토큰)
`python -m brag.ingest.universal.bench --synthetic [--target-chars N --max-chars N --overlap-chars N]` (합성 7쪽 설명서: 제목 계층 8개, 29행 표, 빈 쪽 1, 스캔 쪽 1 → 정상 쪽 5). **임베딩·LLM 호출 없음.** 정답 구간 포함률·가상 Top-K 는 어휘 겹침 기반 **대용 지표**이고, 토큰은 글자 기반 **추정**(`measured=false`)이다.

아래 비교 표는 이전 `d9d2090`의 표 ON/문자열 비교 결과를 보존한 이력이다. 현행 기본값/정규화 결과 또는 검색 성능으로 사용하지 않는다. 현재 벤치마크는 `|`와 공백·줄바꿈을 정규화하되 표 사실에는 실제 같은 페이지·같은 행의 원문을 요구한다. 합성 page 근거 포함은 표 ON 5/5, OFF 4/5이며 OFF에서 행 범위를 확정할 수 없는 사실 1개를 별도 표시한다. 이는 실제 근거 부재나 검색 실패의 판정이 아니다.

당시 정책(목표 1000 / 최대 1500 / overlap 100):
| 지표 | page | section | table_row | parent_child |
|---|---:|---:|---:|---:|
| chunks | 5 | 8 | 9 | 8 |
| parent_chunks | 0 | 0 | 0 | 5 |
| chars_mean | 516.2 | 338.4 | 300.6 | 338.4 |
| chars_median | 415 | 365 | 347 | 365 |
| chars_p95 | 728 | 537 | 517 | 537 |
| chars_max | 728 | 537 | 517 | 537 |
| chars_total | 2581 | 2707 | 2705 | 2707 |
| duplicate_char_ratio | 0.0 | 0.0067 | 0.006 | 0.0034 |
| source_coverage | 1.0 | 1.0 | 1.0 | 1.0 |
| validation_errors | 0 | 0 | 0 | 0 |
| headings_with_body | 0/0 | 7/8 | 7/8 | 7/8 |
| tables_split_across_chunks | 0 | 0 | 0 | 0 |
| gold_contained | 4/5 | 5/5 | 5/5 | 5/5 |
| gold_min_containing_chars_mean | 541.5 | 385.8 | 381.8 | 385.8 |
| virtual_top8_context_chars_mean | 2581.0 | 2707.0 | 2290.0 | 2707.0 |
| virtual_top8_gold_hit | 4/5 | 5/5 | 5/5 | 5/5 |
| est_tokens_total(추정, measured=false) | 1280 | 1315 | 1315 | 1315 |

작은 청크 정책(400 / 600 / 60):
| 지표 | page | section | table_row | parent_child |
|---|---:|---:|---:|---:|
| chunks | 5 | 11 | 12 | 11 |
| parent_chunks | 0 | 0 | 0 | 5 |
| chars_mean | 516.2 | 245.5 | 227.7 | 245.5 |
| chars_median | 415 | 245 | 241 | 245 |
| chars_p95 | 728 | 517 | 476 | 517 |
| chars_max | 728 | 517 | 476 | 517 |
| chars_total | 2581 | 2701 | 2732 | 2701 |
| duplicate_char_ratio | 0.0 | 0.0045 | 0.0164 | 0.0023 |
| source_coverage | 1.0 | 1.0 | 1.0 | 1.0 |
| validation_errors | 0 | 0 | 0 | 0 |
| headings_with_body | 0/0 | 6/8 | 6/8 | 6/8 |
| tables_split_across_chunks | 0 | 0 | 1 | 0 |
| gold_contained | 4/5 | 5/5 | 5/5 | 5/5 |
| gold_min_containing_chars_mean | 541.5 | 333.8 | 305.0 | 333.8 |
| virtual_top8_context_chars_mean | 2581.0 | 1914.2 | 1825.2 | 1914.2 |
| virtual_top8_gold_hit | 4/5 | 5/5 | 5/5 | 5/5 |
| est_tokens_total(추정, measured=false) | 1280 | 1314 | 1328 | 1314 |

해석(과해석 금지):
- 합성 문서는 매우 작다(원문 약 2.6k자). 지표는 **전략의 동작을 보이는 예시**이며 실제 매뉴얼의 효과를 예측하지 않는다.
- 청크 수가 늘고 평균 글자 수가 줄어도 **실제 RAG 토큰 비용이 줄었다는 뜻이 아니다**: 비용은 검색이 가져오는 청크 수·리랭킹 입력·생성 컨텍스트에 달려 있고, 청크가 작으면 같은 근거를 위해 더 많은 청크가 필요할 수 있다.
- 표 정답(`M500 | 45 | 175`)은 `page` 전략(쪽 전체 본문)에서는 셀이 줄바꿈으로 흩어져 포함되지 않고, 표·행 구조를 보존하는 전략에서만 포함된다(대용 지표 4/5 → 5/5).
- `table_row` 는 헤더·제목 반복으로 중복 글자 비율이 올라간다(작은 정책 0.0164 vs `section` 0.0045).
- 실제 제공자 토큰·검색 정확도·공식 점수 변화는 **통합 평가 전까지 미검증**이다.

## 실행
```bash
python -m brag.ingest.universal -i <PDF|폴더>... -o <출력 폴더> \
    [--pdf-strategy page|section|table_row|parent_child] [--max-pages 2000] \
    [--no-pdf-fallback] [--no-pdf-tables] [--allow-unknown-permission] [--allow-degraded] [--strict]
python -m brag.ingest.universal.bench --synthetic        # 전략 비교(합성 PDF)
python -m brag.ingest.universal.bench --pdf a.pdf b.pdf  # 사용자 PDF 비교(정답 구간 없음)
```
`pymupdf`·`pdfplumber`(기존 `ingest` extra)가 필요하다. 없으면 PDF 는 `UNSUPPORTED`(`dependency_missing:pymupdf`)로 기록한다.

## 테스트 결과
`tests/test_universal_pdf.py` 44개(모두 합성 PDF, 실행 중 임시 경로 생성): 정상(다쪽·목차·한영·표·이미지 혼합·빈 쪽·스캔)·실패/보안(암호화·손상·복구된 파일·확장자·쪽 수/크기/쪽 글자 한도·의존성 없음)·Fallback(Primary 성공·오류·품질 실패·글자 깨짐·표 실패·전체 실패·정상+실패 혼합·최대 시도·대체 파서 불가·쪽 수 불일치)·데이터 품질(위치·텍스트 동일성·표 헤더/행·Parent-Child·원문 누락·overlap/중복·결정성·순서 독립)·로깅(순서·실패/복구 기록·민감정보 비노출·덮어쓰기 금지·집계)·시스템 불변(운영 파이프라인·data·소스 해시).

## 알려진 한계
- 실제 OCR·스캔 문서 처리는 없다(`NEEDS_OCR` 로 기록만).
- 표는 선이 있는 표 위주, 각주·표 연결 메타데이터(#105)와 연동하지 않는다.
- 쪽 단위 Fallback 의 pdfplumber 블록은 줄 간격 휴리스틱으로 묶은 문단이라 Primary 와 블록 경계가 다를 수 있다(쪽 본문은 별도로 보존).
- `title`·`language` 는 내용에서 뽑는다(문서 목록에 본문 일부가 들어갈 수 있음). 민감정보 의심 문서는 `REVIEW_REQUIRED` 로 색인 보류.
- 이전 성능 이력(로컬 1회): `laser_ko` 633쪽 추출 **표 감지 켬 653초 / 끔 1.9초**(운영 `create_chunks` 0.8초). 이번에는 대형 매뉴얼 표 ON을 반복하지 않았다. 현재 CLI 기본은 page/표 OFF이며 구조가 필요할 때 명시적으로 켠다.

## B 리뷰 보완 및 실제 검증 (2026-11-25)

- 페이지마다 UID 순번을 1부터 부여한다. 같은 doc_id·정책에서 앞 페이지 분할 변화가 뒤 페이지 UID를 바꾸지 않는다. page 청크의 `pgNNNN:0001`과 운영 `pNNNN:0001`은 페이지별 1:1 **매핑 가능**한 별도 ID다. 원본 SHA 기반 doc_id는 파일 바이트 변경 시 바뀌며 안정 manifest ID는 P5 범위다.
- 표 감지 실패만 있는 경우 primary 본문·좌표는 유지한다. fallback 본문을 공백 정규화해 대조한 경우에만 표 구조를 붙이고, 불일치/복구 불가이면 primary 본문을 유지한 DEGRADED로 남긴다. 정상 본문과 표 구조 성공을 혼동하지 않는다.
- 단위 포함 수치(mm/kg/매/ppm/dpi 등)는 PDF 표 헤더 판정의 보조 근거로만 사용한다. 출력 행·값·단위를 바꾸지 않으며 A4/모델명만으로 헤더를 확정하지 않는다. 헤더가 확인된 경우에만 후속 묶음에 반복한다.
- pdfplumber 페이지 캐시는 정상/실패 모두 `finally: page.close()`로 해제한다. 문서 핸들 종료는 기존 `extract_pdf`의 finally를 유지한다.
- 벤치마크에 `--pdf-tables`/`--no-pdf-tables`, `--strategy` 선택, LF JSON 출력과 추출/청킹/검증 실측 시간을 추가했다. 후보 수·실효 K·전체 후보가 K 이하인 변별력 제한을 표시한다. 표의 모델·값을 서로 다른 행에서 조합하지 않으며, 행 구조 미확정은 `table_fact_scope_unverified`에 표시한다. 합성 문서는 난수 없는 고정 fixture다. 토큰은 추정(measured=false), 순위는 어휘 대용 지표이며 Hybrid/BM25/임베딩/리랭킹 성능이 아니다.
- 최종 행 범위 검증 코드, 동일 합성 PDF 1회씩: 표 OFF 추출 0.1644초 / ON 2.8185초(전체 비교 0.1763 / 2.9965초). 이전 문자열 비교 측정과 분리해 보존했으며 다른 입력·환경이나 운영 지연으로 일반화하지 않는다.
- **공식 PDF 4종 전체 1,108/1,108쪽을 표 OFF로 재검증했다.** 잉크젯 설명서 466, 레이저 설명서 633, 잉크젯 QSG 7, 레이저 QSG 2쪽. 페이지별 본문·절 불일치 0, 페이지 UID 중복 0, 누락 0. 각 PDF SHA 불변 및 운영 create_chunks→write_jsonl 전후 SHA 일치를 확인했다. 본문 동등성이며 표 구조 동등성 검증이 아니다.
- 표 OFF 추출 시간: 466쪽 2.1341초, 633쪽 1.4434초, 7쪽 0.1367초, 2쪽 0.0823초. 전용 Windows Python 3.12 프로세스 누적 peak working set 167,534,592 bytes(약 159.77 MiB). Python 객체 메모리와 구분하며 1GB VM 안전성 보장은 아니다. 운영 VM에서 실행하지 않았다.
- 기존 `ingest` extra의 pymupdf==2.1 / pdfplumber==0.11.10을 사용했다. CI는 `[dev,api,generate,ingest,retrieve]`를 설치한다. 의존성 파일은 변경하지 않았다.

### 후속 검토로 남긴 항목

- 큰 표와 짧은 조건·각주의 자동 결합, 복합 헤더/다양한 제목 인식은 원문 기반 관계 검증이 더 필요하다. 현재 원문·순서·표 단위를 보존하며 조건/각주가 같은 검색 청크에 함께 들어간다고 보장하지 않는다. 임의의 인접 문단 결합은 하지 않았다.
- 페이지를 넘는 연결은 #105 sidecar 계약이다. P2에서 중복 구현하지 않았다.
- 표 감지 캐시/AUTO는 파서 버전·설정·권한·스키마 키와 표 누락률 검증이 필요한 별도 P4/P5 후속 범위다. 이번 변경에는 넣지 않았다.
- #108 승인/병합 전까지 #111은 stacked Draft를 유지한다. 이후 base 정리·B/C 정식 재검수·CI 성공이 필요하며 이번 문서나 로컬 동등성 통과가 운영 반영 승인은 아니다.

## 후속 (P3 및 통합 조건)
P2 리뷰·승인 → P3: DOCX·XLSX·PPTX·HTML 파서(의존성 PR 별도, `==` 고정·출시 2주 규칙). 통합: #13 schema-change 합의(문서 종류·`applicable_models`·쪽 위치 일반화) 후 B 색인·검색 연동 실험(승인된 별도 평가), #105 각주 연결과의 결합은 #105 병합 이후. 운영 평가 자료에는 추가하지 않는다.
