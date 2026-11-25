# 범용 문서 수집 파이프라인 — `src/brag/ingest/universal/`

추적 이슈: #107 (스키마 일반화는 #13 에서 별도 검토). **독립 PoC**이며 운영 PDF 파이프라인·`brag.schemas`·manifest·청크·색인과 연결되지 않는다. 이 패키지의 청크는 운영 `Chunk` 계약을 대체하지 않는 임시 실험 구조이며 운영 색인·검색·API 로 보내지 않는다. 검색 정확도·공식 점수·실제 토큰 절감 효과는 **미검증**이다.

## 지원 범위
| 형식 | 상태 | 위치 표현 | 비고 |
|---|---|---|---|
| TXT | 구현 | `line_range` | 빈 줄 문단 |
| Markdown | 구현 | `line_range` + `heading_path` | 제목(ATX·Setext)·코드 펜스·표·목록·frontmatter |
| CSV·TSV(`.csv` `.tsv`, 구분자 `,` `\t` `;` `\|`) | 구현 | `row_range`(+줄 범위, 헤더 행) | `.tsv` 는 **탭만** 검사(다른 구분자로 추정하지 않음) |
| PDF | **구현(P2)** | `pdf_page`(PDF 1-based 쪽 + bbox) | 쪽 단위 Primary(PyMuPDF)→Fallback(pdfplumber), OCR 필요 쪽은 `NEEDS_OCR` → [`UNIVERSAL_INGEST_PDF.md`](UNIVERSAL_INGEST_PDF.md) |
| DOCX·XLSX·PPTX·HTML·이미지·구형 Office | **미구현**(P3 이후) | — | 매직 바이트로 **감지만** 하고 `UNSUPPORTED` 로 기록, 성공으로 위장하지 않음 |

### 감지·인코딩 정책
- 확장자를 믿지 않는다. 구조가 명백히 다른 지원 형식의 텍스트(CSV 내용의 `.txt`, 표 없는 Markdown 내용의 `.csv`)는 `ext_mismatch` 로 표시하고 선언한 확장자의 파서를 쓴다(표가 아니면 파서가 `not_tabular` 로 실패해 Fallback·DEGRADED).
- **확정**된 인코딩: BOM 이 있는 UTF-8/16/32, 엄격 디코딩에 성공한 UTF-8. **추정** 인코딩: CP949(한글 비율 60% 이상·사설 영역 문자 없음일 때만 후보), BOM 없는 UTF-16(NUL 30% 이상이고 제어문자 2% 미만). 추정은 `reasons=encoding_assumed:<enc>`, 문제 코드 `ENCODING_ASSUMED`, 상태 `REVIEW_REQUIRED`(색인 보류, `--accept-guessed-encoding` 으로만 수용).
- BOM 이 있는데 본문이 그 인코딩으로 디코딩되지 않으면 다른 인코딩으로 추정하지 않고 `FAILED`/`corrupt`. Latin-1·Shift_JIS 등은 CP949 로 오추정하지 않고 `corrupt`. 한글 위주 BOM 없는 UTF-16 은 NUL 이 섞여 `binary_content`(UNSUPPORTED) 로 분류된다(판별 한계).
- 줄 중간의 BOM·제로폭 문자·제어문자는 정규화에서 제거된다(줄 수 불변).

## 실행
```bash
python -m brag.ingest.universal --input <파일|폴더>... --out <출력 폴더> \
    [--manifest m.json] [--recursive] [--max-bytes N] [--target-chars 1000] [--max-chars 1500] \
    [--overlap-chars 100] [--parent-child] [--max-attempts 3] [--csv-header auto|yes|no] \
    [--allow-unknown-permission] [--allow-degraded] [--accept-guessed-encoding] [--strict]
```
출력 폴더에는 `artifacts/{chunks.jsonl,documents.jsonl,report.json}`(재현 가능)와 `logs/{events-<run_id>.jsonl,run-<run_id>.json}`(비결정 정보)가 만들어진다. 종료 코드: 0 `FAILED` 없음 / 1 `FAILED` 있음(`--strict` 면 `UNSUPPORTED`·`SKIPPED`·`DEGRADED`·`REVIEW_REQUIRED`·`NEEDS_OCR` 포함) / 2 인자·보호 가드 오류.

## 상태 모델
| 상태 | 의미 | 기본 색인 |
|---|---|---|
| `OK` | 기본 파서가 정상 추출 | 가능(권한 확인 시) |
| `RECOVERED` | 대체 파서로 복구하고 **원래 파서의 구조 요소를 모두 보존** | 가능 |
| `DEGRADED` | 대체 파서로 텍스트는 복구했으나 **구조(표·행·열·헤더·제목·코드…) 손실** | **보류**(`--allow-degraded` 로만 허용) |
| `REVIEW_REQUIRED` | 개인정보·비밀 의심, `restricted` 권한, 추정 인코딩 — 사람 검수 필요 | 보류 |
| `FAILED` | 모든 파서 실패·차단 오류·검증 실패 | 제외(청크 미출력) |
| `UNSUPPORTED` | 미구현·미지원 형식 | 제외 |
| `SKIPPED` | 빈 파일·공백만 | 제외 |
| `NEEDS_OCR` | 텍스트 레이어가 없는 문서·쪽(P2 PDF, OCR 은 범위 밖) | 제외 |
`REVIEW_REQUIRED` 는 `OK/RECOVERED/DEGRADED` 보다 우선한다(복구 정보는 `recovery.review_required` 로 함께 남음). 모든 상태는 `documents.jsonl` 에 기록되고, 색인 보류 사유는 `exclusion_reasons`(`structure_degraded`, `pii_suspected`, `secret_suspected`, `encoding_unverified`, `permission_*`, `status_*`)에 있다.

**복구 정보(`SourceDocument.recovery`)**: `original_parser`(이름·버전), `fallback_parser`, `reason`(처음 실패 사유), `structure_loss`(손실된 구조 요소 목록), `review_required`. 구조 손실은 파서가 선언한 `structure` 집합의 차이로 계산한다(csv `{rows,columns,header}`, markdown `{paragraphs,headings,code,tables,lists}`, text `{paragraphs}`). 텍스트 추출 성공을 구조 복구로 간주하지 않는다.

## 데이터 모델 (`models.py`, PoC 전용)
- `Locator`: `line_range|row_range`, 줄·행은 1부터 끝 포함, `heading_path`, CSV `header_row`.
- `Block`: 파서 출력 단위(`paragraph|heading|list|code|table|frontmatter|header|table_row`), 원문 위치 보존.
- `UChunk`: `chunk_uid`(`{doc_id}:l{시작}-{끝}:{순번}` / CSV `r…`), `role`(standalone·parent·child), `spans`(블록 문자 구간, 겹침 선언 `overlap_chars`), `content_sha256`, `est_tokens`(**추정**, `measured=false`), `flags`, `indexable`.
- `SourceDocument`: `doc_id=doc-<sha256[:16]>`, 파일·콘텐츠 SHA, 감지·인코딩·EOL, 출처·권한, 파서·Fallback·`recovery`, 검증 상태, 문제 목록. **`applicable_models`·PDF 쪽을 만들지 않는다.**
- 청크 ID·콘텐츠 SHA 는 입력 내용과 정책으로만 정해진다(실행 시각·run_id·처리 시간 미사용). 줄바꿈 CRLF/LF/CR 은 정규화되어 같은 콘텐츠 SHA 가 된다.

## CSV 헤더·구조 정책
- 헤더는 **근거가 있을 때만** 인정한다: 첫 행이 헤더 모양(비어 있지 않고 중복 없고 전부 숫자는 아님)이고 어떤 열이 나머지 행에서 숫자 위주(80% 이상)일 때. 문자열뿐인 표처럼 근거가 없으면 첫 행을 **데이터로 보존**하고 `header_uncertain` 경고를 남긴다(`--csv-header yes|no` 로 사용자가 지정).
- 열 수가 다른 행이 30% 초과면 `inconsistent_columns`(Fallback), 이하면 `ragged_rows:N` 경고. 필드 크기·열 수·줄 수 한도 초과는 `limit_exceeded`(terminal, 대체 파서로 우회하지 않음).
- 따옴표·여러 줄 셀은 레코드 단위로 읽어 줄 범위(`line_start~line_end`)와 행 번호를 보존한다.

## 청킹 전략과 불변식
| 형식 | 전략 | 비고 |
|---|---|---|
| txt | `paragraph_merge` | 목표 글자 수까지 문단 병합, 큰 문단은 공백 기준 창 분할(선언된 overlap) |
| markdown | `section` | 제목 경로가 바뀌면 새 청크, 코드·표·frontmatter 는 쪼개지 않음(`oversize` 플래그), 선택적 Parent-Child |
| csv | `row_group` | 행 묶음마다 **헤더 반복**(`context_header`, 커버리지에 포함하지 않음) |

**커버리지·중복 구분** — `validator.validate_chunks`:
| 구분 | 처리 |
|---|---|
| 원문 누락 | error `COVERAGE_MISSING` |
| 의도적 중첩(같은 블록을 나눈 창이 `Span.overlap_chars` 로 선언한 만큼 겹침) | 정상 |
| 선언보다 많이 겹침 | error `OVERLAP_EXCEEDS_DECLARED` |
| 부모-자식 중복(`role=parent`) | 커버리지·중복 계산에서 제외, 자식의 부모 존재만 검사 |
| 비의도적 중복 | error `UNINTENDED_DUPLICATE` |
| 정확 중복 청크(같은 콘텐츠 SHA) | 삭제하지 않고 `dup_of`·`exact_duplicate` 로 표시 |

## Parser Fallback 정책
| 상황 | 동작 | 최종 상태 |
|---|---|---|
| 기본 파서 성공 + 품질 통과 | 그대로 사용 | `OK` |
| 복구 가능한 구조 오류(`unclosed_code_fence`, `csv_malformed`, `not_tabular`, `inconsistent_columns`, `empty_text`)·`parser_exception`·품질 게이트 실패(`quality:EMPTY_BODY`, `quality:EXTRACTION_LOSS`) | 다음 파서 시도. **대체 파서 결과도 같은 게이트를 통과해야 함** | 원래 파서의 구조를 모두 보존하면 `RECOVERED`, 손실이 있으면 `DEGRADED` |
| 한도·보안 오류(`limit_exceeded`) | **전환하지 않음** | `FAILED` |
| 감지 단계 차단: `TOO_LARGE`, `CORRUPT`, `ENCRYPTED`, `SECURITY_BLOCKED`(심볼릭 링크) | 파서에 도달하지 않음 | `FAILED` |
| 알 수 없는 오류 유형 | 전환하지 않음 | `FAILED` |
| 최대 시도(`--max-attempts`, 기본 3) 소진 또는 모든 파서 실패 | 중단, 색인 제외 | `FAILED` (`…|max_attempts_exhausted`) |
한 파일의 실패(예기치 않은 예외 `internal_error` 포함)는 배치를 멈추지 않는다. **LLM API Failover 와는 별개**이며 C 담당·후속 통합 범위다. 암호 추측·손상 복구·한도 우회 목적의 Fallback 은 없다.

## 구조화 로그 (JSONL, `logs/events-<run_id>.jsonl`)
한 줄 = 한 이벤트, **추가만** 한다(새 실행은 새 파일, 기존 로그·`run-*.json` 덮어쓰기 거부). 필드: `seq`, `ts`, `run_id`, `document_id`, `source_sha256`, `stage`, `event`, `parser`, `parser_version`, `attempt`, `page_number`, `status`, `error_type`, `sanitized_error_message`, `fallback_used`, `fallback_reason`, `latency_ms`, `block_count`, `chunk_count`, `character_count`, `warning_count`, `validation_status`.

- **허용값 검증**: `stage`·`event`·`status` 는 고정 어휘, `error_type`·`fallback_reason` 은 오류 코드 카탈로그(`event_log.ERROR_MESSAGES`), `document_id`(`doc-`/`unreadable-`+16 hex)·`source_sha256`(64 hex)·`parser`·`parser_version`·`run_id` 는 형식, 숫자 필드는 0 이상 정수/실수. 위반은 `INVALID`(숫자는 null)로 바꿔 기록하고 `run-*.json` 의 `log_violations` 에 센다(정상 실행은 0).
- **안전한 메시지**: `sanitized_error_message` 는 예외 문자열이 아니라 **오류 코드의 고정 메시지**다(예: `csv_malformed` → `csv structure is malformed`). 코드가 없는 상세(`detect` 사유, `files=3`)는 ASCII 안전 문자 집합만 허용하고 아니면 `<redacted>`. 그 위에 경로·이메일·전화·주민번호형·키·토큰을 마스킹하고 200자로 제한한다.
- 로그는 결정적 산출물과 분리되어 있고(`artifacts/` 에 시각·run_id·지연 없음) 비결정 필드가 청크 ID·SHA 에 영향을 주지 않는다. 실패·복구 이벤트는 삭제·덮어쓰기 없이 남는다.

| stage → event | 설명 |
|---|---|
| `batch` → `start`/`end` | 배치 시작·종료(요약만) |
| `detect` → `done` | 형식 감지 결과(status = 감지 상태), 사유 |
| `normalize` → `done` | 정규화 완료 |
| `parse` → `attempt`(ok/failed) / `fallback_switch` / `recovered` 또는 `degraded` | 시도마다 한 줄 |
| `validate` → `source` / `chunks` | 검증 상태(PASS·WARN·REVIEW_REQUIRED·FAIL) |
| `chunk` → `done` | 청크 수·글자 수 |
| `document` → `final` | 최종 상태, 항상 마지막 |

## 품질·보호
- 검증 코드: `EMPTY_BODY`, `EXTRACTION_LOSS`, `LOCATOR_INVALID`, `LOCATOR_MISMATCH`, `BLOCK_OVERLAP`, `REPLACEMENT_CHAR`, `EXT_MISMATCH`, `ENCODING_ASSUMED`, `STRUCTURE_LOSS`, `PARSER_WARNING`, `CHUNK_*`, `COVERAGE_MISSING`, `UNINTENDED_DUPLICATE` …
- 개인정보·비밀 의심은 `REVIEW_REQUIRED`, 파일 안 지시문 의심은 플래그만(모든 본문은 `trust=untrusted` 데이터).
- **출력 경로 보호(`guard.py`)**: 문자열이 아니라 **실제 경로**(링크·junction·`..` 해석 후)로 판정한다. 거부: `data/raw|processed|index`와 `data/` 아래 색인 임시·백업 이름(`index*`, `.vector-build-*`, `*backup*`, `*.bak`, `*.old`, `processed*`, `raw*`), `configs`·`src`·`eval`·`deploy`·`scripts`·`tests`·`docs`·`.github`, `.git` 구성요소가 있는 경로, 저장소 루트·`data` 같은 상위 폴더, **같은 저장소의 다른 worktree 전체**(git 메타데이터 파일만 읽어 탐지). `artifacts/`·`logs/` 가 바깥을 가리키는 링크이면 거부하고, 링크 파일에는 쓰지 않으며, 출력 폴더 밖으로 쓰지 않는다.
- 네트워크 호출·매크로·수식·스크립트 실행, 서브프로세스는 없다. 아카이브는 파일 목록만 읽는다.
- 파일 구성: 설계서의 모듈에 더해 `limits.py`(한도), `dedup.py`(정확 중복), `guard.py`(경로 보호), `cli.py`/`__main__.py`(독립 실행), `parsers/base.py`(오류 모델)를 두었다.

## 후속
P2(PDF 파서)는 P1 위에 쌓은 별도 PR 이다(기준 브랜치 `feat/A-universal-ingest-p1`, 구현 내용은 `UNIVERSAL_INGEST_PDF.md`). P3(DOCX·XLSX·PPTX·HTML)·운영 연동·`schemas.py` 변경은 #13 의 schema-change 합의 이후.

# B 리뷰 보완 계약 (2026-11-25)

- CSV/TSV `row_group`은 헤더 판정과 무관하게 LF 한 개로 행을 연결하며 청킹과 검증이 같은 직렬화 함수를 사용한다.
- 동일 바이트 문서는 대표 청크 집합 한 개만 출력한다. 대표는 청크가 있는 문서 우선, 파일명, `source_instance_id` 순으로 결정한다. 모든 입력의 문서 행과 각자의 권한·출처를 보존하고 `duplicate_of_instance_id`로 대표 인스턴스를 가리킨다. 배치 UID 충돌이 남으면 산출물 쓰기 전에 거부한다.
- `doc_id`는 기존 콘텐츠 SHA 계약이다. 별도 `source_instance_id`는 절대 경로의 SHA이며 동일 콘텐츠의 로컬 출처 인스턴스를 구분한다. 경로 원문은 기록하지 않으며 이 값은 머신 간 안정 ID가 아니다. 권한/상태/복구 정책이 다르면 대표 청크도 `duplicate_policy_blocked`로 색인 보류한다. ACL별 분리는 P5에서 합의한다.
- Parent-Child의 부모는 원문·문맥 확장용으로 보존하되 기본 검색 색인에서 제외한다. 자식은 문서 권한/품질 게이트를 통과해야 검색 대상이 된다.
- P5/P6: manifest 기반 안정 document_id와 content_sha256 분리, 운영 ID adapter, PDF 페이지별 매핑, TXT/MD/CSV locator(가짜 PDF 페이지 금지), applicable_models/document_type/source_url/권한, 증분 임베딩 재사용, #105 sidecar 연결을 합의한다. 운영 `schemas.py`는 변경하지 않는다.
- 기존 CLI 호환성을 위해 실험 폴더의 `artifacts/chunks.jsonl` 명칭을 유지한다. UChunk namespace이며 운영 `data/processed/chunks.jsonl`로 복사하거나 운영 Chunk라고 간주하지 않는다.
