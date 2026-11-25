"""PDF 청킹 전략 4종(같은 추출 결과 위에서 선택·비교 가능). 모든 청크는 PDF 1-based 쪽 위치를 갖는다.

- `page`: 쪽마다 청크 1개(운영 v0 와 같은 단위, 분할하지 않음). 비교 기준선.
- `section`(기본): 제목 경로(목차 기반)가 바뀌면 새 청크, 문단은 목표 글자 수까지 병합, 표는 쪼개지 않음.
  청크는 쪽을 넘지 않는다(근거 쪽이 흐려지지 않게). 쪽 끝에 홀로 남은 **제목**만 다음 쪽의 본문과 묶는다.
- `table_row`: `section` + 표를 행 묶음으로 나누되 **표 제목·헤더를 매 청크에 반복**(원문 커버리지에는 포함하지 않는 context).
- `parent_child`: 부모 = 쪽 전체 본문, 자식 = `section` 청크(부모 쪽 참조 `parent_uid`). 부모는 커버리지·중복 계산에서 제외.

값을 만들어 내지 않는다: 표 셀은 추출된 그대로, 헤더는 근거가 있을 때만(`decide_header`), 표 제목은 바로 앞 문단이
"표 N / Table N" 형식일 때만 쓴다.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brag.ingest.universal.chunker import (
    ChunkPolicy,
    _chunk_hash,
    _pack,
    _Piece,
    _pieces,
    estimate_tokens,
)
from brag.ingest.universal.models import Block, Locator, ParsedDocument, Span, UChunk

PDF_STRATEGIES = ("page", "section", "table_row", "parent_child")


@dataclass
class _Draft:
    pieces: list[_Piece]
    context: str | None = None
    flags: list[str] = field(default_factory=list)


def blocks_for_validation(
    parsed: ParsedDocument, policy: ChunkPolicy
) -> tuple[list[Block], set[str]]:
    """전략별로 커버리지를 검사할 블록과, 커버리지에서 빼는 종류."""
    page_blocks: list[Block] = parsed.meta.get("page_blocks", [])
    if policy.pdf_strategy == "page":
        return page_blocks, {"header"}
    if policy.pdf_strategy == "parent_child":
        return [*parsed.blocks, *page_blocks], {"header", "page"}
    return list(parsed.blocks), {"header"}


def _page(b: Block) -> int:
    return int(b.locator.page_start or 0)


def _build(
    doc_id: str,
    strategy: str,
    seq: int,
    role: str,
    parent_uid: str | None,
    draft: _Draft,
    policy: ChunkPolicy,
    carried: set[str],
) -> UChunk:
    segs = [p.text for p in draft.pieces]
    if draft.context is not None:
        text = draft.context + "\n" + "\n".join(segs)
    else:
        text = "\n\n".join(segs)
    blocks: list[Block] = []
    for p in draft.pieces:
        if not blocks or blocks[-1].block_id != p.block.block_id:
            blocks.append(p.block)
    pages = [_page(b) for b in blocks]
    ps, pe = min(pages), max(pages)
    boxes = [b.locator.bbox for b in blocks]
    bbox = None
    if ps == pe and all(boxes):
        bbox = (
            min(b[0] for b in boxes),  # type: ignore[index]
            min(b[1] for b in boxes),  # type: ignore[index]
            max(b[2] for b in boxes),  # type: ignore[index]
            max(b[3] for b in boxes),  # type: ignore[index]
        )
    flags = list(draft.flags)
    if any(p.partial for p in draft.pieces):
        flags.append("split_piece")
    if any(p.overlap for p in draft.pieces):
        flags.append("overlap")
    if len(text) > policy.max_chars:
        flags.append("oversize")
    if any(b.block_id in carried for b in blocks):
        flags.append("heading_carried")
    if any(b.kind == "table" for b in blocks):
        flags.append("table")
    for b in blocks:
        status = b.attrs.get("page_status")
        if status == "RECOVERED":
            flags.append("recovered_page")
        elif status == "DEGRADED":
            flags.append("degraded_page")
    uid = f"{doc_id}:pg{ps:04d}:{seq:04d}"
    return UChunk(
        chunk_uid=uid,
        doc_id=doc_id,
        strategy=strategy,
        role=role,
        parent_uid=parent_uid,
        text=text,
        spans=[Span(p.block.block_id, p.start, p.end, p.overlap) for p in draft.pieces],
        locators=[
            Locator(
                "pdf_page",
                0,
                0,
                page_start=ps,
                page_end=pe,
                bbox=bbox,
                heading_path=blocks[0].heading_path,
            )
        ],
        heading_path=blocks[0].heading_path,
        char_count=len(text),
        est_tokens=estimate_tokens(text),
        content_sha256=_chunk_hash(text),
        flags=sorted(set(flags)),
        context_header=draft.context,
    )


def _table_groups(block: Block, policy: ChunkPolicy) -> list[_Draft]:
    """표를 행 묶음으로 나눈다. 첫 묶음은 헤더 포함(원문 구간), 이후 묶음은 헤더·표 제목을 context 로 반복."""
    attrs = block.attrs
    header = attrs.get("header")
    ranges: list[tuple[int, int]] = attrs["row_ranges"]
    parts = [x for x in (attrs.get("title"), header) if x]
    context = "\n".join(parts) if parts else None
    base = len(context) + 1 if context else 0
    drafts: list[_Draft] = []
    start_i = 0
    while start_i < len(ranges):
        end_i = start_i
        size = base + (ranges[start_i][1] - ranges[start_i][0])
        while (
            end_i + 1 < len(ranges)
            and size + 1 + (ranges[end_i + 1][1] - ranges[end_i + 1][0]) <= policy.target_chars
        ):
            end_i += 1
            size += 1 + (ranges[end_i][1] - ranges[end_i][0])
        first = start_i == 0
        a = 0 if first else ranges[start_i][0]  # 첫 묶음은 헤더 줄까지 원문 구간에 포함
        piece = _Piece(block, a, ranges[end_i][1])
        flags = ["table_row_group"]
        if context:
            flags.append("header_repeated")
        else:
            flags.append("no_header")
        drafts.append(_Draft([piece], None if first else context, flags))
        start_i = end_i + 1
    return drafts


def _section_drafts(
    parsed: ParsedDocument, policy: ChunkPolicy, table_rows: bool, carry_headings: bool = True
) -> tuple[list[_Draft], set[str]]:
    by_page: dict[int, list[Block]] = {}
    for b in parsed.blocks:
        by_page.setdefault(_page(b), []).append(b)
    page_numbers = sorted(by_page)
    drafts: list[_Draft] = []
    carried_ids: set[str] = set()
    carry: _Piece | None = None
    for idx, page in enumerate(page_numbers):
        pieces = _pieces(by_page[page], policy)
        if carry is not None:
            pieces = [carry, *pieces]
            carried_ids.add(carry.block.block_id)
            carry = None
        page_drafts: list[_Draft] = []
        run: list[_Piece] = []

        def flush(run: list[_Piece] = run, out: list[_Draft] = page_drafts) -> None:
            if run:
                out.extend(_Draft(d) for d in _pack(list(run), policy, by_section=True))
                run.clear()

        for piece in pieces:
            if table_rows and piece.block.kind == "table":
                flush()
                page_drafts.extend(_table_groups(piece.block, policy))
            else:
                run.append(piece)
        flush()
        last = page_drafts[-1] if page_drafts else None
        if (
            carry_headings
            and last is not None
            and idx + 1 < len(page_numbers)
            and last.context is None
            and last.pieces[-1].block.kind == "heading"
        ):
            carry = last.pieces.pop()  # 쪽 끝에 홀로 남은 제목은 다음 쪽 본문과 묶는다
            if not last.pieces:
                page_drafts.pop()
        drafts.extend(page_drafts)
    if carry is not None:
        drafts.append(_Draft([carry]))
    return drafts, carried_ids


def chunk_pdf(doc_id: str, parsed: ParsedDocument, policy: ChunkPolicy) -> list[UChunk]:
    strategy = policy.pdf_strategy
    if strategy not in PDF_STRATEGIES:
        raise ValueError(f"알 수 없는 PDF 전략: {strategy}")
    page_blocks: list[Block] = parsed.meta.get("page_blocks", [])
    chunks: list[UChunk] = []
    page_sequences: dict[int, int] = {}

    def next_seq(draft: _Draft) -> int:
        page = min(_page(p.block) for p in draft.pieces)
        page_sequences[page] = page_sequences.get(page, 0) + 1
        return page_sequences[page]

    def page_draft(b: Block) -> _Draft:
        return _Draft([_Piece(b, 0, len(b.text))])

    if strategy == "page":
        for b in page_blocks:
            chunks.append(
                _build(
                    doc_id,
                    "page",
                    next_seq(page_draft(b)),
                    "standalone",
                    None,
                    page_draft(b),
                    policy,
                    set(),
                )
            )
        return chunks

    drafts, carried = _section_drafts(
        parsed,
        policy,
        table_rows=strategy == "table_row",
        carry_headings=strategy != "parent_child",
    )
    if strategy in ("section", "table_row"):
        for d in drafts:
            chunks.append(
                _build(doc_id, strategy, next_seq(d), "standalone", None, d, policy, carried)
            )
        return chunks

    # parent_child: 쪽 전체 본문을 부모로, section 청크를 자식으로
    by_first_page: dict[int, list[_Draft]] = {}
    for d in drafts:
        by_first_page.setdefault(min(_page(p.block) for p in d.pieces), []).append(d)
    for b in page_blocks:
        kids = by_first_page.get(_page(b), [])
        if not kids:
            continue
        parent = _build(
            doc_id,
            "parent_child",
            next_seq(page_draft(b)),
            "parent",
            None,
            page_draft(b),
            policy,
            set(),
        )
        chunks.append(parent)
        for d in kids:
            chunks.append(
                _build(
                    doc_id,
                    "parent_child",
                    next_seq(d),
                    "child",
                    parent.chunk_uid,
                    d,
                    policy,
                    carried,
                )
            )
    return chunks
