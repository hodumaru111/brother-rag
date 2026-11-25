"""PDF 쪽 단위 추출 파이프라인: Primary(PyMuPDF) → 품질 게이트 → **쪽 단위** Fallback(pdfplumber).

정책
- 쪽마다 독립적으로 처리한다. 정상 추출된 쪽은 다시 처리하지 않고, 실패한 쪽만 대체 파서를 한 번 시도한다
  (`max_attempts_per_page`, 무한 재시도 없음). 대체 파서 결과도 같은 게이트를 통과해야 한다.
- 전환 조건: 쪽 추출 예외, 본문 없음(`empty_page`), 깨진 글자 비율 초과(`text_garbled`), 표 감지 오류
  (`table_extraction_failed`). 암호화·손상·쪽 수 한도·쪽 글자 수 한도는 우회하지 않는다(terminal).
- 쪽 상태: OK / RECOVERED(대체 파서로 복구, 구조 종류 보존) / DEGRADED(표 구조 불확실·글자 깨짐) /
  NEEDS_OCR(이미지 위주·텍스트 레이어 없음) / BLANK(진짜 빈 쪽) / FAILED(두 파서 모두 실패).
- 추출하지 못한 본문을 만들어 내지 않는다. OCR 은 하지 않는다.
- 문서 상태: 쓸 수 있는 쪽이 없으면 NEEDS_OCR / FAILED / SKIPPED, 일부 쪽이 NEEDS_OCR·FAILED 이면 DEGRADED +
  `incomplete`(색인 보류), DEGRADED 쪽이 있으면 DEGRADED, 대체 파서로 복구한 쪽만 있으면 RECOVERED, 아니면 OK.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from brag.ingest.universal.event_log import EventLog, Stopwatch
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import Block, Locator, ParsedDocument, Status
from brag.ingest.universal.parsers.base import block_id
from brag.ingest.universal.parsers.csv import decide_header
from brag.ingest.universal.parsers.pdf import (
    BBox,
    PageExtract,
    PdfPlumberExtractor,
    PyMuPdfExtractor,
    TableData,
    TocEntry,
    sections_by_page,
)

_TABLE_TITLE = re.compile(r"^\s*(?:표|Table)\s*\d", re.IGNORECASE)
USABLE = ("OK", "RECOVERED", "DEGRADED")


@dataclass(frozen=True)
class PdfPolicy:
    fallback_enabled: bool = True
    max_attempts_per_page: int = 2
    garble_ratio: float = 0.01  # 깨진 글자(U+FFFD·사설 영역) 비율 상한
    ocr_image_ratio: float = 0.5  # 이미지가 쪽 넓이의 이 비율 이상이고
    ocr_max_chars: int = 30  # 본문이 이 글자 수 미만이면 OCR 필요
    detect_tables: bool = True  # False 면 표를 추출하지 않는다(사용자 선택, 문서 기록에 남김)


@dataclass
class PageResult:
    page_number: int
    status: str = "FAILED"  # OK|RECOVERED|DEGRADED|NEEDS_OCR|BLANK|FAILED
    reason: str | None = None  # 처음 실패·판정 사유 코드
    extract: PageExtract | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    fallback_attempted: bool = False

    def record(self) -> dict[str, Any]:
        ex = self.extract
        return {
            "page": self.page_number,
            "status": self.status,
            "reason": self.reason,
            "parser": ex.parser if ex else None,
            "parser_version": ex.parser_version if ex else None,
            "attempts": self.attempts,
            "chars": len(ex.text) if ex else 0,
            "blocks": len(ex.blocks) if ex else 0,
            "tables": len(ex.tables) if ex else 0,
            "images": ex.image_count if ex else 0,
            "image_area_ratio": ex.image_area_ratio if ex else 0.0,
            "flags": sorted(self.flags),
        }


@dataclass
class PdfExtraction:
    status: Status
    parsed: ParsedDocument | None
    pages: list[PageResult]
    stats: dict[str, int]
    degraded: bool = False
    incomplete_reasons: list[str] = field(default_factory=list)
    error_type: str | None = None

    def details(self) -> dict[str, Any]:
        return {"page_stats": self.stats, "pages": [p.record() for p in self.pages]}


Factory = Callable[[bytes], Any]


def _garble_ratio(text: str) -> float:
    bad = sum(1 for ch in text if ch == "�" or "" <= ch <= "")
    return bad / max(len(text), 1)


def _gate(ex: PageExtract | None, policy: PdfPolicy) -> str | None:
    """품질 게이트: 통과하면 None, 아니면 사유 코드."""
    if ex is None:
        return "page_error"
    if not ex.text:
        return "empty_page"
    if _garble_ratio(ex.text) > policy.garble_ratio:
        return "text_garbled"
    if ex.table_error:
        return "table_extraction_failed"
    return None


def _emit_attempt(
    log: EventLog, doc_id, sha, ex_name, ex_version, attempt, page, reason, ex, sw, used, first
):
    log.emit(
        "page",
        "attempt",
        status="failed" if reason else "ok",
        document_id=doc_id,
        source_sha256=sha,
        parser=ex_name,
        parser_version=ex_version,
        attempt=attempt,
        page_number=page,
        error_type=reason,
        fallback_used=used,
        fallback_reason=first if used else None,
        latency_ms=sw.ms(),
        character_count=len(ex.text) if ex else None,
        block_count=len(ex.blocks) if ex else None,
    )


def _classify_empty(candidates: list[PageExtract | None]) -> tuple[str, str]:
    images = max((c.image_count for c in candidates if c), default=0)
    if images > 0:
        return "NEEDS_OCR", "image_only_page"
    return "BLANK", "empty_page"


def _extract_page(
    index: int,
    primary: Any,
    get_fallback: Callable[[], Any | None],
    limits: Limits,
    policy: PdfPolicy,
    log: EventLog,
    doc_id: str,
    sha: str,
) -> PageResult:
    page = index + 1
    res = PageResult(page)
    sw = Stopwatch()
    try:
        ex1: PageExtract | None = primary.extract_page(index)
        err1: str | None = None
    except Exception:
        ex1, err1 = None, "page_error"
    if ex1 is not None and len(ex1.text) > limits.max_page_chars:
        res.status, res.reason = (
            "FAILED",
            "limit_exceeded",
        )  # 처리 한도: 대체 파서로 우회하지 않는다
        res.attempts.append(
            {
                "parser": primary.name,
                "attempt": 1,
                "status": "failed",
                "error_type": "limit_exceeded",
            }
        )
        log.emit(
            "page",
            "attempt",
            status="failed",
            document_id=doc_id,
            source_sha256=sha,
            parser=primary.name,
            parser_version=primary.version,
            attempt=1,
            page_number=page,
            error_type="limit_exceeded",
            latency_ms=sw.ms(),
        )
        return _final(res, log, doc_id, sha, None)
    reason1 = err1 or _gate(ex1, policy)
    res.attempts.append(
        {
            "parser": primary.name,
            "attempt": 1,
            "status": "failed" if reason1 else "ok",
            "error_type": reason1,
        }
    )
    _emit_attempt(
        log, doc_id, sha, primary.name, primary.version, 1, page, reason1, ex1, sw, False, None
    )
    final: PageExtract | None = ex1
    candidates = [ex1]

    if reason1 is None:
        res.status = "OK"
    else:
        res.reason = reason1
        fallback = (
            get_fallback()
            if policy.fallback_enabled and policy.max_attempts_per_page >= 2
            else None
        )
        if fallback is None:
            res.status, final = _settle(res, ex1, None, reason1, None, candidates)
        else:
            res.fallback_attempted = True
            log.emit(
                "page",
                "fallback_switch",
                status="switch",
                document_id=doc_id,
                source_sha256=sha,
                parser=fallback.name,
                parser_version=fallback.version,
                attempt=2,
                page_number=page,
                error_type=reason1,
                fallback_used=True,
                fallback_reason=reason1,
            )
            sw2 = Stopwatch()
            try:
                ex2: PageExtract | None = fallback.extract_page(index)
                err2: str | None = None
            except Exception:
                ex2, err2 = None, "page_error"
            reason2 = err2 or _gate(ex2, policy)
            if reason1 == "table_extraction_failed" and reason2 is None:
                if _norm(ex1.text) == _norm(ex2.text):
                    # Retain primary text and coordinates; only table structure is recovered.
                    ex2 = replace(ex1, tables=ex2.tables, table_error=False)
                    res.flags.append("primary_body_preserved")
                else:
                    ex2, reason2 = None, "table_context_mismatch"
            res.attempts.append(
                {
                    "parser": fallback.name,
                    "attempt": 2,
                    "status": "failed" if reason2 else "ok",
                    "error_type": reason2,
                }
            )
            _emit_attempt(
                log,
                doc_id,
                sha,
                fallback.name,
                fallback.version,
                2,
                page,
                reason2,
                ex2,
                sw2,
                True,
                reason1,
            )
            candidates.append(ex2)
            if reason2 is None:
                res.status, final = "RECOVERED", ex2
                res.flags.append("fallback_page")
                log.emit(
                    "page",
                    "recovered",
                    status="RECOVERED",
                    document_id=doc_id,
                    source_sha256=sha,
                    parser=fallback.name,
                    parser_version=fallback.version,
                    attempt=2,
                    page_number=page,
                    fallback_used=True,
                    fallback_reason=reason1,
                )
            else:
                res.status, final = _settle(res, ex1, ex2, reason1, reason2, candidates)

    if reason1 == "table_extraction_failed" and res.status != "RECOVERED":
        final, res.status = ex1, "DEGRADED"
        res.flags.append("primary_body_preserved")
    res.extract = final
    if (
        res.status in USABLE
        and final is not None
        and (
            final.image_area_ratio >= policy.ocr_image_ratio
            and len(final.text) < policy.ocr_max_chars
        )
    ):
        res.status, res.reason = "NEEDS_OCR", "low_text_image_page"
    return _final(res, log, doc_id, sha, final)


def _settle(res: PageResult, ex1, ex2, reason1, reason2, candidates):
    """대체 파서가 없거나 실패한 쪽의 최종 상태. 만들어 내는 값 없이 가장 나은 추출만 쓴다."""
    reasons = {reason1, reason2} - {None}
    have = [c for c in (ex1, ex2) if c is not None and c.text]
    if reason1 == "table_extraction_failed" and ex1 is not None and ex1.text:
        res.flags.append("table_structure_unknown")  # 본문은 정상, 표 구조만 불확실
        return "DEGRADED", ex1
    if not have:
        if all(c is None for c in (ex1, ex2)):
            return "FAILED", None  # 두 파서 모두 예외(또는 대체 파서 없음)
        status, code = _classify_empty(candidates)
        res.reason = code
        return status, None
    best = min(have, key=lambda c: _garble_ratio(c.text))
    if "text_garbled" in reasons:
        res.flags.append("text_garbled")
    if "table_extraction_failed" in reasons:
        res.flags.append("table_structure_unknown")
    return "DEGRADED", best


def _final(
    res: PageResult, log: EventLog, doc_id: str, sha: str, final: PageExtract | None
) -> PageResult:
    status = "SKIPPED" if res.status == "BLANK" else res.status
    degraded_event = res.status == "DEGRADED"
    if degraded_event:
        log.emit(
            "page",
            "degraded",
            status="DEGRADED",
            document_id=doc_id,
            source_sha256=sha,
            page_number=res.page_number,
            error_type=res.reason,
            fallback_used=res.fallback_attempted,
            fallback_reason=res.reason if res.fallback_attempted else None,
        )
    log.emit(
        "page",
        "final",
        status=status,
        document_id=doc_id,
        source_sha256=sha,
        parser=final.parser if final else None,
        parser_version=final.parser_version if final else None,
        page_number=res.page_number,
        error_type=res.reason
        if res.status in ("NEEDS_OCR", "DEGRADED", "FAILED", "BLANK")
        else None,
        fallback_used=res.fallback_attempted,
        fallback_reason=res.reason if res.fallback_attempted else None,
        character_count=len(final.text) if final else 0,
        block_count=len(final.blocks) if final else 0,
        warning_count=len(res.flags),
    )
    return res


def _overlap_ratio(inner: BBox, outer: BBox) -> float:
    x0, y0 = max(inner[0], outer[0]), max(inner[1], outer[1])
    x1, y1 = min(inner[2], outer[2]), min(inner[3], outer[3])
    area = max(inner[2] - inner[0], 0.01) * max(inner[3] - inner[1], 0.01)
    return max(0.0, x1 - x0) * max(0.0, y1 - y0) / area


def _norm(text: str) -> str:
    return " ".join(text.split())


def _table_block(
    table: TableData,
    page: int,
    order: int,
    path: tuple[str, ...],
    page_status: str,
    title: str | None,
) -> Block:
    columns = max(len(r) for r in table.rows)
    numeric_units = re.compile(
        r"[-+]?\d+(?:[.,]\d+)?(?:\s*[×x]\s*\d+(?:[.,]\d+)?)*\s*(?:mm|cm|kg|g|ppm|dpi|매|장|%)",
        re.IGNORECASE,
    )
    # Classification only: emitted rows, units and model names remain untouched.
    evidence_rows = [
        ["0" if numeric_units.fullmatch(cell.strip()) else cell for cell in row]
        for row in table.rows
    ]
    is_header, uncertain = decide_header(evidence_rows, columns, "auto")
    lines = [" | ".join(row) for row in table.rows]
    header_line = lines[0] if is_header else None
    ranges: list[tuple[int, int]] = []
    pos = 0
    for i, line in enumerate(lines):
        if not (is_header and i == 0):
            ranges.append((pos, pos + len(line)))
        pos += len(line) + 1
    return Block(
        block_id=block_id(order),
        kind="table",
        text="\n".join(lines),
        locator=Locator(
            "pdf_page", 0, 0, page_start=page, page_end=page, bbox=table.bbox, heading_path=path
        ),
        order=order,
        heading_path=path,
        attrs={
            "extractor": table.source,
            "page_status": page_status,
            "header": header_line,
            "title": title,
            "row_ranges": ranges,
            "n_rows": len(ranges),
            "n_cols": columns,
            "header_uncertain": uncertain,
        },
    )


def build_parsed(
    pages: list[PageResult],
    toc: list[TocEntry],
    page_count: int,
    primary_name: str,
    primary_version: str,
) -> ParsedDocument:
    """쪽 결과 → 블록(제목·문단·표, bbox 포함)과 쪽 블록(쪽 전체 본문). 제목 경로는 목차 위치 기반."""
    by_page: dict[int, list[TocEntry]] = {}
    for e in toc:
        if 1 <= e.page <= page_count:
            by_page.setdefault(e.page, []).append(e)
    page_sections = sections_by_page([[e.level, e.title, e.page] for e in toc], page_count)
    stack: list[tuple[int, str]] = []
    blocks: list[Block] = []
    page_blocks: list[Block] = []
    warnings: list[str] = []

    def apply(entry: TocEntry) -> None:
        while stack and stack[-1][0] >= entry.level:
            stack.pop()
        stack.append((entry.level, entry.title))

    def path() -> tuple[str, ...]:
        return tuple(t for _, t in stack)

    def emit_table(tbl: TableData, page: int, page_status: str, last_text: str | None) -> None:
        title = (
            last_text
            if last_text and len(last_text) <= 120 and _TABLE_TITLE.match(last_text)
            else None
        )
        blocks.append(_table_block(tbl, page, len(blocks), path(), page_status, title))

    for pr in pages:
        pending = by_page.get(pr.page_number, [])
        ex = pr.extract if pr.status in USABLE else None
        if ex is None:
            for e in pending:
                apply(e)
            continue
        # 어떤 블록 첫 줄과 일치하는 목차 항목(순서대로)을 찾고, 못 찾은 항목은 쪽 시작에서 적용
        matched: dict[int, TocEntry] = {}
        j = 0
        for bi, (_, text) in enumerate(ex.blocks):
            if j < len(pending) and _norm(text.split("\n", 1)[0]) == _norm(pending[j].title):
                matched[bi] = pending[j]
                j += 1
        matched_entries = set(id(e) for e in matched.values())
        for e in pending:
            if id(e) not in matched_entries:
                apply(e)
        in_table = [
            any(_overlap_ratio(box, t.bbox) >= 0.8 for t in ex.tables) for box, _ in ex.blocks
        ]
        tables = sorted(ex.tables, key=lambda t: (t.bbox[1], t.bbox[0]))
        emitted = 0
        last_text: str | None = None

        for bi, (box, text) in enumerate(ex.blocks):
            if in_table[bi]:
                continue
            while emitted < len(tables) and tables[emitted].bbox[1] <= box[1]:
                emit_table(tables[emitted], pr.page_number, pr.status, last_text)
                emitted += 1
            entry = matched.get(bi)
            if entry is not None:
                apply(entry)
            kind = "heading" if entry is not None else "paragraph"
            blocks.append(
                Block(
                    block_id=block_id(len(blocks)),
                    kind=kind,
                    text=text,
                    locator=Locator(
                        "pdf_page",
                        0,
                        0,
                        page_start=pr.page_number,
                        page_end=pr.page_number,
                        bbox=box,
                        heading_path=path(),
                    ),
                    order=len(blocks),
                    level=entry.level if entry is not None else None,
                    heading_path=path(),
                    attrs={"extractor": ex.parser, "page_status": pr.status},
                )
            )
            last_text = text
        while emitted < len(tables):
            emit_table(tables[emitted], pr.page_number, pr.status, last_text)
            emitted += 1
        page_blocks.append(
            Block(
                block_id=f"pg{pr.page_number:05d}",
                kind="page",
                text=ex.text,
                locator=Locator(
                    "pdf_page",
                    0,
                    0,
                    page_start=pr.page_number,
                    page_end=pr.page_number,
                    heading_path=path(),
                ),
                order=pr.page_number,
                heading_path=path(),
                attrs={"extractor": ex.parser, "page_status": pr.status},
            )
        )
    meta = {
        "pages": [p.record() for p in pages],
        "page_blocks": page_blocks,
        "page_sections": page_sections,
        "page_texts": {
            p.page_number: p.extract.text for p in pages if p.extract and p.status in USABLE
        },
    }
    return ParsedDocument(primary_name, primary_version, "pdf", blocks, warnings, meta)


def _stats(pages: list[PageResult]) -> dict[str, int]:
    count = lambda *s: sum(1 for p in pages if p.status in s)  # noqa: E731
    return {
        "pages_total": len(pages),
        "pages_ok": count("OK"),
        "pages_blank": count("BLANK"),
        "pages_needs_ocr": count("NEEDS_OCR"),
        "pages_fallback_attempted": sum(1 for p in pages if p.fallback_attempted),
        "pages_fallback_recovered": count("RECOVERED"),
        "pages_degraded": count("DEGRADED"),
        "pages_failed": count("FAILED"),
    }


def extract_pdf(
    data: bytes,
    doc_id: str,
    sha: str,
    limits: Limits,
    policy: PdfPolicy,
    log: EventLog,
    factories: tuple[Factory, Factory] | None = None,
) -> PdfExtraction:
    primary_f, fallback_f = factories or (PyMuPdfExtractor, PdfPlumberExtractor)
    try:
        primary = primary_f(data)
        primary.detect_tables = policy.detect_tables
    except Exception:
        return PdfExtraction(Status.FAILED, None, [], _stats([]), error_type="corrupt")
    fallback_box: dict[str, Any] = {}

    def get_fallback() -> Any | None:
        if "ex" not in fallback_box:
            try:
                fb = fallback_f(data)
                fb.detect_tables = policy.detect_tables
                if (
                    fb.page_count != primary.page_count
                ):  # 쪽 수 검증: 같은 쪽을 가리킨다고 믿을 수 없으면 쓰지 않음
                    fb.close()
                    fb = None
                fallback_box["ex"] = fb
            except Exception:  # 대체 파서를 열 수 없으면 Primary 결과만으로 판정
                fallback_box["ex"] = None
        return fallback_box["ex"]

    try:
        try:
            toc = primary.toc()
        except Exception:
            toc = []
        n = primary.page_count
        pages = [
            _extract_page(i, primary, get_fallback, limits, policy, log, doc_id, sha)
            for i in range(n)
        ]
        parsed = build_parsed(pages, toc, n, primary.name, primary.version)
    finally:
        primary.close()
        if fallback_box.get("ex") is not None:
            fallback_box["ex"].close()

    stats = _stats(pages)
    usable = [p for p in pages if p.status in USABLE]
    reasons: list[str] = []
    if stats["pages_needs_ocr"]:
        reasons.append("pages_need_ocr")
    if stats["pages_failed"]:
        reasons.append("pages_failed")
    if not usable:
        if stats["pages_needs_ocr"]:
            status, err = Status.NEEDS_OCR, "unsupported"
        elif stats["pages_failed"]:
            status, err = Status.FAILED, "parser_exception"
        else:
            status, err = Status.SKIPPED, "empty"
        degraded = False
    else:
        err = None
        degraded = stats["pages_degraded"] > 0 or bool(reasons)
        if degraded:
            status = Status.DEGRADED
        elif stats["pages_fallback_recovered"]:
            status = Status.RECOVERED
        else:
            status = Status.OK
    log.emit(
        "extract",
        "summary",
        status=status.value,
        document_id=doc_id,
        source_sha256=sha,
        parser=primary.name,
        parser_version=primary.version,
        fallback_used=stats["pages_fallback_attempted"] > 0,
        block_count=len(parsed.blocks),
        warning_count=stats["pages_degraded"] + stats["pages_failed"] + stats["pages_needs_ocr"],
        message=" ".join(f"{k.replace('pages_', '')}={v}" for k, v in stats.items()),
    )
    return PdfExtraction(status, parsed, pages, stats, degraded, reasons, err)
