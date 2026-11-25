"""CSV 파서(표준 `csv`): 구분자 감지·헤더 감지·행 단위 블록. 위치 = 레코드 번호 + 줄 범위.

표 구조가 아니거나(`not_tabular`), 열 수가 크게 어긋나거나(`inconsistent_columns`), 따옴표가 깨진
입력(`csv_malformed`)은 복구 가능한 오류로 알려 TXT 파서 Fallback 이 처리하게 한다.
필드 크기·열 수 한도 초과는 우회하지 않는다(terminal).
"""

from __future__ import annotations

import csv
import io
from collections import Counter

from brag.ingest.universal.models import Block, Locator, ParsedDocument
from brag.ingest.universal.parsers.base import (
    ParseContext,
    ParseError,
    block_id,
    check_block_size,
    split_lines,
)

CANDIDATES = (",", "\t", ";", "|")
MIN_CONSISTENCY = 0.6  # 감지 표본에서 같은 열 수를 가진 줄의 비율
MAX_RAGGED_RATIO = 0.3  # 전체에서 최빈 열 수와 다른 행의 비율 상한


def detect_delimiter(text: str) -> tuple[str | None, float, int]:
    """(구분자, 일관성, 최빈 열 수). 표로 보이지 않으면 구분자 None."""
    sample = [line for line in text.split("\n") if line.strip()][:50]
    best: tuple[str, float, int] | None = None
    for d in CANDIDATES:
        try:
            counts = [len(r) for r in csv.reader(sample, delimiter=d)]
        except csv.Error:
            continue
        if not counts:
            continue
        mode, freq = Counter(counts).most_common(1)[0]
        if mode < 2:
            continue
        cand = (d, freq / len(counts), mode)
        if best is None or (cand[1], cand[2]) > (best[1], best[2]):
            best = cand
    if best is None or best[1] < MIN_CONSISTENCY:
        return None, best[1] if best else 0.0, best[2] if best else 0
    return best


def looks_like_header(cells: list[str]) -> bool:
    stripped = [c.strip() for c in cells]
    if len(stripped) < 2 or any(not c for c in stripped) or len(set(stripped)) != len(stripped):
        return False

    def numeric(c: str) -> bool:
        try:
            float(c.replace(",", ""))
            return True
        except ValueError:
            return False

    return not all(numeric(c) for c in stripped)


def _flat(cell: str) -> str:
    return " ".join(cell.split())


class CsvParser:
    name = "csv"
    version = "1"

    def parse(self, text: str, ctx: ParseContext) -> ParsedDocument:
        if not text.strip():
            raise ParseError("empty_text", "본문이 비어 있음")
        split_lines(text, ctx)  # 줄 수 한도
        delimiter, _, _ = detect_delimiter(text)
        if delimiter is None:
            raise ParseError("not_tabular", "일정한 열 구조를 찾지 못함")

        records: list[tuple[list[str], int, int]] = []
        previous = csv.field_size_limit(ctx.limits.max_csv_field_chars)
        try:
            reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
            seen = 0
            while True:
                try:
                    row = next(reader)
                except StopIteration:
                    break
                end = reader.line_num
                if row:
                    if len(row) > ctx.limits.max_csv_columns:
                        raise ParseError(
                            "limit_exceeded", f"열 수 한도 초과({len(row)})", terminal=True
                        )
                    records.append((row, seen + 1, end))
                seen = end
        except csv.Error as exc:
            if "field larger than field limit" in str(exc):
                raise ParseError(
                    "limit_exceeded", "CSV 필드 크기 한도 초과", terminal=True
                ) from exc
            raise ParseError("csv_malformed", f"CSV 구조 오류: {exc}") from exc
        finally:
            csv.field_size_limit(previous)

        if not records:
            raise ParseError("empty_text", "레코드 없음")

        mode = Counter(len(r) for r, _, _ in records).most_common(1)[0][0]
        ragged = sum(1 for r, _, _ in records if len(r) != mode)
        if ragged / len(records) > MAX_RAGGED_RATIO:
            raise ParseError(
                "inconsistent_columns", f"열 수가 일정하지 않음({ragged}/{len(records)}행)"
            )

        header: list[str] | None = None
        blocks: list[Block] = []
        warnings: list[str] = []
        first_cells = records[0][0]
        if looks_like_header(first_cells) and len(first_cells) == mode:
            header = first_cells
        for number, (cells, a, b) in enumerate(records, start=1):
            order = len(blocks)
            is_header = header is not None and number == 1
            body = " | ".join(_flat(c) for c in cells)
            check_block_size(body, ctx)
            blocks.append(
                Block(
                    block_id=block_id(order),
                    kind="header" if is_header else "table_row",
                    text=body,
                    locator=Locator(
                        "row_range",
                        a,
                        b,
                        row_start=number,
                        row_end=number,
                        header_row=1 if header is not None else None,
                    ),
                    order=order,
                    attrs={"cells": cells, "ragged": len(cells) != mode},
                )
            )
        if ragged:
            warnings.append(f"ragged_rows:{ragged}")
        meta = {
            "delimiter": delimiter,
            "columns": mode,
            "header_detected": header is not None,
            "records": len(records),
        }
        return ParsedDocument(self.name, self.version, "csv", blocks, warnings, meta)
