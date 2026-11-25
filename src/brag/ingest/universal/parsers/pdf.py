"""PDF 추출기: Primary = PyMuPDF, Fallback = pdfplumber (기존 저장소 `ingest` extra 의존성만 사용).

- 라이브러리는 **지연 import** 한다. 설치되어 있지 않으면 감지 단계에서 `UNSUPPORTED`(dependency_missing)로 끝난다.
- 쪽 번호는 항상 **PDF 파일 기준 1부터**(인쇄된 쪽번호 아님). 본문 정제(`clean_text`)와 목차→절 매핑
  (`sections_by_page`)은 운영 `brag.ingest.pipeline` 과 **같은 규칙**이며, 운영 모듈을 import 하지 않고
  동등성 테스트(`tests/test_universal_pdf.py`)로 고정한다.
- 추출만 한다: 스크립트·첨부·외부 링크는 실행·접근하지 않고, OCR 도 하지 않는다. 추출하지 못한 본문을 만들어 내지 않는다.
- 암호화(`needs_pass`/`is_encrypted`)·손상(열기 실패, 0쪽, MuPDF 가 복구한 파일)·쪽 수 한도 초과는 우회하지 않고
  `probe_pdf` 에서 거부한다(대체 파서로 돌리지 않는다).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import Any

# 운영 `brag.ingest.pipeline.clean_text` 와 동일: 제어문자만 제거하고 앞뒤 공백을 다듬는다
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BBox = tuple[float, float, float, float]


def clean_text(text: str) -> str:
    return _CONTROL_CHARS.sub("", text).strip()


@dataclass(frozen=True)
class TocEntry:
    level: int
    title: str
    page: int


def sections_by_page(toc: list[list], page_count: int) -> dict[int, tuple[str, str | None]]:
    """운영 `sections_by_page` 와 같은 규칙: 쪽마다 (section, section_path). 최상위 항목은 경로에서 뺀다."""
    entries = sorted(
        (page, order, level, title.strip())
        for order, (level, title, page) in enumerate(toc)
        if 1 <= page <= page_count
    )
    result: dict[int, tuple[str, str | None]] = {}
    stack: list[tuple[int, str]] = []
    index = 0
    current: tuple[str, str | None] | None = None
    for page in range(1, page_count + 1):
        while index < len(entries) and entries[index][0] <= page:
            _, _, level, title = entries[index]
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            names = [name for _, name in stack[1:]]
            current = (title, "Home > " + " > ".join(names) if names else None)
            index += 1
        if current is not None and current[0]:
            result[page] = current
    return result


@dataclass
class TableData:
    bbox: BBox
    rows: list[list[str]]  # 추출된 셀 그대로(None → ""), 값을 만들어 내지 않는다
    source: str  # pymupdf | pdfplumber


@dataclass
class PageExtract:
    page_number: int  # PDF 1-based
    parser: str
    parser_version: str
    text: str  # clean_text(쪽 전체 본문)
    blocks: list[tuple[BBox, str]]  # 읽기 순서의 텍스트 블록(정제·비어 있지 않음)
    image_count: int = 0
    image_area_ratio: float = 0.0
    tables: list[TableData] = field(default_factory=list)
    table_error: bool = False  # 표 감지 도중 오류(표 구조 불확실)


@dataclass
class PdfProbe:
    status: str  # ok | encrypted | corrupt | too_many_pages | dependency_missing
    page_count: int = 0
    reason: str = ""


def _valid_table(rows: list[list[str]]) -> bool:
    return (
        len(rows) >= 2
        and max(len(r) for r in rows) >= 2
        and any(c.strip() for r in rows for c in r)
    )


def _flat(cell: object) -> str:
    return " ".join(str(cell).split()) if cell is not None else ""


def _round_box(box) -> BBox:
    return (
        round(float(box[0]), 2),
        round(float(box[1]), 2),
        round(float(box[2]), 2),
        round(float(box[3]), 2),
    )


def probe_pdf(data: bytes, max_pages: int) -> PdfProbe:
    """열기·암호화·손상·쪽 수만 확인한다(본문은 읽지 않는다)."""
    try:
        import pymupdf
    except ImportError:
        return PdfProbe("dependency_missing", reason="pymupdf")
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:  # 열 수 없는 파일 = 손상(원인 문자열은 기록하지 않는다)
        return PdfProbe("corrupt", reason="open_failed")
    try:
        if doc.needs_pass or doc.is_encrypted:
            return PdfProbe("encrypted")
        if doc.is_repaired:
            return PdfProbe("corrupt", reason="pdf_repaired")
        count = doc.page_count
        if count <= 0:
            return PdfProbe("corrupt", reason="no_pages")
        if count > max_pages:
            return PdfProbe("too_many_pages", count, f"pages>{max_pages}")
        return PdfProbe("ok", count)
    finally:
        doc.close()


class PyMuPdfExtractor:
    """Primary. 본문(`get_text('text')`)·블록 위치·이미지·목차·표(`find_tables`)."""

    name = "pymupdf"
    detect_tables = True  # 표 감지는 비용이 크다(쪽당 수백 ms): 정책으로 끌 수 있다

    def __init__(self, data: bytes) -> None:
        import pymupdf

        self._mu = pymupdf
        self.version = str(getattr(pymupdf, "__version__", "0"))
        self._doc = pymupdf.open(stream=data, filetype="pdf")

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def toc(self) -> list[TocEntry]:
        return [
            TocEntry(int(lv), str(title).strip(), int(pg)) for lv, title, pg in self._doc.get_toc()
        ]

    def extract_page(self, index: int) -> PageExtract:
        page = self._doc[index]
        text = clean_text(page.get_text("text"))
        blocks: list[tuple[BBox, str]] = []
        for b in page.get_text("blocks"):
            if b[6] != 0:  # 0 = 텍스트 블록
                continue
            body = clean_text(b[4])
            if body:
                blocks.append((_round_box(b[:4]), body))
        area = page.rect.get_area() or 1.0
        infos = page.get_image_info()
        covered = 0.0
        for info in infos:
            inter = self._mu.Rect(info["bbox"]) & page.rect
            covered += inter.get_area() if not inter.is_empty else 0.0
        tables: list[TableData] = []
        table_error = False
        # 기본(lines) 전략은 그려진 선이 있어야 표를 찾는다: 벡터 그래픽이 없는 쪽은 건너뛰어 시간을 아낀다
        if text and self.detect_tables and page.get_cdrawings():
            try:
                for t in page.find_tables().tables:
                    rows = [[_flat(c) for c in row] for row in t.extract()]
                    if _valid_table(rows):
                        tables.append(TableData(_round_box(t.bbox), rows, self.name))
            except Exception:
                table_error = True
        return PageExtract(
            index + 1,
            self.name,
            self.version,
            text,
            blocks,
            len(infos),
            round(min(covered / area, 1.0), 4),
            tables,
            table_error,
        )

    def close(self) -> None:
        self._doc.close()


class PdfPlumberExtractor:
    """Fallback. 줄 단위 추출을 문단 블록으로 묶고, 표는 pdfplumber 로 다시 찾는다."""

    name = "pdfplumber"
    detect_tables = True

    def __init__(self, data: bytes) -> None:
        import pdfplumber

        self.version = str(getattr(pdfplumber, "__version__", "0"))
        self._pdf = pdfplumber.open(io.BytesIO(data))

    @property
    def page_count(self) -> int:
        return len(self._pdf.pages)

    def toc(self) -> list[TocEntry]:  # 목차는 Primary 만 제공한다
        return []

    def extract_page(self, index: int) -> PageExtract:
        page = self._pdf.pages[index]
        try:
            return self._extract_page(page, index)
        finally:
            page.close()  # release pdfplumber page caches even when extraction fails

    def _extract_page(self, page: Any, index: int) -> PageExtract:
        text = clean_text(page.extract_text() or "")
        lines = page.extract_text_lines() or []
        blocks: list[tuple[BBox, str]] = []
        group: list[dict] = []

        def flush() -> None:
            if group:
                body = clean_text("\n".join(g["text"] for g in group))
                if body:
                    blocks.append(
                        (
                            _round_box(
                                (
                                    min(g["x0"] for g in group),
                                    min(g["top"] for g in group),
                                    max(g["x1"] for g in group),
                                    max(g["bottom"] for g in group),
                                )
                            ),
                            body,
                        )
                    )
                group.clear()

        for line in lines:
            if group:
                prev = group[-1]
                height = max(prev["bottom"] - prev["top"], 1.0)
                if line["top"] - prev["bottom"] > 0.6 * height:
                    flush()
            group.append(line)
        flush()
        area = float(page.width * page.height) or 1.0
        covered = sum(
            max(0.0, min(im["x1"], page.width) - max(im["x0"], 0.0))
            * max(0.0, min(im["bottom"], page.height) - max(im["top"], 0.0))
            for im in page.images
        )
        tables: list[TableData] = []
        table_error = False
        if text and self.detect_tables:
            try:
                for t in page.find_tables():
                    rows = [[_flat(c) for c in row] for row in t.extract()]
                    if _valid_table(rows):
                        tables.append(TableData(_round_box(t.bbox), rows, self.name))
            except Exception:
                table_error = True
        return PageExtract(
            index + 1,
            self.name,
            self.version,
            text,
            blocks,
            len(page.images),
            round(min(covered / area, 1.0), 4),
            tables,
            table_error,
        )

    def close(self) -> None:
        self._pdf.close()
