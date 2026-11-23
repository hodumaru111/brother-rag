# 데이터 재현·검증·인수인계 안내 (A 소유)

> 상태 기준일: **2026-11-22.** 이 문서의 명령 결과는 아래 "확인 기록"에 적은 것만 실제로 실행한 결과다. 나머지는 NOT RUN 이다.
> **(이력) 2026-11-22 오후 당시 전제**: 청킹 코드(`src/brag/ingest/pipeline.py`)와 인수인계 검증기(`scripts/verify_handoff.py`)는 **#24(v0 청킹)·#29(section 메타데이터, C 의 검증 보강 `c8f566d` 포함)가 병합되어 `main` 에 있다.** 아직 `main` 에 없는 것은 `--config` 지원(H3, PR #41)과 검증기 추가 보강(M6, PR #42)이며, 둘 다 리뷰·승인 대기다. 아래 절차 중 `--config` 와 `--skip-pdf` 는 해당 PR 이 병합되기 전에는 동작하지 않는다.

> **현재 상태 (2026-11-23, `main` `3968308` 에서 직접 확인)**: `--config` 지원(H3, PR #41)과 검증기 보강(M6, PR #42)은 2026-11-22 에 **병합되었다**(둘 다 C 의 정식 APPROVED). 현재 `main` 의 `pipeline.py` 는 `--config configs/base.yaml` 을 받고, `verify_handoff.py` 는 `--skip-pdf`·PDF 쪽수 대조·v1 모델 부분집합·`document` 태그 계약을 검사한다. 위 (이력) 문단과 §1·§5·§6 에 "당시"로 적힌 실패·미반영 기록은 **그 시점의 사실을 보존한 것**이며 지금 재현되는 문제가 아니다. 2026-11-23 재확인 결과는 §6.1 이다.

## 1. 데이터 생성 절차

| 단계 | 명령 | 확인할 것 |
|---|---|---|
| 0. 환경 | Python 3.12 (`.python-version`), `pip install -e ".[dev,ingest]"` | `pymupdf==2.1`, `pdfplumber==0.11.10`(`pyproject.toml` 고정) |
| 1. PDF 준비 | 공식 URL(`data/manifest.json` 의 `source_url`)에서 받아 `data/raw/inkjet_ko.pdf`, `data/raw/laser_ko.pdf` 로 저장 (Git 에 올리지 않음) | 파일명이 manifest `file_name` 과 같음 |
| 2. 무결성 | `python scripts/doctor.py` | PDF 해시 `일치` |
| 3. 청크 생성 | `python -m brag.ingest.pipeline` (기본 입력 `data/manifest.json`·`data/raw/`, 출력 `data/processed/chunks.jsonl`) | 마지막에 `[PASS] v0 chunking completed`, 총 1,099개 |
| 4. 스키마 검증 | `python scripts/validate_jsonl.py --type chunk data/processed/chunks.jsonl` | `✓ 통과` |
| 5. 인수인계 검증 | `python scripts/verify_handoff.py` (`--chunks`, `--eval` 로 경로 지정) | `통과` + JSONL SHA-256 출력 |
| 6. 평가셋 연결 | 5번의 `[3] 평가셋 연결` 이 `eval/dev_team.jsonl` 의 정답 페이지마다 청크를 찾음 | 오류 0건 |
| 모델 태깅 | **미구현 (v1).** 현재 청크는 모두 `model_tag_source=document` | 아래 §5 참고 |

### 문서화된 명령 중 현재 실패하는 것 (새 기능을 만들지 않고 의존 사항으로 기록)
- **(이력, 2026-11-22 당시)** `make ingest` 는 `python -m brag.ingest.pipeline --config configs/base.yaml` 을 실행하는데 그때의 `main` `pipeline.py` 는 `--config` 를 받지 않아 `unrecognized arguments: --config` 로 실패했다(#29 코드로 직접 실행해 확인). **현재(2026-11-23)**: PR #41 이 병합되어 같은 명령이 동작한다(§6.1). 이 절의 "직접 명령" 우회는 더 이상 필요하지 않다.
- Windows 에는 `make` 가 설치돼 있지 않다 (이 PC 에서 `make: not found`). `Makefile` 의 `python ...` 명령을 직접 실행한다.

## 2. 개발 환경과 Windows 주의점
- Python: 지원 3.11~3.14, **팀 기준 3.12**. 이 PC 확인값 3.12.10.
- 한국어 Windows 콘솔(cp949)에서 `scripts/doctor.py`·`check_forbidden_files.py`·`validate_jsonl.py` 가 `UnicodeEncodeError`(✓·✅ 출력)로 중단될 수 있다 (2026-11-22 직접 재현). **`PYTHONUTF8=1` (또는 `PYTHONIOENCODING=utf-8`) 을 설정하면 정상 동작**한다. 공용 스크립트라 수정은 별도 PR(다른 역할 승인 필요).
- 청크 파일은 **LF 줄바꿈 + UTF-8** 이어야 해시가 같다 (`write_jsonl` 이 보장, 편집기에서 열어 저장하지 않는다). `.gitattributes` 가 있어도 `data/processed/` 는 Git 에 없으므로 전달 시 파일 그대로 복사한다.
- 재현에 필요한 것: manifest, 두 PDF, 위 3번 명령, 그리고 청킹 코드의 git SHA(결과 해시와 함께 기록).

## 3. 무결성 기준값

### 3.1 입력 PDF (`data/manifest.json` 과 2026-11-22 직접 비교, 일치)
| document_id | 파일 | 쪽수 | 크기(byte) | SHA-256 |
|---|---|---|---|---|
| `inkjet_ko` | `inkjet_ko.pdf` | 466 | 8,739,442 | `8887de50224f50958ce4652873feb1761904176854e3f70517e6710a9d401287` |
| `laser_ko` | `laser_ko.pdf` | 633 | 6,680,155 | `b53fe97856ebb4cf5c7c1a1f0c21893452bd70337363a4e16e4f5b64e0992280` |

- 두 PDF 모두 `KOR 버전 0` (PDF 마지막 쪽 표기). PDF 메타데이터 생성일: 잉크젯 2024-11-26, 레이저 2023-10-19.
- 공식 URL 에 대한 `HEAD` 요청이 200 이고 `Content-Length` 가 manifest `size_bytes` 와 같다 (2026-11-22, **본문을 내려받아 해시를 비교하지는 않음**).
- manifest `collected_at` 은 로컬 파일 생성 시각이며 실제 다운로드 시각이 아니다 (manifest `note` 에 명시). 실제 시각은 확인하지 못했다.

### 3.2 생성 결과 (v0 + section 메타데이터; 당시 기준 코드 PR #29 `1aa082d`, 현재 확인은 `main` `3968308`)
| 항목 | 값 | 확인 방법 |
|---|---|---|
| 청크 수 | 1,099 (잉크젯 466 + 레이저 633), 문서별 페이지 1~466 / 1~633 전부 1회 | 2026-11-22 재생성 + `verify_handoff.py` (`페이지 466/466`, `633/633`) |
| 빈 페이지 | 0 | 생성 로그 `empty_pages=0` |
| JSONL SHA-256 | `9b779d80cc5e25d745df32773be1270665ba13f38bc04a7fcc6be23b8953b0fe` | 임시 폴더에 **다시 생성한 파일**과 로컬 `data/processed/chunks.jsonl` 의 해시가 같음 (2026-11-22) |
| 재현성 | 같은 입력·같은 코드 → 같은 바이트 | 위 재생성 해시 일치 |
- 위 해시는 **#29 코드 기준**이다. #24 단독(section 없음) 코드는 다른 해시(`769c7625…4e42`)를 만든다 (2026-11-22 확인). 어떤 코드 버전의 해시인지 항상 함께 적는다. **2026-11-23 갱신**: `1aa082d` 는 PR 브랜치의 커밋이라 squash 병합으로 `main` 에 없다. 코드 버전은 `main` `3968308` 로 기록하며, 이 코드로 같은 입력을 다시 생성해 같은 해시(`9b779d80…b0fe`)가 나옴을 확인했다(§6.1).
- Linux/macOS 에서의 바이트 동일성은 **NOT VERIFIED** (이 PC 의 Windows 에서만 확인).
- 실제 생성 시점·버전: 생성 시각은 파일에 기록되지 않는다 (`collected_at` 은 PDF 수집 기록). 결과를 전달할 때 코드 git SHA 와 해시를 PR/메시지에 남긴다.

## 4. 인수인계 (A → B, A → C)

### B(검색)에 넘기는 것
- 파일: `data/processed/chunks.jsonl` (커밋 금지, 팀 공유 드라이브로 전달 + 위 SHA-256 확인). 한 줄이 `brag.schemas.Chunk` 하나.
- 필드: `chunk_id`(`{document_id}:p{page_start:04d}:{seq:04d}`, 현재 seq 는 항상 `0001`), `document_id`, `applicable_models`, `model_tag_source`, `title`, `section`, `section_path`, `page_start/page_end`(PDF 1-based), `source_url`, `version`, `collected_at`, `chunk_type`(현재 전부 `text`), `text`.
- **알려진 한계(B 가 알고 써야 함)**: ① `applicable_models` 는 문서 계열 5개 전체이며 페이지 안 모델 한정을 반영하지 않는다 (PDF 의 `관련 모델:` 표기가 있는 절도 마찬가지). ② 범위 밖 모델 전용 **후보** 절도 색인 대상에 들어 있다: 레이저 **제외 후보 28쪽**(p80–86, p201–202, p338–339, p396–402, p596–601, p610–613)과, **적용 범위 검토 보류(HOLD) 9쪽**(Active Directory p376–380, LDAP p381–384). 보류 9쪽은 제외 후보가 아니다: 배너는 MFC-L2920DW 하나이지만 p108 이 대상 모델 MFC-L2885DW 의 AD·LDAP 로그온을 언급해 충돌할 수 있다. 어느 쪽도 제외 결정이 아니며 정책은 B·C 합의 전이다(`docs/H1_SCOPE_REVIEW.md`, Issue #43). ③ 표·각주는 평문으로 이어져 페이지 경계에서 끊긴다. ④ 일부 버튼 기호가 글자(`a`, `uu`)로 추출된다. 모두 v1 과제이며 이 문서의 범위가 아니다.

### C(생성·API)에 넘기는 것
- `ChunkStore`(chunk_id → Chunk)의 입력으로 같은 파일을 쓴다. 인용에 쓰는 값: `document_id`, `page_start`(= 응답 `pdf_page`), `title`, `section`, `source_url`.
- `src/brag/app/convert.py` 의 chunk_id ↔ 응답 ID 변환이 실제 1,099개에서 왕복 일치함을 확인했다 (2026-11-22, `to_response_chunk_id` → `to_internal_chunk_id`, 실패 0).
- `section` 은 PDF 목차(북마크)에서 오며 표지 1쪽 2개 청크의 `section_path` 는 비어 있다.
- **C 의 `ChunkStore`(PR #32) 시작 시 검사와의 대조 (2026-11-22, #32 코드를 읽기 전용으로 추출해 실제 1,099개로 실행)**: 로드·`check_documents` 통과. 결함을 넣어 보면 `chunk_id` 의 문서·페이지 ≠ `document_id`·`page_start`, 페이지 범위 초과, 중복 `chunk_id`, 미등록 문서는 **거부**한다. **`ChunkStore` 클래스 단독으로는 일부 페이지 누락과 빈 청크 파일을 통과시키며**(v1 형태의 모델 축소 태깅도 통과), **`RagPipeline` 은 생성 시 청크가 0개면 시작을 거부한다**(`청크가 0개입니다`, #32 최신 커밋, C 확인 — 서버·`run.py` 경로에서는 빈 파일이 거부됨. 이 줄의 확인은 C 의 설명에 따른 것이고 A 가 최신 `RagPipeline` 으로 다시 실행하지는 않았다). 일부 페이지 누락은 `ChunkStore`·`RagPipeline` 어느 쪽도 막지 않으므로 페이지 커버리지 검사는 A 의 `verify_handoff.py` 몫이다 (현재 `main` 의 C 보강 버전이 누락 페이지를 거부한다, §5).
- 대상 모델이 없다고 표기된 레이저 절(24개 항목, 8개 루트, 37쪽)의 근거 목록은 `docs/OUT_OF_SCOPE_SECTIONS.md`. 이 37쪽 중 **28쪽은 제외 후보, AD/LDAP 9쪽(p376–384)은 적용 범위 검토 보류**다(`docs/H1_SCOPE_REVIEW.md`). 현재 청크에서는 37쪽 모두 대상 5개 모델로 태깅돼 있다 (§4 한계 ②).

### 전달·변경 규칙
1. 전달 시: 파일 SHA-256, 청크 수, 청킹 코드 git SHA, manifest 의 PDF SHA-256 을 PR 이나 메시지에 한 줄로 남긴다 (v1 은 `docs/DECISIONS.md` 에도 기록, ROLES 인수인계 표).
2. 받는 사람: `python scripts/verify_handoff.py --chunks <받은 파일>` 의 출력 해시가 전달 해시와 같은지 확인한 뒤 색인한다 (`docs/ROLES.md`, CONTRIBUTING §5).
3. **재생성·통보 기준**: `ingest/` 코드, manifest(PDF 해시·모델 목록), 청크 스키마, 정제 규칙(제어문자·글리프 처리) 중 하나라도 바뀌면 청크를 재생성하고 새 해시를 B·C 에 알린다. 알리기 전에는 색인·평가 결과에 이전 해시를 명시한다.
4. 청크 해시가 바뀌면 이전 해시로 낸 실험 수치는 비교 대상이 아니다 (`docs/EVAL_OPERATIONS.md` §4).

## 5. 검증기의 알려진 사각지대 (`verify_handoff.py`)
`verify_handoff.py` 의 `통과`를 데이터 품질 보증으로 읽지 않는다. 아래는 2026-11-22 오전(#29 최초 버전)의 결함 주입 결과와 이후 `main` 의 변화를 구분해 적은 것이다.

**#29 최초 버전(`1aa082d`)에서 `통과`가 나왔던 결함 (A 의 결함 주입 테스트)**: 일부 페이지 누락, 청크 0개인 빈 파일, `page_end` 가 문서 쪽수 밖, 등록되지 않은 `document_id`, `chunk_id`↔쪽 불일치, PDF 없는 환경(`SKIP`).

**현재 `main` (C 의 검증 보강 반영 후, 원 커밋 `c8f566d` 는 squash 로 `main` 에 없음)**: 위 중 청크 0개, 미등록 문서, `chunk_id`↔시작 페이지 불일치, 누락 페이지, 범위 밖 페이지는 거부한다 (`main` 의 테스트로 확인되는 항목이며 A 가 실제 청크로 다시 주입해 보지는 않았다).

**M6 (PR #42) — 2026-11-22 병합, 현재 `main` 에 있다** (당시 "아직 `main` 에 없음, 리뷰·승인 대기" 로 적었던 항목): PDF 누락 실패(`--skip-pdf` 명시)·PDF 쪽수 대조, v1 모델 부분집합·여러 쪽 청크 허용, `model_tag_source=document` 의 문서 전체 모델 계약, 범위 밖·중복 모델 거부, 평가셋 줄별 형식 오류·qid 중복·없는 gold 문서·쪽, 청크 파일 없음 메시지. (2026-11-23: `--skip-pdf` 옵션 존재와 위 검사 문구는 `scripts/verify_handoff.py` 와 `tests/test_verify_handoff*.py` 92개 통과로 확인. v1 변형 청크로 실행한 결과는 누락 쪽 삭제=실패, 태그 좁히기만=통과, 빈 태그=스키마 오류였다 — Issue #43 코멘트 기록.)

**어느 버전도 검사하지 않는 것**: 같은 본문의 중복 청크, 텍스트 추출 품질, 표·각주 누락, 모델 태깅이 원문과 맞는지, 평가셋 정답이 원문과 맞는지.

## 6. 확인 기록 (2026-11-22)
| 항목 | 명령 | 결과 |
|---|---|---|
| PDF 해시 | `PYTHONUTF8=1 python scripts/doctor.py` | PASS (두 PDF `해시 일치`). 같은 출력의 `source_url`/`collected_at 비어 있음` 경고는 `main` 의 manifest 기준이며 #24 머지 후 해소됨 |
| 청크 재생성 | `python -m brag.ingest.pipeline --manifest ... --raw-dir ... --output <임시>` (PR #29 코드) | PASS: 1,099개, 해시 `9b779d80…b0fe` = 로컬 파일 |
| 인수인계 검증 | `python scripts/verify_handoff.py --raw-dir ... --chunks <재생성 파일> --eval eval/dev_team.jsonl` (PR #30 의 30문항) | PASS: PDF 해시·크기, 466/466·633/633쪽, 30문항 정답 페이지 31개 연결 |
| `make ingest` | `python -m brag.ingest.pipeline --config configs/base.yaml` | 2026-11-22 당시 **FAIL** (`--config` 미지원, §1) → PR #41 병합 후 **현재 PASS** (§6.1, 1,099개, 해시 불변) |
| Linux/macOS 재현 | — | NOT RUN |
| 원격 PDF 해시 | — | NOT RUN (`HEAD` 만 확인) |

### 6.1 2026-11-23 재확인 (`main` `3968308`, 임시 출력 경로 사용 — 기존 `data/processed/chunks.jsonl` 은 건드리지 않음)
| 항목 | 명령 | 결과 |
|---|---|---|
| `--config` 지원 | `python -m brag.ingest.pipeline --help` | `--config CONFIG` 옵션 있음 |
| `make ingest` 와 같은 명령 | `python -m brag.ingest.pipeline --config configs/base.yaml --raw-dir <PDF 폴더> --output <임시>` | PASS: 1,099개, SHA-256 `9b779d80cc5e25d745df32773be1270665ba13f38bc04a7fcc6be23b8953b0fe` |
| 기본 명령 | `python -m brag.ingest.pipeline --raw-dir <PDF 폴더> --output <임시>` | PASS: 같은 해시 |
| 인수인계 검증 | `python scripts/verify_handoff.py --raw-dir <PDF 폴더> --chunks <임시 파일> --eval eval/dev_team.jsonl` | PASS: PDF 해시·크기·쪽수, 466/466·633/633쪽, 30문항 정답 쪽 31개 연결 |
| 로컬 청크 파일 | `sha256sum data/processed/chunks.jsonl` | 위와 같은 해시 (변경 없음) |
| 관련 테스트 | `pytest tests/test_verify_handoff.py tests/test_verify_handoff_core.py tests/test_ingest.py` | 92 passed |
| Linux/macOS 재현 | — | NOT RUN (바이트 동일성 NOT VERIFIED) |
