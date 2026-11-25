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
    def __init__(
        self,
        path: Path | None,
        run_id: str,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self._clock = clock or (lambda: datetime.now(UTC))
        self._seq = 0
        self.events: list[dict[str, Any]] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8"):  # 기존 로그를 덮어쓰지 않는다
                pass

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
        row: dict[str, Any] = {
            "seq": self._seq,
            "ts": self._clock().isoformat(),
            "run_id": self.run_id,
            "document_id": document_id,
            "source_sha256": source_sha256,
            "stage": stage,
            "event": event,
            "parser": parser,
            "parser_version": parser_version,
            "attempt": attempt,
            "status": status,
            "error_type": error_type,
            "sanitized_error_message": sanitize_message(message) if message is not None else None,
            "fallback_used": fallback_used,
            "fallback_reason": fallback_reason,
            "latency_ms": None if latency_ms is None else round(latency_ms, 3),
            "block_count": block_count,
            "chunk_count": chunk_count,
            "character_count": character_count,
            "warning_count": warning_count,
            "validation_status": validation_status,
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
