"""구조화 이벤트 로그(JSONL). 문서 처리 단계마다 한 줄씩 **추가만** 한다.

- 실패·복구 기록을 지우거나 성공으로 덮어쓰지 않는다(새 실행은 새 파일 `events-<run_id>.jsonl`, 존재하면 거부).
- 원문·개인 경로·개인정보·인증정보를 쓰지 않는다: 메시지는 `sanitize_message` 를 거치고 길이를 제한한다.
- 로그는 재현 가능한 산출물(청크·문서·보고서)과 분리된 `logs/` 에 둔다. 시각·처리 시간 같은 비결정 필드는
  이 파일에만 있고 청크 ID·콘텐츠 SHA 에 영향을 주지 않는다.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_MESSAGE = 200

_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"[A-Za-z]:[\\/][^\s'\"<>|]+"), "<path>"),
    (re.compile(r"(?<![\w<])/(?:[\w.\-~ ]+/)+[\w.\-~]*"), "<path>"),
    (re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+"), "<email>"),
    (re.compile(r"\b\d{6}-?[1-4]\d{6}\b"), "<rrn>"),
    (re.compile(r"\b01[016789][- ]?\d{3,4}[- ]?\d{4}\b"), "<phone>"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"), "<secret>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<secret>"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"), "<secret>"),
    (
        re.compile(r"(?i)\b(api[_-]?key|token|passwd|password|secret)\b\s*[=:]\s*\S+"),
        r"\1=<secret>",
    ),
]


def sanitize_message(message: object) -> str:
    text = " ".join(str(message).split())
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text if len(text) <= MAX_MESSAGE else text[: MAX_MESSAGE - 1] + "…"


# ── 허용 어휘: 로그 값은 아래 고정 집합·형식만 허용한다(임의 문자열·예외 메시지·원문 금지) ──
STAGES = frozenset(
    {"batch", "detect", "normalize", "parse", "validate", "chunk", "document", "page", "extract"}
)
EVENTS = frozenset(
    {
        "start",
        "end",
        "done",
        "attempt",
        "fallback_switch",
        "recovered",
        "degraded",
        "source",
        "chunks",
        "final",
        "summary",
    }
)
STATUSES = frozenset(
    {"ok", "failed", "switch", "started", "finished", "skipped"}
    | {
        "OK",
        "RECOVERED",
        "DEGRADED",
        "REVIEW_REQUIRED",
        "NEEDS_OCR",
        "FAILED",
        "UNSUPPORTED",
        "SKIPPED",
    }
    | {"EMPTY", "CORRUPT", "ENCRYPTED", "TOO_LARGE", "SECURITY_BLOCKED"}
    | {"PASS", "WARN", "FAIL", "NOT_RUN"}
)
# 오류 코드 → 고정 안전 메시지(예외 문자열을 그대로 쓰지 않는다)
ERROR_MESSAGES: dict[str, str] = {
    "file_not_found": "input file not found",
    "file_unreadable": "input file could not be read",
    "empty": "file is empty",
    "unsupported": "format is not supported yet",
    "corrupt": "file is corrupt or cannot be decoded",
    "encrypted": "file is encrypted",
    "too_large": "file exceeds the size limit",
    "security_blocked": "blocked by a security rule",
    "no_parser": "no parser registered for this format",
    "validation_failed": "validation failed",
    "internal_error": "unexpected internal error",
    "limit_exceeded": "a processing limit was exceeded",
    "unclosed_code_fence": "markdown code fence is not closed",
    "csv_malformed": "csv structure is malformed",
    "not_tabular": "content has no consistent table structure",
    "inconsistent_columns": "column counts are inconsistent",
    "empty_text": "no text content",
    "parser_exception": "parser raised an unexpected error",
    "encoding_unverified": "text encoding could not be verified",
    "structure_degraded": "recovered with structure loss",
    "page_error": "page extraction raised an error",
    "empty_page": "page has no extractable text",
    "text_garbled": "extracted text is garbled",
    "table_extraction_failed": "table structure could not be extracted",
    "image_only_page": "page has images but no text layer (OCR needed)",
    "low_text_image_page": "page is mostly image with almost no text (OCR needed)",
    "pdf_repaired": "pdf file was damaged and had to be repaired",
    "too_many_pages": "pdf exceeds the page limit",
    "pdf_dependency_missing": "pdf library is not installed",
}
QUALITY_CODES = frozenset({"EMPTY_BODY", "EXTRACTION_LOSS"})
_SUFFIX = "|max_attempts_exhausted"
_DOC_ID = re.compile(r"^(?:doc|unreadable)-[0-9a-f]{16}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_PARSER = re.compile(r"^[a-z0-9_\-]{1,32}$")
_VERSION = re.compile(r"^[A-Za-z0-9._\-]{1,32}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_SAFE_DETAIL = re.compile(r"^[A-Za-z0-9_:=,.<>|/ \-]{0,200}$")


def error_message(error_type: str | None) -> str | None:
    """오류 코드의 고정 메시지. 알 수 없는 코드는 None(호출자가 위반으로 처리)."""
    if error_type is None:
        return None
    base = error_type[: -len(_SUFFIX)] if error_type.endswith(_SUFFIX) else error_type
    if base.startswith("quality:"):
        return f"quality gate failed: {base[8:]}" if base[8:] in QUALITY_CODES else None
    return ERROR_MESSAGES.get(base)


FIELDS = (
    "seq",
    "ts",
    "run_id",
    "document_id",
    "source_sha256",
    "stage",
    "event",
    "parser",
    "parser_version",
    "attempt",
    "page_number",
    "status",
    "error_type",
    "sanitized_error_message",
    "fallback_used",
    "fallback_reason",
    "latency_ms",
    "block_count",
    "chunk_count",
    "character_count",
    "warning_count",
    "validation_status",
)


class EventLog:
    """append-only JSONL. 값은 허용 어휘로 검증하고, 위반은 `INVALID` 로 바꿔 기록하며 `violations` 에 센다."""

    def __init__(
        self,
        path: Path | None,
        run_id: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = path
        self.run_id = run_id if _RUN_ID.match(run_id) else "INVALID"
        self._clock = clock or (lambda: datetime.now(UTC))
        self._seq = 0
        self.events: list[dict[str, Any]] = []
        self.violations: list[str] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8"):  # 기존 로그를 덮어쓰지 않는다
                pass

    def _bad(self, field: str) -> str:
        self.violations.append(field)
        return "INVALID"

    def _check_str(self, field: str, value: str | None, allowed: Any) -> str | None:
        if value is None:
            return None
        ok = (
            value in allowed
            if isinstance(allowed, (set, frozenset))
            else bool(allowed.match(value))
        )
        return value if ok else self._bad(field)

    def _check_int(self, field: str, value: float | None, *, integer: bool = True) -> float | None:
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or value < 0
            or (integer and not isinstance(value, int))
        ):
            self.violations.append(field)
            return None
        return value

    def emit(
        self,
        stage: str,
        event: str,
        *,
        status: str | None = None,
        document_id: str | None = None,
        source_sha256: str | None = None,
        parser: str | None = None,
        parser_version: str | None = None,
        attempt: int | None = None,
        page_number: int | None = None,
        error_type: str | None = None,
        message: object | None = None,
        fallback_used: bool = False,
        fallback_reason: str | None = None,
        latency_ms: float | None = None,
        block_count: int | None = None,
        chunk_count: int | None = None,
        character_count: int | None = None,
        warning_count: int | None = None,
        validation_status: str | None = None,
    ) -> dict[str, Any]:
        self._seq += 1
        text: str | None = None
        if error_type is not None:
            text = error_message(error_type)
            if text is None:  # 카탈로그에 없는 오류 코드
                error_type, text = self._bad("error_type"), "unknown error"
        elif message is not None:
            detail = sanitize_message(message)
            text = detail if _SAFE_DETAIL.match(detail) else "<redacted>"
        if fallback_reason is not None and error_message(fallback_reason) is None:
            fallback_reason = self._bad("fallback_reason")
        row: dict[str, Any] = {
            "seq": self._seq,
            "ts": self._clock().isoformat(),
            "run_id": self.run_id,
            "document_id": self._check_str("document_id", document_id, _DOC_ID),
            "source_sha256": self._check_str("source_sha256", source_sha256, _SHA),
            "stage": self._check_str("stage", stage, STAGES),
            "event": self._check_str("event", event, EVENTS),
            "parser": self._check_str("parser", parser, _PARSER),
            "parser_version": self._check_str("parser_version", parser_version, _VERSION),
            "attempt": self._check_int("attempt", attempt),
            "page_number": self._check_int("page_number", page_number),
            "status": self._check_str("status", status, STATUSES),
            "error_type": error_type,
            "sanitized_error_message": text,
            "fallback_used": bool(fallback_used),
            "fallback_reason": fallback_reason,
            "latency_ms": None
            if latency_ms is None
            else (
                round(float(latency_ms), 3)
                if self._check_int("latency_ms", latency_ms, integer=False) is not None
                else None
            ),
            "block_count": self._check_int("block_count", block_count),
            "chunk_count": self._check_int("chunk_count", chunk_count),
            "character_count": self._check_int("character_count", character_count),
            "warning_count": self._check_int("warning_count", warning_count),
            "validation_status": self._check_str("validation_status", validation_status, STATUSES),
        }
        self.events.append(row)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


class Stopwatch:
    def __init__(self) -> None:
        self._t0 = time.perf_counter()

    def ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000.0
