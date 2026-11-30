"""TXT 파서: 빈 줄로 구분한 문단. 위치 = 줄 범위. 모든 형식의 최종 대체(Fallback) 파서."""

from __future__ import annotations

from brag.ingest.universal.models import Block, Locator, ParsedDocument
from brag.ingest.universal.parsers.base import (
    ParseContext,
    ParseError,
    blank_separated,
    block_id,
    check_block_size,
    split_lines,
)


class TextParser:
    name = "text"
    version = "1"
    structure = frozenset({"paragraphs"})

    def parse(self, text: str, ctx: ParseContext) -> ParsedDocument:
        if not text.strip():
            raise ParseError("empty_text", "본문이 비어 있음")
        lines = split_lines(text, ctx)
        blocks: list[Block] = []
        for order, (a, b) in enumerate(blank_separated(lines)):
            body = "\n".join(lines[a:b])
            check_block_size(body, ctx)
            blocks.append(
                Block(
                    block_id=block_id(order),
                    kind="paragraph",
                    text=body,
                    locator=Locator("line_range", a + 1, b),
                    order=order,
                )
            )
        return ParsedDocument(self.name, self.version, "txt", blocks)
