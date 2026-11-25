"""파서 공통: 오류 모델, 컨텍스트, 줄 단위 헬퍼."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Protocol

from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import ParsedDocument


class ParseError(Exception):
    """파싱 실패. `terminal=True`(한도 초과 등 보안·크기 제한)면 Fallback 으로 우회하지 않는다."""

    def __init__(self, error_type: str, message: str, *, terminal: bool = False) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.terminal = terminal


@dataclass(frozen=True)
class ParseContext:
    doc_id: str
    limits: Limits
    hints: dict[str, str] = field(default_factory=dict)  # 예: delimiter=탭, csv_header=auto


class Parser(Protocol):
    name: str
    version: str
    structure: frozenset[str]  # 이 파서가 보존하는 구조 요소(대체 파서와 비교해 손실을 판정)

    def parse(self, text: str, ctx: ParseContext) -> ParsedDocument: ...


def block_id(order: int) -> str:
    return f"b{order:05d}"


def split_lines(text: str, ctx: ParseContext) -> list[str]:
    lines = text.split("\n")
    if len(lines) > ctx.limits.max_lines:
        raise ParseError("limit_exceeded", f"줄 수 한도 초과({len(lines)})", terminal=True)
    return lines


def check_block_size(text: str, ctx: ParseContext) -> None:
    if len(text) > ctx.limits.max_block_chars:
        raise ParseError("limit_exceeded", f"블록 글자 수 한도 초과({len(text)})", terminal=True)


def blank_separated(lines: list[str]) -> Iterator[tuple[int, int]]:
    """빈 줄로 구분된 덩어리의 (시작, 끝+1) 0-based."""
    start: int | None = None
    for i, line in enumerate(lines):
        if line.strip():
            if start is None:
                start = i
        elif start is not None:
            yield start, i
            start = None
    if start is not None:
        yield start, len(lines)
