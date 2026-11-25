"""PDF 청킹 전략 오프라인 비교(문자 수·추정 토큰·구조·정답 구간 포함). **임베딩·LLM·유료 API 호출 없음.**

- 토큰은 글자 기반 **추정**(`char_estimate_v1`, `measured=false`)이다. 실제 제공자 토큰·검색 정확도·공식 점수 개선은
  이 도구로 알 수 없다(미검증). 청크가 작아졌다는 사실만으로 실제 RAG 토큰 비용이 줄었다고 말하지 않는다.
- 정답 구간(gold)은 사용자가 만든 합성 질문의 기대 문자열이며, 검색은 어휘 겹침 기반의 **대용 지표**일 뿐이다.
- 합성 PDF 는 실행 중에 만들고 저장소에 두지 않는다.

사용: ``python -m brag.ingest.universal.bench --synthetic [--top-k 8] [--json 결과.json]`` 또는 ``--pdf 파일...``
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brag.ingest.universal.chunker import ChunkPolicy, chunk_document
from brag.ingest.universal.event_log import EventLog
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import Block, UChunk
from brag.ingest.universal.pdf_chunker import PDF_STRATEGIES, blocks_for_validation
from brag.ingest.universal.pdf_pipeline import PdfPolicy, extract_pdf
from brag.ingest.universal.validator import validate_chunks


@dataclass(frozen=True)
class Gold:
    """합성 질문과 그 근거가 되는 원문 구간(기대 문자열)."""

    question: str
    answer: str


def _norm(text: str) -> str:
    return " ".join(text.replace("|", " ").split())


def _contains_fact(chunk: UChunk, answer: str, table_rows: list[tuple[int, str]]) -> bool:
    normalized = _norm(answer)
    if normalized not in _norm(chunk.text):
        return False
    if "|" not in answer:
        return True
    # A page's concatenated text cannot prove that model/value cells share a row.
    return any(
        normalized == _norm(row)
        and any(loc.page_start <= page <= loc.page_end for loc in chunk.locators)
        for page, row in table_rows
    )


def _sentences(topic: str, n: int, start: int = 1) -> str:
    """결정적 합성 문장(같은 입력 → 같은 문장)."""
    return " ".join(
        f"{topic} {k}번 항목은 상태 표시등과 설정 값을 순서대로 확인한 뒤 다음 단계로 넘어갑니다."
        for k in range(start, start + n)
    )


def synthetic_manual_pdf() -> tuple[bytes, list[Gold]]:
    """제목 계층(목차)·긴 문단·표·빈 쪽·이미지 쪽이 있는 합성 한국어 설명서 PDF 와 정답 구간(7쪽)."""
    import pymupdf

    doc = pymupdf.open()
    gold: list[Gold] = []

    def page_with(blocks: list[tuple[str, str]]) -> Any:
        page = doc.new_page()
        y = 56.0
        for kind, text in blocks:
            size = 15 if kind == "h" else 10
            lines = 1 if kind == "h" else -(-len(text) // 44) + 1
            height = 26 if kind == "h" else 13 * lines + 4
            rect = pymupdf.Rect(56, y, 540, y + height)
            if page.insert_textbox(rect, text, fontname="korea", fontsize=size) < 0:
                raise ValueError("합성 PDF 본문 상자에 글이 들어가지 않음")  # 조용히 잘리지 않게
            y += height + 8
        return page

    def table(page: Any, rows: list[list[str]], top: float) -> None:
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                rect = pymupdf.Rect(
                    56 + c * 120, top + r * 22, 56 + (c + 1) * 120, top + (r + 1) * 22
                )
                page.draw_rect(rect, color=(0, 0, 0), width=0.7)
                page.insert_text((rect.x0 + 5, rect.y0 + 15), val, fontname="korea", fontsize=9)

    page_with(
        [
            ("h", "제1장 시작하기"),
            (
                "p",
                "이 설명서는 합성 예시이며 설치와 설정 방법을 안내합니다. " + _sentences("준비", 4),
            ),
            ("p", "전원 코드를 연결하고 전원 버튼을 눌러 장치를 켭니다. " + _sentences("점검", 3)),
        ]
    )
    gold.append(Gold("전원을 켜려면 어떻게 하나요?", "전원 버튼을 눌러 장치를 켭니다"))
    page_with(
        [
            ("h", "제2장 무선 설정"),
            ("h", "2.1 준비"),
            ("p", "무선 공유기의 이름과 암호를 미리 확인해 둡니다. " + _sentences("준비물", 5)),
            ("h", "2.2 연결"),
            (
                "p",
                "연결 메뉴에서 네트워크 이름을 선택하고 암호를 입력합니다. "
                + _sentences("연결", 7),
            ),
        ]
    )
    gold.append(
        Gold(
            "네트워크는 어디서 선택하나요?",
            "연결 메뉴에서 네트워크 이름을 선택하고 암호를 입력합니다",
        )
    )
    page_with(
        [
            ("h", "2.3 확인"),
            (
                "p",
                "연결이 끝나면 표시등이 켜지고 상태 화면에 연결됨이 나타납니다. "
                + _sentences("확인", 9),
            ),
            ("h", "2.4 문제 해결"),
            (
                "p",
                "표시등이 켜지지 않으면 공유기를 다시 시작한 뒤 처음부터 설정합니다. "
                + _sentences("해결", 4),
            ),
        ]
    )
    gold.append(Gold("표시등이 켜지지 않으면?", "공유기를 다시 시작한 뒤 처음부터 설정합니다"))
    p4 = page_with([("h", "제3장 사양"), ("p", "표 1 모델별 사양")])
    rows = [["모델", "속도(ppm)", "용지(매)"]] + [
        [f"M{n}00", str(20 + 5 * n), str(50 + 25 * n)] for n in range(1, 30)
    ]
    table(p4, rows, 120)
    gold.append(Gold("M500 의 용지 용량은?", "M500 | 45 | 175"))
    doc.new_page()  # 빈 쪽
    p6 = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    pix.clear_with(190)
    p6.insert_image(pymupdf.Rect(20, 20, 570, 820), pixmap=pix)  # 스캔 쪽(OCR 필요)
    page_with(
        [
            ("h", "제4장 부록"),
            (
                "p",
                "용지가 걸리면 전원을 끄고 뒤쪽 덮개를 열어 걸린 용지를 천천히 당겨 제거합니다. "
                + _sentences("부록", 6),
            ),
        ]
    )
    gold.append(Gold("용지가 걸리면?", "뒤쪽 덮개를 열어 걸린 용지를 천천히 당겨 제거합니다"))
    doc.set_toc(
        [
            [1, "제1장 시작하기", 1],
            [1, "제2장 무선 설정", 2],
            [2, "2.1 준비", 2],
            [2, "2.2 연결", 2],
            [2, "2.3 확인", 3],
            [2, "2.4 문제 해결", 3],
            [1, "제3장 사양", 4],
            [1, "제4장 부록", 7],
        ]
    )
    return doc.tobytes(), gold


def _tokens(text: str) -> set[str]:
    return {t for t in "".join(ch if ch.isalnum() else " " for ch in text).split() if t}


def _percentile(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]


def analyze(
    chunks: list[UChunk],
    blocks: list[Block],
    exclude: set[str],
    gold: list[Gold],
    top_k: int,
    max_chars: int,
    table_rows: list[tuple[int, str]] | None = None,
) -> dict[str, Any]:
    retrieval = [c for c in chunks if c.role != "parent"]  # 검색 단위(부모는 문맥용)
    sizes = [c.char_count for c in retrieval]
    by_id = {b.block_id: b for b in blocks}
    unique: set[tuple[str, int]] = set()
    for c in chunks:
        for s in c.spans:
            unique.update((s.block_id, i) for i in range(s.char_start, s.char_end))
    unique_chars = len(unique)
    total_all = sum(c.char_count for c in chunks)
    validation_started = time.perf_counter()
    problems = validate_chunks(blocks, chunks, max_chars, exclude)
    validation_seconds = time.perf_counter() - validation_started
    content = [b for b in blocks if b.kind not in exclude]
    content_chars = sum(1 for b in content for ch in b.text if not ch.isspace())  # 공백 제외
    covered = set()
    for c in retrieval:
        for sp in c.spans:
            blk = by_id.get(sp.block_id)
            if blk is not None and blk.kind not in exclude:
                covered.update(
                    (sp.block_id, k)
                    for k in range(sp.char_start, sp.char_end)
                    if not blk.text[k].isspace()
                )
    owners: dict[str, set[str]] = {}
    for c in retrieval:
        for s in c.spans:
            owners.setdefault(s.block_id, set()).add(c.chunk_uid)
    headings = [b for b in blocks if b.kind == "heading"]
    joined = 0
    for h in headings:
        nxt = next((b for b in blocks if b.order > h.order and b.kind != "header"), None)
        if nxt is not None and owners.get(h.block_id, set()) & owners.get(nxt.block_id, set()):
            joined += 1
    tables = [b for b in blocks if b.kind == "table"]
    split = sum(1 for t in tables if len(owners.get(t.block_id, ())) > 1)
    table_rows = table_rows or []
    hits = 0
    min_containing: list[int] = []
    topk_chars: list[int] = []
    topk_hit = 0
    for g in gold:
        holders = [c for c in retrieval if _contains_fact(c, g.answer, table_rows)]
        if holders:
            hits += 1
            min_containing.append(min(c.char_count for c in holders))
        q = _tokens(g.question)
        ranked = sorted(
            retrieval,
            key=lambda c: (
                -len(q & _tokens(c.text)) / math.sqrt(max(len(_tokens(c.text)), 1)),
                c.chunk_uid,
            ),
        )[:top_k]
        topk_chars.append(sum(c.char_count for c in ranked))
        if any(_contains_fact(c, g.answer, table_rows) for c in ranked):
            topk_hit += 1
    est = sum(int(c.est_tokens["value"]) for c in retrieval)  # type: ignore[call-overload]
    return {
        "chunks": len(retrieval),
        "parent_chunks": len(chunks) - len(retrieval),
        "chars_mean": round(statistics.fmean(sizes), 1) if sizes else 0,
        "chars_median": int(statistics.median(sizes)) if sizes else 0,
        "chars_p95": _percentile(sizes, 0.95),
        "chars_max": max(sizes, default=0),
        "chars_total": sum(sizes),
        "chars_total_incl_parents": total_all,
        "duplicate_char_ratio": round((total_all - unique_chars) / unique_chars, 4)
        if unique_chars
        else 0.0,
        "source_coverage": round(len(covered) / content_chars, 4) if content_chars else 1.0,
        "validation_errors": sum(1 for p in problems if p.level == "error"),
        "validation_seconds": validation_seconds,
        "proxy_candidate_count": len(retrieval),
        "proxy_effective_k": min(top_k, len(retrieval)),
        "proxy_low_discrimination": len(retrieval) <= top_k,
        "proxy_is_actual_retrieval": False,
        "table_fact_scope_unverified": sum("|" in g.answer and not table_rows for g in gold),
        "headings_with_body": f"{joined}/{len(headings)}",
        "tables_split_across_chunks": split,
        "tables_total": len(tables),
        "gold_contained": f"{hits}/{len(gold)}" if gold else "n/a",
        "gold_min_containing_chars_mean": round(statistics.fmean(min_containing), 1)
        if min_containing
        else None,
        f"virtual_top{top_k}_context_chars_mean": round(statistics.fmean(topk_chars), 1)
        if topk_chars
        else None,
        f"virtual_top{top_k}_gold_hit": f"{topk_hit}/{len(gold)}" if gold else "n/a",
        "est_tokens_total": {"value": est, "method": "char_estimate_v1", "measured": False},
    }


def compare_strategies(
    data: bytes,
    gold: list[Gold] | None = None,
    *,
    top_k: int = 8,
    base: ChunkPolicy | None = None,
    detect_tables: bool = True,
    strategies: tuple[str, ...] = PDF_STRATEGIES,
) -> dict[str, dict[str, Any]]:
    """같은 PDF 추출 결과로 4가지 전략을 비교한다(재추출 없이 청킹만 바꿈)."""
    extraction_started = time.perf_counter()
    ex = extract_pdf(
        data,
        "doc-bench",
        "0" * 64,
        Limits(),
        PdfPolicy(detect_tables=detect_tables),
        EventLog(None, "bench"),
    )
    if ex.parsed is None:
        raise ValueError("PDF 를 추출하지 못함")
    base = base or ChunkPolicy()
    extraction_seconds = time.perf_counter() - extraction_started
    out: dict[str, dict[str, Any]] = {}
    table_rows = [
        (b.locator.page_start, b.text[a:z])
        for b in ex.parsed.blocks
        if b.kind == "table"
        for a, z in b.attrs.get("row_ranges", [])
    ]
    for strategy in strategies:
        if strategy not in PDF_STRATEGIES:
            raise ValueError("Unknown PDF benchmark strategy")
        policy = ChunkPolicy(
            target_chars=base.target_chars,
            max_chars=base.max_chars,
            overlap_chars=base.overlap_chars,
            pdf_strategy=strategy,
        )
        chunking_started = time.perf_counter()
        chunks = chunk_document("doc-bench", ex.parsed, policy)
        chunking_seconds = time.perf_counter() - chunking_started
        blocks, exclude = blocks_for_validation(ex.parsed, policy)
        out[strategy] = analyze(
            chunks, blocks, exclude, gold or [], top_k, policy.max_chars, table_rows
        )
        out[strategy].update(
            extraction_seconds=extraction_seconds,
            chunking_seconds=chunking_seconds,
            table_detection=detect_tables,
        )
    return out


def format_table(result: dict[str, dict[str, Any]], top_k: int) -> str:
    keys = [
        "chunks",
        "parent_chunks",
        "chars_mean",
        "chars_median",
        "chars_p95",
        "chars_max",
        "chars_total",
        "duplicate_char_ratio",
        "source_coverage",
        "validation_errors",
        "headings_with_body",
        "tables_split_across_chunks",
        "gold_contained",
        "gold_min_containing_chars_mean",
        f"virtual_top{top_k}_context_chars_mean",
        f"virtual_top{top_k}_gold_hit",
    ]
    names = list(result)
    lines = ["| 지표 | " + " | ".join(names) + " |", "|---|" + "---:|" * len(names)]
    for k in keys:
        lines.append(f"| {k} | " + " | ".join(str(result[n].get(k)) for n in names) + " |")
    lines.append(
        "| est_tokens_total(추정, measured=false) | "
        + " | ".join(str(result[n]["est_tokens_total"]["value"]) for n in names)
        + " |"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m brag.ingest.universal.bench", description=__doc__)
    ap.add_argument("--synthetic", action="store_true", help="합성 설명서 PDF 로 비교")
    ap.add_argument("--pdf", nargs="*", type=Path, default=[], help="비교할 PDF(정답 구간 없음)")
    ap.add_argument("--top-k", type=int, default=8)
    ap.add_argument("--strategy", choices=PDF_STRATEGIES, nargs="+", default=list(PDF_STRATEGIES))
    ap.add_argument("--target-chars", type=int, default=ChunkPolicy().target_chars)
    ap.add_argument("--max-chars", type=int, default=ChunkPolicy().max_chars)
    ap.add_argument("--overlap-chars", type=int, default=ChunkPolicy().overlap_chars)
    ap.add_argument("--json", type=Path, help="결과 JSON 저장 경로")
    tables = ap.add_mutually_exclusive_group()
    tables.add_argument("--pdf-tables", dest="pdf_tables", action="store_true")
    tables.add_argument("--no-pdf-tables", dest="pdf_tables", action="store_false")
    ap.set_defaults(pdf_tables=False)
    args = ap.parse_args(argv)
    runs: dict[str, dict[str, dict[str, Any]]] = {}
    base = ChunkPolicy(args.target_chars, args.max_chars, args.overlap_chars)
    if args.synthetic:
        data, gold = synthetic_manual_pdf()
        runs["synthetic"] = compare_strategies(
            data,
            gold,
            top_k=args.top_k,
            base=base,
            detect_tables=args.pdf_tables,
            strategies=tuple(args.strategy),
        )
    for path in args.pdf:
        runs[path.name] = compare_strategies(
            path.read_bytes(),
            None,
            top_k=args.top_k,
            base=base,
            detect_tables=args.pdf_tables,
            strategies=tuple(args.strategy),
        )
    if not runs:
        print("--synthetic 또는 --pdf 가 필요합니다", file=sys.stderr)
        return 2
    for name, result in runs.items():
        print(f"## {name}\n\n{format_table(result, args.top_k)}\n")
    print(
        "※ 토큰은 글자 기반 추정이며 실제 제공자 토큰·검색 정확도·공식 점수와 무관합니다(미검증)."
    )
    if args.json:
        args.json.write_text(
            json.dumps(runs, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
            newline="\n",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
