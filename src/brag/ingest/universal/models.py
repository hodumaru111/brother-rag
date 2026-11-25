"""범용 수집 PoC 의 공통 데이터 모델.

운영 `brag.schemas.Chunk` 계약을 **대체하지 않는다.** B/C 연동 전의 임시 실험 구조이며
(Issue #13 의 schema-change 전까지) 운영 색인·검색·API 로 흘려보내지 않는다.

- 가짜 PDF 쪽이나 Brother 모델을 붙이지 않는다(`applicable_models` 필드 자체가 없다).
- 청크 ID·콘텐츠 SHA 는 입력 내용과 정책만으로 정해진다(실행 시각·run_id·처리 시간이 섞이지 않는다).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any


class DetectStatus(StrEnum):
    OK = "OK"
    EMPTY = "EMPTY"
    UNSUPPORTED = "UNSUPPORTED"
    CORRUPT = "CORRUPT"
    ENCRYPTED = "ENCRYPTED"
    TOO_LARGE = "TOO_LARGE"
    SECURITY_BLOCKED = "SECURITY_BLOCKED"


class Status(StrEnum):
    """문서 처리 최종 상태. 실패·복구를 성공으로 위장하지 않는다."""

    OK = "OK"  # 기본 파서 성공
    RECOVERED = "RECOVERED"  # 대체 파서로 복구, 필요한 구조도 보존
    DEGRADED = "DEGRADED"  # 텍스트는 복구했으나 구조(표·제목 등) 손실 → 기본 색인 보류
    REVIEW_REQUIRED = "REVIEW_REQUIRED"  # 민감정보·권한·인코딩 미확정 등 사람 검수 필요
    NEEDS_OCR = "NEEDS_OCR"  # 텍스트 레이어가 없어 OCR 이 필요(이번 단계 범위 밖)
    FAILED = "FAILED"  # 모든 파서 실패 또는 차단 오류 → 색인 제외
    UNSUPPORTED = "UNSUPPORTED"  # 아직 구현되지 않았거나 지원하지 않는 형식
    SKIPPED = "SKIPPED"  # 빈 파일 등 처리할 내용이 없음


@dataclass(frozen=True)
class Detection:
    status: DetectStatus
    format: str | None  # txt | markdown | csv | pdf | docx ... (감지 결과)
    declared_ext: str  # 확장자(소문자, 점 포함, 없으면 "")
    ext_mismatch: bool
    encoding: str | None
    eol: str | None  # LF | CRLF | CR | MIXED | None
    size_bytes: int
    sha256: str | None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Locator:
    """원문 위치. 줄·행 번호는 모두 1부터, 끝을 포함한다."""

    kind: str  # line_range | row_range
    line_start: int
    line_end: int
    row_start: int | None = None  # CSV 레코드 번호(헤더가 있으면 헤더=1)
    row_end: int | None = None
    header_row: int | None = None
    heading_path: tuple[str, ...] = ()
    # PDF: 쪽은 PDF 파일 기준 1부터(인쇄 쪽번호 아님), bbox 는 쪽 좌표 (x0, y0, x1, y1)
    page_start: int | None = None
    page_end: int | None = None
    bbox: tuple[float, float, float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Block:
    block_id: str
    kind: str  # paragraph|heading|list|code|table|frontmatter|header|table_row
    text: str
    locator: Locator
    order: int
    level: int | None = None
    heading_path: tuple[str, ...] = ()
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    parser_name: str
    parser_version: str
    format_used: str  # 청킹 전략을 정하는 실제 구조(txt|markdown|csv)
    blocks: list[Block]
    warnings: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Span:
    """청크가 블록 본문에서 가져온 문자 구간 [char_start, char_end)."""

    block_id: str
    char_start: int
    char_end: int
    overlap_chars: int = 0  # 앞 청크와 의도적으로 겹치는 길이(0 이면 겹침 없음)


@dataclass
class UChunk:
    chunk_uid: str
    doc_id: str
    strategy: str
    role: str  # standalone | parent | child
    parent_uid: str | None
    text: str
    spans: list[Span]
    locators: list[Locator]
    heading_path: tuple[str, ...]
    char_count: int
    est_tokens: dict[str, Any]
    content_sha256: str
    flags: list[str] = field(default_factory=list)
    context_header: str | None = None  # CSV 헤더 반복(원문 커버리지에 포함하지 않음)
    indexable: bool = False
    dup_of: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Problem:
    code: str
    level: str  # error | warning
    message: str
    count: int = 1


@dataclass
class SourceDocument:
    doc_id: str
    source_sha256: str
    size_bytes: int
    detected_format: str | None
    effective_format: str | None
    declared_ext: str
    ext_mismatch: bool
    encoding: str | None
    eol: str | None
    file_name: str  # basename 만(경로 없음)
    source_ref: str | None  # 사용자 제공 출처 문자열(호출하지 않음)
    permission: dict[str, Any]
    collected_at: str | None
    parser: dict[str, Any]
    title: str | None
    language: str | None
    line_count: int
    trust: str = "untrusted"
    status: str = Status.FAILED
    indexable: bool = False
    exclusion_reasons: list[str] = field(default_factory=list)
    fallback_used: bool = False
    fallback_reason: str | None = None
    # 복구 정보: 원래 파서·대체 파서·사유·손실된 구조(정상 파서 성공이면 빈 dict)
    recovery: dict[str, Any] = field(default_factory=dict)
    pdf: dict[str, Any] = field(default_factory=dict)  # PDF 쪽별 상태·집계(본문 없음)
    validation_status: str = "NOT_RUN"
    problems: list[dict[str, Any]] = field(default_factory=list)
    duplicate_of: str | None = None
    source_instance_id: str | None = None
    duplicate_of_instance_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DocResult:
    """파일 하나의 처리 결과(배치 집계용)."""

    file_name: str
    status: Status
    detection: Detection | None
    document: SourceDocument | None
    chunks: list[UChunk]
    error_type: str | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
