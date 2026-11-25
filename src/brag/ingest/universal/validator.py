"""품질 검증. 로그·보고서에는 **개수만** 남기고 본문은 쓰지 않는다.

원문 커버리지·중복을 구분한다:
- 원문 누락: 내용 블록의 어떤 구간도 어느 청크(부모 제외)에도 없음 → error
- 의도적 중첩: 같은 블록을 나눈 창이 `Span.overlap_chars` 로 선언한 만큼 겹침 → 정상
- 부모-자식 중복: `role=parent` 는 커버리지·중복 계산에서 제외(자식의 합집합이 부모를 포함해야 함)
- 비의도적 중복: 선언 없이 같은 구간이 둘 이상의 청크에 있음 → error
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict

from brag.ingest.universal.chunker import serialize_segments
from brag.ingest.universal.models import Block, Problem, UChunk

PII_PATTERNS = {
    "email": re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+"),
    "kr_phone": re.compile(r"\b01[016789][- ]?\d{3,4}[- ]?\d{4}\b"),
    "kr_rrn": re.compile(r"\b\d{6}-[1-4]\d{6}\b"),
}
SECRET_PATTERNS = {
    "openai_key": re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    "aws_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "assignment": re.compile(
        r"(?i)\b(?:api[_-]?key|passwd|password|secret|token)\b\s*[=:]\s*\S{6,}"
    ),
    "private_key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore (?:all |any )?(?:previous|prior|above) (?:instructions|prompts?)"),
    re.compile(r"(?i)disregard (?:the )?(?:system|previous) (?:prompt|instructions)"),
    re.compile(r"이전\s*(?:의\s*)?(?:모든\s*)?(?:지시|명령|지침)[을를]?\s*(?:모두\s*)?무시"),
]
MAX_LOSS_RATIO = 0.02
REPLACEMENT_ERROR_RATIO = 0.01


def scan_flags(text: str) -> dict[str, int]:
    pii = sum(len(p.findall(text)) for p in PII_PATTERNS.values())
    secret = sum(len(p.findall(text)) for p in SECRET_PATTERNS.values())
    inj = sum(len(p.findall(text)) for p in INJECTION_PATTERNS)
    return {"pii_suspected": pii, "secret_suspected": secret, "suspicious_instruction": inj}


def content_blocks(blocks: list[Block]) -> list[Block]:
    return [b for b in blocks if b.kind != "header"]


def _line_cover(blocks: list[Block], line_count: int) -> tuple[Counter[int], list[Problem]]:
    cover: Counter[int] = Counter()
    problems: list[Problem] = []
    bad = 0
    for b in blocks:
        a, e = b.locator.line_start, b.locator.line_end
        if not (1 <= a <= e <= line_count):
            bad += 1
            continue
        for ln in range(a, e + 1):
            cover[ln] += 1
    if bad:
        problems.append(Problem("LOCATOR_INVALID", "error", "범위를 벗어난 위치", bad))
    return cover, problems


def quality_gate(text: str, blocks: list[Block]) -> list[Problem]:
    """파서 결과의 최소 품질: 빈 본문·추출 손실. error 가 있으면 Fallback 이 다음 파서를 시도한다."""
    lines = text.split("\n")
    nonblank = [i + 1 for i, line in enumerate(lines) if line.strip()]
    if not nonblank:
        return [Problem("EMPTY_BODY", "error", "원문에 내용이 없음")]
    if not content_blocks(blocks):
        return [Problem("EMPTY_BODY", "error", "원문은 있으나 추출된 블록이 없음")]
    cover, problems = _line_cover(blocks, len(lines))
    missing = sum(1 for ln in nonblank if cover[ln] == 0)
    if missing / len(nonblank) > MAX_LOSS_RATIO:
        problems.append(
            Problem(
                "EXTRACTION_LOSS",
                "error",
                f"원문 {missing}/{len(nonblank)}줄이 블록에 없음",
                missing,
            )
        )
    return problems


def validate_source(text: str, blocks: list[Block], effective_format: str) -> list[Problem]:
    lines = text.split("\n")
    problems = quality_gate(text, blocks)
    cover, loc = _line_cover(blocks, len(lines))
    problems += [p for p in loc if p.code not in {q.code for q in problems}]
    overlap = sum(1 for n in cover.values() if n > 1)
    if overlap:
        problems.append(Problem("BLOCK_OVERLAP", "error", "블록 줄 범위가 겹침", overlap))
    mismatch = 0
    for b in blocks:
        a, e = b.locator.line_start, b.locator.line_end
        if not (1 <= a <= e <= len(lines)):
            continue
        piece = "\n".join(lines[a - 1 : e])
        if effective_format == "csv":
            plain = piece.replace('"', "")
            if any(c.replace('"', "") not in plain for c in b.attrs.get("cells", []) if c):
                mismatch += 1
        elif b.text != piece:
            mismatch += 1
    if mismatch:
        problems.append(
            Problem("LOCATOR_MISMATCH", "error", "블록 본문이 원문 위치와 다름", mismatch)
        )
    repl = text.count("�")
    if repl:
        level = "error" if repl / max(len(text), 1) > REPLACEMENT_ERROR_RATIO else "warning"
        problems.append(Problem("REPLACEMENT_CHAR", level, "깨진 문자(U+FFFD)", repl))
    flags = scan_flags(text)
    names = {
        "pii_suspected": ("PII_SUSPECTED", "개인정보 의심 패턴"),
        "secret_suspected": ("SECRET_SUSPECTED", "비밀·인증정보 의심 패턴"),
        "suspicious_instruction": (
            "SUSPICIOUS_INSTRUCTION",
            "파일 안 지시문 의심(데이터로만 취급)",
        ),
    }
    for key, n in flags.items():
        if n:
            code, msg = names[key]
            problems.append(Problem(code, "warning", msg, n))
    return problems


def validate_chunks(
    blocks: list[Block],
    chunks: list[UChunk],
    max_chars: int,
    exclude_kinds: frozenset[str] | set[str] = frozenset({"header"}),
) -> list[Problem]:
    problems: list[Problem] = []
    by_id = {b.block_id: b for b in blocks}
    uids = Counter(c.chunk_uid for c in chunks)
    dup = sum(1 for n in uids.values() if n > 1)
    if dup:
        problems.append(Problem("DUPLICATE_CHUNK_ID", "error", "청크 ID 중복", dup))
    roles = {c.chunk_uid: c.role for c in chunks}
    bad_text = bad_span = bad_hash = empty = bad_parent = oversize = 0
    spans_by_block: dict[str, list[tuple[int, int, int, UChunk]]] = defaultdict(list)
    for c in chunks:
        if not c.text.strip():
            empty += 1
        if (
            c.char_count != len(c.text)
            or c.content_sha256 != hashlib.sha256(c.text.encode()).hexdigest()
        ):
            bad_hash += 1
        if c.char_count > max_chars:
            oversize += 1
        if c.role == "child" and roles.get(c.parent_uid or "") != "parent":
            bad_parent += 1
        segs: list[str] = []
        ok = True
        for s in c.spans:
            b = by_id.get(s.block_id)
            if b is None or not (0 <= s.char_start < s.char_end <= len(b.text)):
                ok = False
                continue
            segs.append(b.text[s.char_start : s.char_end])
            if c.role != "parent":
                spans_by_block[s.block_id].append((s.char_start, s.char_end, s.overlap_chars, c))
        if not ok:
            bad_span += 1
            continue
        expected = serialize_segments(
            segs, row_group=c.strategy == "row_group", context_header=c.context_header
        )
        if expected != c.text:
            bad_text += 1
    for code, n, msg in (
        ("CHUNK_EMPTY", empty, "빈 청크"),
        ("CHUNK_SPAN_INVALID", bad_span, "존재하지 않는 블록·범위를 가리키는 청크"),
        ("CHUNK_TEXT_MISMATCH", bad_text, "청크 본문이 원문 구간과 다름"),
        ("CHUNK_HASH_MISMATCH", bad_hash, "글자 수·콘텐츠 SHA 불일치"),
        ("CHUNK_PARENT_INVALID", bad_parent, "자식 청크의 부모가 없음"),
    ):
        if n:
            problems.append(Problem(code, "error", msg, n))
    if oversize:
        problems.append(
            Problem(
                "CHUNK_OVERSIZE",
                "warning",
                f"{max_chars}자 초과 청크(분할 불가 단위 포함)",
                oversize,
            )
        )

    missing = unintended = bad_overlap = 0
    for b in (b for b in blocks if b.kind not in exclude_kinds):
        spans = sorted(spans_by_block.get(b.block_id, []), key=lambda t: (t[0], t[1]))
        if not spans:
            missing += 1
            continue
        if b.text[: spans[0][0]].strip():
            missing += 1
        reach = spans[0][1]
        for start, end, overlap, _ in spans[1:]:
            if start > reach:
                if b.text[reach:start].strip():
                    missing += 1
            elif start < reach:
                shared = reach - start
                if overlap == 0:
                    unintended += 1  # 선언 없는 중복
                elif shared > overlap:
                    bad_overlap += 1  # 선언한 것보다 많이 겹침
            reach = max(reach, end)
        if b.text[reach:].strip():
            missing += 1
    if missing:
        problems.append(
            Problem("COVERAGE_MISSING", "error", "어느 청크에도 없는 원문 구간", missing)
        )
    if unintended:
        problems.append(
            Problem("UNINTENDED_DUPLICATE", "error", "선언 없이 겹치는 원문 구간", unintended)
        )
    if bad_overlap:
        problems.append(
            Problem("OVERLAP_EXCEEDS_DECLARED", "error", "선언보다 많이 겹침", bad_overlap)
        )
    return problems


def validation_status(problems: list[Problem]) -> str:
    if any(p.level == "error" for p in problems):
        return "FAIL"
    if any(p.code in ("PII_SUSPECTED", "SECRET_SUSPECTED") for p in problems):
        return "REVIEW_REQUIRED"
    return "WARN" if problems else "PASS"


def validate_pdf_source(parsed, page_count: int) -> list[Problem]:
    """PDF 추출 결과 검증: 쪽 번호·순서·위치·블록과 쪽 본문의 일치, 깨진 글자, 민감정보 의심(개수만 기록)."""
    from brag.ingest.universal.parsers.pdf import clean_text  # noqa: F401  (정제 규칙 동일성 보장용 import)

    problems: list[Problem] = []
    records = parsed.meta.get("pages", [])
    numbers = [r["page"] for r in records]
    if numbers != list(range(1, page_count + 1)):
        problems.append(Problem("PAGE_ORDER", "error", "쪽 번호가 1..N 순서가 아님"))
    bad_loc = out_of_order = empty = 0
    last_page = 0
    for b in parsed.blocks:
        ps, pe, box = b.locator.page_start, b.locator.page_end, b.locator.bbox
        if ps is None or pe is None or not (1 <= ps <= pe <= page_count):
            bad_loc += 1
        elif box is not None and (box[2] < box[0] or box[3] < box[1]):
            bad_loc += 1
        if ps is not None:
            if ps < last_page:
                out_of_order += 1
            last_page = max(last_page, ps)
        if not b.text.strip():
            empty += 1
    if bad_loc:
        problems.append(
            Problem("LOCATOR_INVALID", "error", "쪽 번호·bbox 가 유효하지 않음", bad_loc)
        )
    if out_of_order:
        problems.append(Problem("PAGE_ORDER", "error", "블록이 쪽 순서를 거스름", out_of_order))
    if empty:
        problems.append(Problem("BLOCK_EMPTY", "error", "빈 블록", empty))
    texts: dict[int, str] = parsed.meta.get("page_texts", {})
    norm = lambda t: " ".join(t.split())  # noqa: E731
    mismatch = 0
    for b in parsed.blocks:
        if b.kind in ("table", "page"):
            continue
        page_text = norm(texts.get(int(b.locator.page_start or 0), ""))
        if norm(b.text) not in page_text:
            mismatch += 1
    if mismatch:
        problems.append(
            Problem(
                "BLOCK_NOT_IN_PAGE_TEXT",
                "warning",
                "블록 본문이 쪽 전체 본문에서 발견되지 않음",
                mismatch,
            )
        )
    joined = "\n".join(texts.values())
    repl = joined.count("\ufffd")
    if repl:
        level = "error" if repl / max(len(joined), 1) > REPLACEMENT_ERROR_RATIO else "warning"
        problems.append(Problem("REPLACEMENT_CHAR", level, "깨진 문자(U+FFFD)", repl))
    names = {
        "pii_suspected": ("PII_SUSPECTED", "개인정보 의심 패턴"),
        "secret_suspected": ("SECRET_SUSPECTED", "비밀·인증정보 의심 패턴"),
        "suspicious_instruction": (
            "SUSPICIOUS_INSTRUCTION",
            "파일 안 지시문 의심(데이터로만 취급)",
        ),
    }
    for key, n in scan_flags(joined).items():
        if n:
            code, msg = names[key]
            problems.append(Problem(code, "warning", msg, n))
    return problems


def validate_batch_uids(chunks: list[UChunk]) -> None:
    """Fail before writing artifacts if distinct documents still collide."""
    if len(chunks) != len({c.chunk_uid for c in chunks}):
        raise ValueError("DUPLICATE_CHUNK_ID")
