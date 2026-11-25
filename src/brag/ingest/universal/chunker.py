"""문서 구조에 맞는 청킹. 같은 입력·정책이면 청크 ID·콘텐츠 SHA 가 항상 같다(시각·run_id 미사용).

전략(파서가 알려준 실제 구조 `format_used` 기준)
- txt: `paragraph_merge` — 문단을 목표 글자 수까지 병합, 큰 문단은 창(window)으로 분할(선언된 overlap)
- markdown: `section` — 제목 경로가 바뀌면 새 청크, 코드·표·frontmatter 는 쪼개지 않음, 선택적 Parent-Child
- csv: `row_group` — 행 묶음마다 **헤더 반복**(원문 커버리지에 포함하지 않는 context_header)

토큰 수는 글자 수 기반 **추정값**이다(`measured=False`). 실제 토큰은 API usage 로만 확인할 수 있다.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from brag.ingest.universal.models import Block, Locator, ParsedDocument, Span, UChunk

ATOMIC_KINDS = frozenset({"code", "table", "frontmatter", "table_row", "heading"})
ESTIMATE_METHOD = "char_estimate_v1"  # ASCII 4자 ≈ 1토큰, 그 외 1.5자 ≈ 1토큰 (가정, 실측 아님)


@dataclass(frozen=True)
class ChunkPolicy:
    target_chars: int = 1000
    max_chars: int = 1500
    overlap_chars: int = 100
    parent_child: bool = False
    parent_max_chars: int = 8000
    pdf_strategy: str = "section"  # page | section | table_row | parent_child (PDF 전용)

    def __post_init__(self) -> None:
        if self.pdf_strategy not in ("page", "section", "table_row", "parent_child"):
            raise ValueError("pdf_strategy 는 page|section|table_row|parent_child")
        if not (0 < self.target_chars <= self.max_chars):
            raise ValueError("0 < target_chars <= max_chars 이어야 함")
        if self.overlap_chars < 0:
            raise ValueError("overlap_chars >= 0 이어야 함")


def estimate_tokens(text: str) -> dict[str, object]:
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    other = len(text) - ascii_chars
    return {
        "value": math.ceil(ascii_chars / 4 + other / 1.5),
        "method": ESTIMATE_METHOD,
        "measured": False,
    }


@dataclass
class _Piece:
    block: Block
    start: int
    end: int
    overlap: int = 0
    partial: bool = False

    @property
    def text(self) -> str:
        return self.block.text[self.start : self.end]


def split_windows(text: str, size: int, overlap: int) -> list[tuple[int, int, int]]:
    """(시작, 끝, 앞 창과 겹친 길이). 공백에서 끊고, 겹침은 정확히 계산해 선언한다."""
    overlap = min(overlap, size // 4)
    out: list[tuple[int, int, int]] = []
    pos, prev_end, n = 0, None, len(text)
    while pos < n:
        end = min(pos + size, n)
        if end < n:
            cut = max(text.rfind(" ", pos + size // 2, end), text.rfind("\n", pos + size // 2, end))
            if cut > pos:
                end = cut
        if not text[pos:end].strip():
            break
        out.append((pos, end, 0 if prev_end is None else max(prev_end - pos, 0)))
        if end >= n:
            break
        prev_end = end
        nxt = end - overlap
        pos = nxt if nxt > pos else end
    return out


def _chunk_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def serialize_segments(
    segments: list[str], *, row_group: bool = False, context_header: str | None = None
) -> str:
    """Row serialization is independent of whether a header was detected."""
    body = ("\n" if row_group else "\n\n").join(segments)
    return context_header + "\n" + body if context_header is not None else body


def _merge_locators(blocks: list[Block], kind: str) -> Locator:
    first, last = blocks[0].locator, blocks[-1].locator
    path = first.heading_path
    if kind == "row_range":
        return Locator(
            "row_range",
            first.line_start,
            last.line_end,
            row_start=first.row_start,
            row_end=last.row_end,
            header_row=first.header_row,
        )
    return Locator("line_range", first.line_start, last.line_end, heading_path=path)


def _finalize(
    doc_id: str,
    strategy: str,
    seq: int,
    role: str,
    parent_uid: str | None,
    pieces: list[_Piece],
    *,
    csv: bool = False,
    header: str | None = None,
    extra_flags: list[str] | None = None,
) -> UChunk:
    segs = [p.text for p in pieces]
    text = serialize_segments(segs, row_group=csv, context_header=header if csv else None)
    blocks: list[Block] = []
    for p in pieces:
        if not blocks or blocks[-1].block_id != p.block.block_id:
            blocks.append(p.block)
    loc = _merge_locators(blocks, "row_range" if csv else "line_range")
    a, b = (loc.row_start, loc.row_end) if csv else (loc.line_start, loc.line_end)
    flags = list(extra_flags or [])
    if any(p.partial for p in pieces):
        flags.append("split_piece")
    if any(p.overlap for p in pieces):
        flags.append("overlap")
    uid = f"{doc_id}:{'r' if csv else 'l'}{a}-{b}:{seq:04d}"
    return UChunk(
        chunk_uid=uid,
        doc_id=doc_id,
        strategy=strategy,
        role=role,
        parent_uid=parent_uid,
        text=text,
        spans=[Span(p.block.block_id, p.start, p.end, p.overlap) for p in pieces],
        locators=[loc],
        heading_path=blocks[0].heading_path,
        char_count=len(text),
        est_tokens=estimate_tokens(text),
        content_sha256=_chunk_hash(text),
        flags=sorted(set(flags)),
        context_header=header if csv else None,
    )


def _pieces(blocks: list[Block], policy: ChunkPolicy) -> list[_Piece]:
    out: list[_Piece] = []
    for b in blocks:
        n = len(b.text)
        if b.kind in ATOMIC_KINDS or n <= policy.max_chars:
            out.append(_Piece(b, 0, n))
            continue
        for s, e, ov in split_windows(b.text, policy.target_chars, policy.overlap_chars):
            out.append(_Piece(b, s, e, ov, partial=True))
    return out


def _pack(pieces: list[_Piece], policy: ChunkPolicy, by_section: bool) -> list[list[_Piece]]:
    drafts: list[list[_Piece]] = []
    cur: list[_Piece] = []
    cur_len = 0
    for p in pieces:
        n = len(p.text)
        new_section = by_section and cur and cur[0].block.heading_path != p.block.heading_path
        too_big = cur and cur_len + 2 + n > policy.target_chars
        if cur and (new_section or too_big):
            drafts.append(cur)
            cur, cur_len = [], 0
        cur.append(p)
        cur_len = n if len(cur) == 1 else cur_len + 2 + n
        if n > policy.target_chars:  # 큰 단위는 이웃과 합치지 않는다
            drafts.append(cur)
            cur, cur_len = [], 0
    if cur:
        drafts.append(cur)
    return drafts


def _chunk_text_format(doc_id: str, parsed: ParsedDocument, policy: ChunkPolicy) -> list[UChunk]:
    markdown = parsed.format_used == "markdown"
    strategy = "section" if markdown else "paragraph_merge"
    pieces = _pieces(parsed.blocks, policy)
    drafts = _pack(pieces, policy, by_section=markdown)
    chunks: list[UChunk] = []
    seq = 0

    def oversize_flags(d: list[_Piece]) -> list[str]:
        return ["oversize"] if sum(len(p.text) for p in d) > policy.max_chars else []

    if markdown and policy.parent_child:
        i = 0
        while i < len(drafts):
            path = drafts[i][0].block.heading_path
            j = i
            while j < len(drafts) and drafts[j][0].block.heading_path == path:
                j += 1
            group = drafts[i:j]
            section_blocks: list[Block] = []
            for d in group:
                for p in d:
                    if not section_blocks or section_blocks[-1].block_id != p.block.block_id:
                        section_blocks.append(p.block)
            whole = [_Piece(b, 0, len(b.text)) for b in section_blocks]
            parent_len = sum(len(p.text) for p in whole) + 2 * (len(whole) - 1)
            if len(group) >= 2 and parent_len <= policy.parent_max_chars:
                seq += 1
                parent = _finalize(doc_id, strategy, seq, "parent", None, whole)
                chunks.append(parent)
                for d in group:
                    seq += 1
                    chunks.append(
                        _finalize(
                            doc_id,
                            strategy,
                            seq,
                            "child",
                            parent.chunk_uid,
                            d,
                            extra_flags=oversize_flags(d),
                        )
                    )
            else:
                for d in group:
                    seq += 1
                    chunks.append(
                        _finalize(
                            doc_id,
                            strategy,
                            seq,
                            "standalone",
                            None,
                            d,
                            extra_flags=oversize_flags(d),
                        )
                    )
            i = j
        return chunks

    for d in drafts:
        seq += 1
        chunks.append(
            _finalize(doc_id, strategy, seq, "standalone", None, d, extra_flags=oversize_flags(d))
        )
    return chunks


def _chunk_csv(doc_id: str, parsed: ParsedDocument, policy: ChunkPolicy) -> list[UChunk]:
    header_block = next((b for b in parsed.blocks if b.kind == "header"), None)
    header = header_block.text if header_block else None
    rows = [b for b in parsed.blocks if b.kind != "header"]
    base = len(header) + 1 if header is not None else 0
    chunks: list[UChunk] = []
    cur: list[_Piece] = []
    cur_len = base

    def flush() -> None:
        nonlocal cur, cur_len
        if cur:
            flags = [] if header is not None else ["no_header"]
            if header is not None:
                flags.append("header_repeated")
            if base + sum(len(p.text) + 1 for p in cur) - 1 > policy.max_chars:
                flags.append("oversize")
            chunks.append(
                _finalize(
                    doc_id,
                    "row_group",
                    len(chunks) + 1,
                    "standalone",
                    None,
                    cur,
                    csv=True,
                    header=header,
                    extra_flags=flags,
                )
            )
        cur, cur_len = [], base

    for b in rows:
        n = len(b.text) + 1
        if cur and cur_len + n > policy.target_chars:
            flush()
        cur.append(_Piece(b, 0, len(b.text)))
        cur_len += n
    flush()
    return chunks


def chunk_document(doc_id: str, parsed: ParsedDocument, policy: ChunkPolicy) -> list[UChunk]:
    if parsed.format_used == "pdf":
        from brag.ingest.universal.pdf_chunker import chunk_pdf

        return chunk_pdf(doc_id, parsed, policy)
    if parsed.format_used == "csv":
        return _chunk_csv(doc_id, parsed, policy)
    return _chunk_text_format(doc_id, parsed, policy)
