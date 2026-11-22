"""Offline character diagnostics. Reads Chunk/PDF inputs; writes only a new report.

Candidates are never extraction-error verdicts. CONFIRMED requires an explicit source review
bound to the input hashes. Whitespace-only differences are ignored for comparison.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path

import pymupdf

from brag.config import load_config
from brag.io import read_jsonl
from brag.models import extract_models
from brag.schemas import Chunk

_QUANTITY = re.compile(
    r"(?<![\w.])(?P<number>\d+(?:\s*[.,]\s*\d+)?)\s*"
    r"(?P<unit>g\s*/\s*m[²2]|mm|cm|kg|MB|GB|dpi|dB|kWh|kW|W|MHz|GHz|°\s*C|℃|%)"
    r"(?![A-Za-z])"
)
_UNUSUAL_SCRIPT = re.compile(r"[\u3400-\u4dbf\ua000-\ua4cf]")
_JAMO = re.compile(r"[\u1100-\u11ff\u3130-\u318f]{2,}")
_STATUSES = {"CONFIRMED", "SUSPECTED", "UNVERIFIED"}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def compact(text: str) -> str:
    """Comparison key only. Never used to rewrite a Chunk or PDF."""
    return "".join(text.split())


@dataclass(frozen=True)
class Policy:
    min_page_characters: int
    evidence_characters: int
    unusual_script_min_characters: int
    compare_page_omissions: bool

    @classmethod
    def from_config(cls, config: dict) -> Policy:
        values = config["text_quality"]
        for key in ("min_page_characters", "evidence_characters", "unusual_script_min_characters"):
            if type(values[key]) is not int or values[key] < 1:
                raise ValueError(f"text_quality.{key} must be a positive integer")
        if type(values["compare_page_omissions"]) is not bool:
            raise ValueError("text_quality.compare_page_omissions must be boolean")
        return cls(**{key: values[key] for key in cls.__dataclass_fields__})


@dataclass
class Finding:
    finding_id: str
    status: str
    chunk_id: str
    document_id: str
    pdf_page: int
    problem_type: str
    evidence: str
    source_evidence: str
    review_action: str
    reviewer: str = ""
    review_note: str = ""


def excerpt(text: str, offset: int, policy: Policy) -> str:
    return text[max(0, offset) : max(0, offset) + policy.evidence_characters]


def finding(
    chunk: Chunk,
    page: int,
    kind: str,
    evidence: str,
    action: str,
    source: str = "",
    status: str = "SUSPECTED",
) -> Finding:
    identity = json.dumps([chunk.chunk_id, page, kind, evidence], ensure_ascii=True)
    return Finding(
        hashlib.sha256(identity.encode()).hexdigest(),
        status,
        chunk.chunk_id,
        chunk.document_id,
        page,
        kind,
        evidence,
        source,
        action,
    )


def suspicious_characters(text: str):
    for index, char in enumerate(text):
        category = unicodedata.category(char)
        if char == "\ufffd":
            yield index, "replacement_character"
        elif category == "Cc" and char not in "\n\r\t":
            yield index, "control_character"
        elif category in {"Cf", "Co", "Cs", "Cn"}:
            yield index, "unusual_unicode"


def inspect_text(chunk: Chunk, policy: Policy) -> list[Finding]:
    out = []
    for index, kind in suspicious_characters(chunk.text):
        char = chunk.text[index]
        evidence = f"U+{ord(char):04X} " + excerpt(chunk.text, index, policy)
        out.append(
            finding(
                chunk,
                chunk.page_start,
                kind,
                evidence,
                "Render the source location; a Unicode category alone does not prove corruption.",
            )
        )
        # Reuse the shared model extractor on both sides of a suspect codepoint.
        # This is diagnostic only, and never repairs or emits a corrected model.
        line_start = chunk.text.rfind("\n", 0, index) + 1
        line_end = chunk.text.find("\n", index)
        line_end = len(chunk.text) if line_end < 0 else line_end
        line = chunk.text[line_start:line_end]
        relative = index - line_start
        before = {m.code for m in extract_models(line) if m.code}
        after = {m.code for m in extract_models(line[:relative] + line[relative + 1 :]) if m.code}
        if after - before:
            out.append(
                finding(
                    chunk,
                    chunk.page_start,
                    "model_interrupted",
                    evidence,
                    "Compare the model spelling with the PDF; do not change model tagging.",
                )
            )
    rare = list(_UNUSUAL_SCRIPT.finditer(chunk.text))
    if len(rare) >= policy.unusual_script_min_characters:
        out.append(
            finding(
                chunk,
                chunk.page_start,
                "unusual_script_cluster",
                excerpt(chunk.text, rare[0].start(), policy),
                "Render diagram/screenshot labels. Legitimate CJK/Yi text remains a possible explanation.",
            )
        )
    for match in _JAMO.finditer(chunk.text):
        out.append(
            finding(
                chunk,
                chunk.page_start,
                "hangul_jamo_sequence",
                excerpt(chunk.text, match.start(), policy),
                "Compare with the PDF; initials and decomposed Hangul can be intentional.",
            )
        )
    return out


def quantities(text: str) -> dict[tuple[str, str], list[str]]:
    values: dict[tuple[str, str], list[str]] = {}
    for match in _QUANTITY.finditer(text):
        number = compact(match["number"])
        unit = compact(match["unit"])
        values.setdefault((number, unit), []).append(match.group(0))
    return values


def compare_quantities(
    chunk: Chunk,
    source: str,
    policy: Policy,
    whole_page: bool,
) -> list[Finding]:
    actual, original = quantities(chunk.text), quantities(source)
    out = []
    for key in actual.keys() - original.keys():
        value = actual[key][0]
        out.append(
            finding(
                chunk,
                chunk.page_start,
                "quantity_not_in_pdf_text",
                value,
                "Inspect number, decimal separator and unit in the rendered PDF. Extractors can share errors.",
                source=excerpt(source, 0, policy),
            )
        )
    if whole_page and policy.compare_page_omissions:
        for key in original.keys() - actual.keys():
            out.append(
                finding(
                    chunk,
                    chunk.page_start,
                    "pdf_quantity_missing_from_chunk",
                    "",
                    "Inspect for a missing number/unit. Only enabled for declared whole-page input.",
                    source=original[key][0],
                )
            )
    return out


def apply_reviews(report: dict, path: Path) -> None:
    """Explicit source reviews must identify these exact inputs and existing findings."""
    reviews = json.loads(path.read_text(encoding="utf-8"))
    if reviews["input_hashes"] != report["input_hashes"]:
        raise ValueError("Review hashes do not match current inputs")
    by_id = {item["finding_id"]: item for item in report["findings"]}
    seen = set()
    for review in reviews["reviews"]:
        key = review["finding_id"]
        if key in seen or key not in by_id:
            raise ValueError("Duplicate or unknown reviewed finding_id")
        seen.add(key)
        if (
            review["status"] not in _STATUSES
            or not review["reviewer"].strip()
            or not review["note"].strip()
        ):
            raise ValueError("Review needs a valid status, reviewer and source-comparison note")
        item = by_id[key]
        item.update(
            status=review["status"], reviewer=review["reviewer"], review_note=review["note"]
        )


def audit(
    chunks_path: Path,
    manifest_path: Path,
    raw_dir: Path,
    policy: Policy,
    reviews: Path | None = None,
) -> dict:
    chunks = [Chunk.model_validate(row) for row in read_jsonl(chunks_path)]
    if not chunks or len({c.chunk_id for c in chunks}) != len(chunks):
        raise ValueError("Chunks must be non-empty with unique chunk_id values")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    documents = {d["document_id"]: d for d in manifest["documents"]}
    inputs = [chunks_path.resolve(), manifest_path.resolve()]
    paths = {}
    for doc_id, spec in documents.items():
        path = (raw_dir / spec["file_name"]).resolve()
        if not path.is_relative_to(raw_dir.resolve()):
            raise ValueError("PDF filename escapes raw_dir")
        paths[doc_id] = path
        if path.is_file():
            inputs.append(path)
    hashes = {str(p): sha256(p) for p in inputs}
    findings = []
    cover = Counter((c.document_id, p) for c in chunks for p in range(c.page_start, c.page_end + 1))
    with ExitStack() as stack:
        pdfs = {}
        reasons = {}
        for doc_id, path in paths.items():
            if not path.is_file():
                reasons[doc_id] = "Source PDF missing"
                continue
            if hashes[str(path)] != documents[doc_id]["sha256"]:
                reasons[doc_id] = "Source PDF hash differs from manifest"
                continue
            try:
                pdfs[doc_id] = stack.enter_context(pymupdf.open(path))
                if len(pdfs[doc_id]) != documents[doc_id]["pages"]:
                    reasons[doc_id] = "Source PDF page count differs from manifest"
            except (OSError, RuntimeError) as error:
                reasons[doc_id] = f"Cannot open source PDF: {type(error).__name__}"
        cache = {}
        for chunk in chunks:
            findings.extend(inspect_text(chunk, policy))
            if chunk.document_id not in pdfs or chunk.document_id in reasons:
                findings.append(
                    finding(
                        chunk,
                        chunk.page_start,
                        "source_unavailable",
                        "",
                        reasons.get(chunk.document_id, "Document not registered"),
                        status="UNVERIFIED",
                    )
                )
                continue
            pdf = pdfs[chunk.document_id]
            if chunk.page_end > len(pdf):
                findings.append(
                    finding(
                        chunk,
                        chunk.page_start,
                        "source_page_unavailable",
                        "",
                        "Check page range against the source PDF.",
                        status="UNVERIFIED",
                    )
                )
                continue
            texts = []
            for page in range(chunk.page_start, chunk.page_end + 1):
                key = (chunk.document_id, page)
                if key not in cache:
                    try:
                        cache[key] = pdf[page - 1].get_text("text")
                    except (RuntimeError, ValueError):
                        cache[key] = None
                text = cache[key]
                if text is None:
                    findings.append(
                        finding(
                            chunk,
                            page,
                            "source_extraction_failed",
                            "",
                            "Render the page manually; extraction failed.",
                            status="UNVERIFIED",
                        )
                    )
                    continue
                texts.append(text)
                if len(compact(text)) < policy.min_page_characters:
                    findings.append(
                        finding(
                            chunk,
                            page,
                            "low_source_text",
                            excerpt(text, 0, policy),
                            "Inspect the rendering. Sparse navigation/back covers are not necessarily defects.",
                            status="UNVERIFIED",
                        )
                    )
                for index, kind in suspicious_characters(text):
                    if kind == "control_character":
                        findings.append(
                            finding(
                                chunk,
                                page,
                                "source_control_glyph",
                                f"U+{ord(text[index]):04X} at offset {index}",
                                "Inspect the original symbol; existing clean_text removes this codepoint.",
                                status="UNVERIFIED",
                            )
                        )
            if len(texts) == chunk.page_end - chunk.page_start + 1:
                whole_page = (
                    chunk.page_start == chunk.page_end
                    and cover[(chunk.document_id, chunk.page_start)] == 1
                )
                findings.extend(compare_quantities(chunk, "\n".join(texts), policy, whole_page))
    if any(sha256(p) != digest for p, digest in ((Path(k), v) for k, v in hashes.items())):
        raise ValueError("Input changed during audit; no report should be trusted")
    report = {
        "scope": "Offline diagnostics, not automatic correction or an M7 completion claim",
        "chunk_count": len(chunks),
        "input_hashes": hashes,
        "policy": asdict(policy),
        "findings": [asdict(item) for item in findings],
        "limitations": [
            "PDF text extraction is not visual ground truth; shared glyph errors can remain invisible.",
            "SUSPECTED means a review candidate, not an error verdict.",
            "UNVERIFIED includes legitimate sparse pages; no OCR or external API is used.",
            "Numeric comparison checks observed value/unit pairs, not semantic table rows or all omissions.",
            "Model recognition uses brag.models.extract_models; no model tagging is changed.",
        ],
    }
    if reviews:
        apply_reviews(report, reviews)
    report["summary"] = {
        "finding_count": len(report["findings"]),
        "affected_chunks": len({x["chunk_id"] for x in report["findings"]}),
        "by_status": dict(Counter(x["status"] for x in report["findings"])),
        "by_type": dict(Counter(x["problem_type"] for x in report["findings"])),
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chunks", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--raw-dir", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--format", choices=["json", "csv"], default="json")
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.output.exists():
            raise ValueError("Output already exists; choose a new report filename")
        policy = Policy.from_config(load_config(args.config))
        report = audit(args.chunks, args.manifest, args.raw_dir, policy, args.reviews)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8", newline="") as stream:
            if args.format == "json":
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            else:
                fields = list(Finding.__dataclass_fields__)
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(report["findings"])
        print(
            json.dumps(
                {"chunk_count": report["chunk_count"], **report["summary"]}, ensure_ascii=True
            )
        )
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"Diagnostic input/output error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
