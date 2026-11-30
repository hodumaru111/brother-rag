"""FMT table intake and provisional, separate diagnostic scoring."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

from .format_checks import FormatResult


@dataclass(frozen=True)
class DiagnosticSet:
    dataset_id: str
    source_sha256: str
    items: tuple[dict, ...]
    status: str = "DRAFT"

    def __post_init__(self):
        from .corpus import require_hash

        require_hash(self.source_sha256)
        if (
            self.dataset_id != "FMT-20"
            or not isinstance(self.items, tuple)
            or len(self.items) != 20
            or self.status != "DRAFT"
        ):
            raise ValueError("invalid_fixed_diagnostic_contract")

    def response_inputs(self):
        raise ValueError("diagnostic_team_approval_required")


def _row(cells, page):
    if len(cells) != 6 or any(c is None for c in cells):
        raise ValueError("table_columns_or_merged_cells")
    rawid, kind, question, fmt, facts, evidence = cells
    m = re.search(r"FMT\s*-?\s*([HF])\s*(\d{2})", rawid)
    if not m:
        raise ValueError("invalid_diagnostic_id")
    normalized = re.sub(r"\s+", "", kind)
    types = {
        "서식·계층": "document_hierarchy",
        "형식지정": "format_following",
        "hierarchy": "document_hierarchy",
        "format": "format_following",
    }
    if normalized not in types or not question.strip() or not fmt.strip() or not facts.strip():
        raise ValueError("row_column_alignment_review")
    expected_type = "document_hierarchy" if m[1] == "H" else "format_following"
    if types[normalized] != expected_type:
        raise ValueError("diagnostic_id_type_alignment")
    compact_evidence = re.sub(r"\s+", "", evidence)
    refs = [
        {"document_id": d, "pdf_page_1based": int(p)}
        for d, p in re.findall(r"(MAN-(?:INKJET-CVT830|LASER-CVL2508))p\.(\d+)", compact_evidence)
    ]
    partial = compact_evidence.count("MAN-") != len(refs) or not refs
    return {
        "original_id": f"FMT-{m[1]}{m[2]}",
        "evaluation_type": types[normalized],
        "question_raw": question,
        "question": " ".join(question.split()),
        "required_format_raw": fmt,
        "author_key_facts": [f.strip() for f in re.split(r"\s*[·]\s*", facts) if f.strip()],
        "author_evidence_raw": evidence,
        "author_evidence": refs,
        "source_pdf_pages": [page],
        "extraction_status": "PARTIAL_EVIDENCE_REVIEW_REQUIRED"
        if partial
        else "LAYOUT_REVIEW_REQUIRED",
        "author_claims_original_pdf_checked": False,
        "lab_source_verified": False,
        "review_status": "DRAFT",
        "gold_approved": False,
    }


def parse_fmt_pdf(path, *, expected_sha256):
    """Specialized six-column FMT adapter, not general PDF semantic analysis."""
    import pymupdf

    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("input_file_changed")
    rows = []
    author_claim = False
    with pymupdf.open(stream=raw, filetype="pdf") as pdf:
        for index, page in enumerate(pdf):
            if index == 0:
                header = re.sub(r"\s+", "", page.get_text(clip=page.rect, sort=True))
                author_claim = "정답은공식PDF원문쪽으로확인한사실만넣었다" in header
            tables = page.find_tables().tables
            for table in tables:
                if table.col_count != 6:
                    continue
                # Table.extract character sorting can interleave wrapped lines.
                # Use its geometry only, and extract each cell in PDF reading order.
                for geometry in table.rows:
                    if len(geometry.cells) != 6 or any(cell is None for cell in geometry.cells):
                        raise ValueError("table_columns_or_merged_cells")
                    cells = [
                        page.get_text(clip=pymupdf.Rect(cell) & page.rect, sort=True).strip()
                        for cell in geometry.cells
                    ]
                    if cells[0] and re.search(r"FMT\s*-?\s*[HF]\s*\d{2}", cells[0]):
                        item = _row(cells, index + 1)
                        item["source_cell_rects"] = [list(cell) for cell in geometry.cells]
                        rows.append(item)
                # Browser-print continuation can have an open top row outside detected grid.
                if table.bbox[1] > 0:
                    bounds = [c[0] for c in table.rows[0].cells] + [table.rows[0].cells[-1][2]]
                    above = page.get_text(
                        clip=pymupdf.Rect(bounds[0], 0, bounds[1], table.bbox[1]), sort=True
                    )
                    if re.search(r"FMT\s*-?\s*[HF]\s*\d{2}", above):
                        cells = [
                            page.get_text(
                                clip=pymupdf.Rect(bounds[j], 0, bounds[j + 1], table.bbox[1]),
                                sort=True,
                            ).strip()
                            for j in range(6)
                        ]
                        item = _row(cells, index + 1)
                        item["extraction_warnings"] = ["OPEN_TOP_ROW_REVIEW_REQUIRED"]
                        rows.append(item)
    by_id = {}
    for row in rows:
        key = row["original_id"]
        if key in by_id:
            raise ValueError("duplicate_or_split_pdf_row_review_required")
        by_id[key] = row
    ordered = sorted(
        by_id.values(),
        key=lambda x: (0 if x["original_id"].startswith("FMT-H") else 1, x["original_id"]),
    )
    if {x["original_id"] for x in ordered} != {
        f"FMT-{kind}{i:02d}" for kind in ("H", "F") for i in range(1, 11)
    }:
        raise ValueError("fixed20_rows_incomplete")
    if sum(x["evaluation_type"] == "document_hierarchy" for x in ordered) != 10:
        raise ValueError("fixed20_type_distribution")
    for item in ordered:
        item["author_claims_original_pdf_checked"] = author_claim
    return DiagnosticSet("FMT-20", expected_sha256, tuple(ordered))


def evidence_component(citations, expected):
    """Undefined mismatch/multiple-evidence aggregation stays unresolved."""
    if len(expected) != 1 or len(citations) != 1:
        return None
    doc, page = expected[0]
    if (doc, page) in citations:
        return 1.0
    if any(d == doc for d, _ in citations):
        return 0.5
    return None


def diagnostic_score(
    *, fact_score, source_format_score, evidence_score, enhanced: FormatResult, status="answered"
):
    for v in (fact_score, source_format_score, evidence_score):
        if v is not None and (
            type(v) not in (float, int) or not math.isfinite(v) or not 0 <= v <= 1
        ):
            raise ValueError("invalid_component")
    unresolved = (
        any(v is None for v in (fact_score, source_format_score, evidence_score))
        or status != "answered"
    )
    value = (
        None
        if unresolved
        else 100 * (0.5 * fact_score + 0.2 * source_format_score + 0.3 * evidence_score)
    )
    return {
        "diagnostic_score": value,
        "policy": "FMT20_ONLY_NOT_OFFICIAL",
        "status": "REVIEW_REQUIRED" if unresolved else "PROVISIONAL_DIAGNOSTIC",
        "fact_component": fact_score,
        "source_format_component": source_format_score,
        "evidence_component": evidence_score,
        "enhanced_format": enhanced.ok,
        "enhanced_changes_original_score": False,
    }


def fact_coverage(answer, key_facts):
    """Mechanical approximation only, never final semantic Gold scoring."""
    from .grading import _NEG, _norm

    if any(word in answer for word in _NEG):
        return {"score": None, "status": "NEGATION_SEMANTICS_REVIEW_REQUIRED"}
    normalized = _norm(answer)
    if not key_facts:
        return {"score": None, "status": "REVIEW_REQUIRED"}

    def found(f):
        f = _norm(f)
        if not f:
            return False
        start = r"(?<![0-9a-z])" if re.match(r"[0-9a-z]", f[0]) else ""
        end = r"(?![0-9a-z])" if re.match(r"[0-9a-z]", f[-1]) else ""
        return bool(re.search(start + re.escape(f) + end, normalized))

    matches = [found(f) for f in key_facts]
    return {
        "score": sum(matches) / len(matches),
        "matches": matches,
        "status": "HEURISTIC_REVIEW_REQUIRED",
    }
