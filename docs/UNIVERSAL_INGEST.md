# 범용 문서 수집 파이프라인 (P1) — `src/brag/ingest/universal/`

추적 이슈: #107 (스키마 일반화는 #13 에서 별도 검토). **독립 PoC**이며 운영 PDF 파이프라인·`brag.schemas`·manifest·청크·색인과 연결되지 않는다. 이 패키지의 청크는 운영 `Chunk` 계약을 대체하지 않는 임시 실험 구조이며 운영 색인·검색·API 로 보내지 않는다. 검색 정확도·공식 점수·실제 토큰 절감 효과는 **미검증**이다.

## 지원 범위
| 형식 | 상태 | 위치 표현 | 비고 |
|---|---|---|---|
| TXT | 구현 | `line_range` | 빈 줄 문단 |
| Markdown | 구현 | `line_range` + `heading_path` | 제목(ATX·Setext)·코드 펜스·표·목록·frontmatter |
| CSV/TSV(`,` `\t` `;` `\|`) | 구현 | `row_range`(+줄 범위, 헤더 행) | 헤더 감지, 열 불일치·따옴표 오류 검사 |
| PDF·DOCX·XLSX·PPTX·HTML·이미지·구형 Office | **미구현(P2~P3)** | — | 매직 바이트로 **감지만** 하고 `UNSUPPORTED` 로 기록, 성공으로 위장하지 않음 |
확장자를 믿지 않는다(내용으로 판별). 구조가 명백히 다른 지원 형식의 텍스트(예: CSV 내용의 `.txt`)는 `ext_mismatch` 로 표시하고 선언한 확장자의 파서를 쓴다. BOM 없는 UTF-16 은 NUL 바이트가 30% 이상일 때만 감지한다(한글 위주 BOM 없는 UTF-16 은 판별 불가 → 한계).

## 실행
```bash
python -m brag.ingest.universal --input <파일|폴더>... --out <출력 폴더> \
    [--manifest m.json] [--recursive] [--max-bytes N] [--target-chars 1000] [--max-chars 1500] \
    [--overlap-chars 100] [--parent-child] [--max-attempts 3] [--allow-unknown-permission] [--strict]
```
출력 폴더에는 `artifacts/{chunks.jsonl,documents.jsonl,report.json}`(재현 가능)와 `logs/{events-<run_id>.jsonl,run-<run_id>.json}`(비결정 정보)가 만들어진다. 운영 데이터 경로(`data/raw|processed|index`, `configs`, `src`, `eval`, `.git`)로의 출력은 거부한다(종료 코드 2). 종료 코드: 0 실패 없음 / 1 `FAILED` 있음(`--strict` 면 `UNSUPPORTED`·`SKIPPED` 포함). 사용 권한이 `permitted` 인 문서만 `indexable=true`(manifest `permission`, 로컬 실험은 `--allow-unknown-permission`).

## 데이터 모델 (`models.py`, PoC 전용)
- `Locator`: `line_range|row_range`, 줄·행은 1부터 끝 포함, `heading_path`, CSV `header_row`.
- `Block`: 파서 출력 단위(`paragraph|heading|list|code|table|frontmatter|header|table_row`), 원문 위치 보존.
- `UChunk`: `chunk_uid`(`{doc_id}:l{시작}-{끝}:{순번}` / CSV `r…`), `role`(standalone·parent·child), `spans`(블록 문자 구간, 겹침 선언 `overlap_chars`), `content_sha256`, `est_tokens`(**추정**, `measured=false`), `flags`(oversize·split_piece·overlap·header_repeated·exact_duplicate·pii_suspected …), `indexable`.
- `SourceDocument`: `doc_id=doc-<sha256[:16]>`, 파일·콘텐츠 SHA, 감지·인코딩·EOL, 출처·권한, 파서·Fallback 정보, 검증 상태, 문제 목록. **`applicable_models`·PDF 쪽을 만들지 않는다.**
- 청크 ID·콘텐츠 SHA 는 입력 내용과 정책으로만 정해진다(실행 시각·run_id·처리 시간 미사용). 줄바꿈 CRLF/LF/CR 은 정규화되어 같은 콘텐츠 SHA 가 된다.

## 청킹 전략과 불변식
| 형식 | 전략 | 비고 |
|---|---|---|
| txt | `paragraph_merge` | 목표 글자 수까지 문단 병합, 큰 문단은 공백 기준 창 분할(선언된 overlap) |
| markdown | `section` | 제목 경로가 바뀌면 새 청크, 코드·표·frontmatter 는 쪼개지 않음(`oversize` 플래그), 선택적 Parent-Child |
| csv | `row_group` | 행 묶음마다 **헤더 반복**(`context_header`, 커버리지에 포함하지 않음) |

**커버리지·중복 구분(설계서의 "정확히 한 청크" 불변식을 보완)** — `validator.validate_chunks`:
| 구분 | 처리 |
|---|---|
| 원문 누락(어느 청크에도 없는 구간) | error `COVERAGE_MISSING` |
| 의도적 중첩(같은 블록을 나눈 창이 `Span.overlap_chars` 로 선언한 만큼 겹침) | 정상 |
| 선언보다 많이 겹침 | error `OVERLAP_EXCEEDS_DECLARED` |
| 부모-자식 중복(`role=parent`) | 커버리지·중복 계산에서 제외, 자식의 부모 존재만 검사 |
| 비의도적 중복(선언 없는 같은 구간 중복) | error `UNINTENDED_DUPLICATE` |
| 정확 중복 청크(같은 콘텐츠 SHA) | 삭제하지 않고 `dup_of`·`exact_duplicate` 로 표시 |
범용 모델과 기존 Brother `Chunk` 의 직렬화는 서로 다르며 동일성을 요구하지 않는다. 기존 운영 PDF 산출물의 바이트 동일성은 기존 경로(`ingest/pipeline.py`, `add_doc`)의 호환성 검증이 보장하고 P2 에서 PDF 어댑터 동등성 회귀를 따로 정의한다.

## Parser Fallback 정책
| 상황 | 동작 | 최종 상태 |
|---|---|---|
| 기본 파서 성공 + 품질 통과 | 그대로 사용 | `OK` |
| 복구 가능한 구조 오류(`unclosed_code_fence`, `csv_malformed`, `not_tabular`, `inconsistent_columns`, `empty_text`) | 다음 파서 시도(markdown·csv → text) | 성공 시 `RECOVERED` |
| 예기치 않은 파서 예외(`parser_exception`) | 같은 방식으로 전환, 메시지는 예외 클래스명만 | 〃 |
| 품질 게이트 실패(`quality:EMPTY_BODY`, `quality:EXTRACTION_LOSS` — 원문 2% 초과 줄 누락) | 전환. **대체 파서 결과도 같은 게이트를 통과해야 함** | 〃 |
| 한도·보안 오류(`limit_exceeded`: 블록·CSV 필드·열 수·줄 수) | **전환하지 않음** | `FAILED` |
| 감지 단계 차단: `TOO_LARGE`, `CORRUPT`, `ENCRYPTED`, `SECURITY_BLOCKED`(심볼릭 링크) | 파서에 도달하지 않음 | `FAILED` |
| 알 수 없는 오류 유형 | 전환하지 않음 | `FAILED` |
| 최대 시도(`--max-attempts`, 기본 3) 소진 또는 모든 파서 실패 | 중단, 색인 제외(`indexable=false`, 청크 미출력) | `FAILED` (`…|max_attempts_exhausted`) |
| 빈 파일·공백만 | — | `SKIPPED` |
| 미구현·미지원 형식 | — | `UNSUPPORTED` |
한 파일의 실패(예기치 않은 예외 `internal_error` 포함)는 배치를 멈추지 않는다. **LLM API Failover 와는 별개**이며 C 담당·후속 통합 범위다. 암호 추측·손상 복구·한도 우회 목적의 Fallback 은 없다.

## 구조화 로그 (JSONL, `logs/events-<run_id>.jsonl`)
한 줄 = 한 이벤트, **추가만** 한다(새 실행은 새 파일, 기존 로그 덮어쓰기 거부). 필드: `seq`, `ts`, `run_id`, `document_id`, `source_sha256`, `stage`, `event`, `parser`, `parser_version`, `attempt`, `status`, `error_type`, `sanitized_error_message`, `fallback_used`, `fallback_reason`, `latency_ms`, `block_count`, `chunk_count`, `character_count`, `warning_count`, `validation_status`.

| stage → event | 설명 |
|---|---|
| `batch` → `start`/`end` | 배치 시작·종료(요약만) |
| `detect` → `done` | 형식 감지 결과(status = 감지 상태), 사유 |
| `normalize` → `done` | 정규화 완료 |
| `parse` → `attempt`(status ok/failed) / `fallback_switch` / `recovered` | 시도마다 한 줄, 실패·복구 모두 보존 |
| `validate` → `source` / `chunks` | 검증 상태(PASS·WARN·REVIEW_REQUIRED·FAIL) |
| `chunk` → `done` | 청크 수·글자 수 |
| `document` → `final` | 최종 상태(OK·RECOVERED·FAILED·UNSUPPORTED·SKIPPED), 항상 마지막 |
로그에는 원문·개인 경로·이메일·전화·주민번호형·키·토큰을 쓰지 않는다(`sanitize_message` 가 마스킹, 200자 제한). 시각·처리 시간 같은 비결정 필드는 로그와 `run-*.json` 에만 있다.

## 품질·보호
- 검증 코드: `EMPTY_BODY`, `EXTRACTION_LOSS`, `LOCATOR_INVALID`, `LOCATOR_MISMATCH`, `BLOCK_OVERLAP`, `REPLACEMENT_CHAR`, `EXT_MISMATCH`, `PARSER_WARNING`, `CHUNK_*`, `COVERAGE_MISSING`, `UNINTENDED_DUPLICATE` …
- 개인정보·비밀 의심(`PII_SUSPECTED`, `SECRET_SUSPECTED`)은 `REVIEW_REQUIRED` 로 표시하고 `indexable=false`. 파일 안 지시문 의심(`SUSPICIOUS_INSTRUCTION`)은 플래그만 달고 삭제하지 않는다(모든 본문은 `trust=untrusted` 데이터).
- 네트워크 호출·매크로·수식·스크립트 실행, 서브프로세스는 없다. 아카이브는 파일 목록만 읽는다.
- 파일 구성 변경 이유: 설계서의 모듈에 더해 `limits.py`(한도), `dedup.py`(정확 중복), `cli.py`/`__main__.py`(독립 실행), `parsers/base.py`(오류 모델)를 두었다.

## 후속 P2 개발 조건
P1 리뷰 승인 → PDF 어댑터(기존 `create_chunks` 와 텍스트 동일성을 합성 PDF 로 회귀), TOC 절·표 Parent-Child, 의존성 추가 시 `==` 고정·출시 2주 규칙. 운영 연동·`schemas.py` 변경은 #13 의 schema-change 합의 이후.
