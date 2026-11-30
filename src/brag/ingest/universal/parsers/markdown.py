"""Markdown 파서(표준 라이브러리 줄 파서): 제목 경로·코드 펜스·표·목록·문단·frontmatter.

위치 = 줄 범위 + 제목 경로(`heading_path`). 구조가 깨진 입력(닫히지 않은 코드 펜스)은 복구 가능한
`ParseError` 로 알려 Fallback(TXT 파서)이 처리하게 한다. 지원하지 않는 문법(HTML 블록, 각주, 링크 정의)은
문단 텍스트로 남는다(내용을 버리지 않는다).
"""

from __future__ import annotations

import re

from brag.ingest.universal.models import Block, Locator, ParsedDocument
from brag.ingest.universal.parsers.base import (
    ParseContext,
    ParseError,
    block_id,
    check_block_size,
    split_lines,
)

_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LIST = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+\S")
_TABLE_SEP = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")


def _is_table_start(lines: list[str], i: int) -> bool:
    return (
        "|" in lines[i]
        and i + 1 < len(lines)
        and "|" in lines[i + 1]
        and _TABLE_SEP.match(lines[i + 1]) is not None
    )


def _is_block_start(lines: list[str], i: int) -> bool:
    line = lines[i]
    return bool(_FENCE.match(line) or _ATX.match(line) or _is_table_start(lines, i))


class MarkdownParser:
    name = "markdown"
    version = "1"
    structure = frozenset({"paragraphs", "headings", "code", "tables", "lists"})

    def parse(self, text: str, ctx: ParseContext) -> ParsedDocument:
        if not text.strip():
            raise ParseError("empty_text", "본문이 비어 있음")
        lines = split_lines(text, ctx)
        n = len(lines)
        blocks: list[Block] = []
        stack: list[tuple[int, str]] = []

        def path() -> tuple[str, ...]:
            return tuple(title for _, title in stack)

        def add(kind: str, a: int, b: int, **extra: object) -> None:
            body = "\n".join(lines[a:b])
            check_block_size(body, ctx)
            order = len(blocks)
            blocks.append(
                Block(
                    block_id=block_id(order),
                    kind=kind,
                    text=body,
                    locator=Locator("line_range", a + 1, b, heading_path=path()),
                    order=order,
                    level=extra.pop("level", None),  # type: ignore[arg-type]
                    heading_path=path(),
                    attrs=dict(extra),
                )
            )

        i = 0
        if n and lines[0].strip() == "---":
            for j in range(1, min(n, 200)):
                if lines[j].strip() in ("---", "..."):
                    add("frontmatter", 0, j + 1)
                    i = j + 1
                    break

        while i < n:
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            fence = _FENCE.match(line)
            if fence:
                marker = fence.group(1)
                closer = re.compile(rf"^ {{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$")
                end = next((j for j in range(i + 1, n) if closer.match(lines[j])), None)
                if end is None:
                    raise ParseError("unclosed_code_fence", f"닫히지 않은 코드 펜스(줄 {i + 1})")
                add("code", i, end + 1)
                i = end + 1
                continue
            atx = _ATX.match(line)
            if atx:
                level, title = len(atx.group(1)), atx.group(2).strip()
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                add("heading", i, i + 1, level=level, title=title)
                i += 1
                continue
            if _is_table_start(lines, i):
                j = i + 2
                while j < n and lines[j].strip() and "|" in lines[j]:
                    j += 1
                add("table", i, j)
                i = j
                continue
            if _LIST.match(line):
                j = i + 1
                while (
                    j < n
                    and lines[j].strip()
                    and (_LIST.match(lines[j]) or lines[j].startswith((" ", "\t")))
                ):
                    j += 1
                add("list", i, j)
                i = j
                continue
            if i + 1 < n and _SETEXT.match(lines[i + 1]) and not _is_block_start(lines, i):
                level = 1 if lines[i + 1].strip().startswith("=") else 2
                title = line.strip()
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                add("heading", i, i + 2, level=level, title=title, setext=True)
                i += 2
                continue
            j = i + 1
            while j < n and lines[j].strip() and not _is_block_start(lines, j):
                j += 1
            add("paragraph", i, j)
            i = j

        if not blocks:
            raise ParseError("empty_text", "구조를 찾지 못함")
        return ParsedDocument(self.name, self.version, "markdown", blocks)
