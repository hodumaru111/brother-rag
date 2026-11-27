"""사실 → 청크 (D0 일반 청킹 / D1 관계 보존 청킹) 생성.

번호대 (chunk_id = {document_id}:p{쪽:04d}:{seq:04d}, 기존 규칙과 동일):
  0001..      쪽 원문 청크(+조각; 기존 build_subchunks 규칙)  — D0 전체, D1 은 사양표 쪽 제외
  0201..      모델별 사양 사실 청크 (table_row)             — D1
  0301..      비교 사양 행 청크 (table_row, 동일 측정 조건만)  — D1
  0501..      제품 소개·홍보 문구 사실 청크                   — D1
  0801        각주 범례·안내문 청크 (footnote)                — D1

D1 은 사양표 쪽의 원문(텍스트 추출 순서)을 색인하지 않는다. 병합 셀 표는 추출 순서로는 모델별 값을 알 수 없어
오귀속 위험이 있기 때문이다(근거: exp_day5/README.md '표 쪽 원문 순서 문제').
"""

from __future__ import annotations

import importlib.util
from collections import defaultdict
from pathlib import Path

import pymupdf

from brag.ingest.pipeline import clean_text

from .facts import DOCS

ROOT = Path(__file__).resolve().parents[1]
MARKETING_MARKS = ("#", "^", "+")


def _subchunker():
    spec = importlib.util.spec_from_file_location("bsc", ROOT / "scripts" / "build_subchunks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.subchunk


def base_chunk(
    doc_id: str,
    entry: dict,
    page_start: int,
    seq: int,
    text: str,
    models: list[str],
    ctype: str,
    tag_source: str,
    section: str | None,
    page_end: int | None = None,
) -> dict:
    return {
        "chunk_id": f"{doc_id}:p{page_start:04d}:{seq:04d}",
        "document_id": doc_id,
        "document_type": entry["document_type"],
        "applicable_models": models,
        "model_tag_source": tag_source,
        "title": entry["title"],
        "section": section,
        "section_path": None,
        "page_start": page_start,
        "page_end": page_end or page_start,
        "source_url": entry["source_url"],
        "version": entry["version"],
        "collected_at": entry["collected_at"],
        "chunk_type": ctype,
        "text": text,
    }


def page_chunks(
    pdf: Path, doc_id: str, entry: dict, legend: dict, skip_pages: set[int], append_legend: bool
) -> list[dict]:
    """쪽당 원문 청크 1개(기존 v0 규칙: 제어문자만 제거) 뒤 400자·겹침 3줄 조각화(기존 sub400o3p 규칙)."""
    sub = _subchunker()
    cfg = DOCS[doc_id]
    out = []
    with pymupdf.open(pdf) as d:
        for i, pg in enumerate(d, 1):
            if i in skip_pages:
                continue
            text = clean_text(pg.get_text("text"))
            if not text:
                continue
            if append_legend:  # D1: 홍보 쪽 표식(#,^,+) 정의를 같은 브로슈어 범례에서 덧붙인다(원문과 구분되는 별도 블록)
                marks = [m for m in MARKETING_MARKS if m in text and m in legend]
                if marks:
                    defs = "\n".join(f"{m} {legend[m][0]}" for m in marks)
                    text += f"\n\n[각주 정의 — 같은 브로슈어 {legend[marks[0]][1]}쪽 범례]\n{defs}"
            models = cfg["page_models"].get(i) if append_legend else None
            ch = base_chunk(
                doc_id,
                entry,
                i,
                1,
                text,
                models or cfg["models"],
                "text",
                "manual_fix" if models else "document",
                None,
            )
            out.extend(sub(ch, 400, 3))
    return out


def _fn_lines(f: dict) -> list[str]:
    lines = []
    for fid in f["footnote_ids"]:
        t = f["footnote_texts"].get(fid)
        if t:
            lines.append(f"각주 {fid}: {t}")
        else:
            lines.append(f"각주 {fid}: (범례 미확인)")
    return lines


def fact_text(f: dict) -> str:
    cfg = DOCS[f["document_id"]]
    sec = f["section"]
    if f["table_id"]:
        head = (
            f"§ 브로슈어 사양표 > {sec} ({f['model']})"
            if sec
            else f"§ 브로슈어 사양표 ({f['model']})"
        )
        item = f"{sec} > {f['attribute_raw']}" if sec else f["attribute_raw"]
        body = f"{f['model']} | {item} | {f['value_raw']}"
    else:
        head = f"§ 브로슈어 제품 소개 ({f['model']})"
        body = f"{f['model']} | {f['attribute_raw']} | {f['value_raw']}"
    lines = [head, body, *_fn_lines(f)]
    src = f"출처: 브로슈어 {cfg['response_id']} {f['pdf_page']}쪽"
    if f["footnote_source_pages"] and f["footnote_source_pages"] != [f["pdf_page"]]:
        src += f" (각주 정의 {', '.join(str(p) for p in f['footnote_source_pages'])}쪽)"
    if f["value_status"] == "promotional":
        src += " · 홍보 문구(사양표 값 아님)"
    if f["value_status"] == "dash_marked":
        src += " · 표에 '-'로 표기됨(원문 표기 그대로)"
    lines.append(src)
    return "\n".join(lines)


def build_fact_chunks(facts: list[dict], entries: dict[str, dict]) -> list[dict]:
    out = []
    counters: dict[tuple, int] = defaultdict(int)
    spec = [f for f in facts if f["table_id"]]
    cur = [f for f in facts if not f["table_id"]]
    for f in spec:
        key = (f["document_id"], f["pdf_page"])
        counters[key] += 1
        seq = 200 + counters[key]
        assert seq < 300, "사양 사실 번호대 초과"
        ch = base_chunk(
            f["document_id"],
            entries[f["document_id"]],
            f["pdf_page"],
            seq,
            fact_text(f),
            [f["model"]],
            "table_row",
            "table_row",
            f"브로슈어 사양표 > {f['section']}" if f["section"] else "브로슈어 사양표",
        )
        f["source_chunk_ids"].append(ch["chunk_id"])
        out.append(ch)
    for f in cur:
        key = (f["document_id"], f["pdf_page"], "x")
        counters[key] += 1
        seq = 500 + counters[key]
        ch = base_chunk(
            f["document_id"],
            entries[f["document_id"]],
            f["pdf_page"],
            seq,
            fact_text(f),
            [f["model"]],
            "text",
            "manual_fix" if f["extraction_method"] != "geometry_bullets" else "section",
            "브로슈어 제품 소개",
        )
        f["source_chunk_ids"].append(ch["chunk_id"])
        out.append(ch)
    return out


def compare_groups(facts: list[dict]) -> list[list[dict]]:
    """같은 항목·같은 측정 조건(모드·기준·조건·라벨 용지)인 사실만 묶는다. 모델이 2개 이상인 묶음만 반환."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for f in facts:
        if not f["table_id"]:
            continue
        key = (f["document_id"], f["section"], f["attribute_normalized"], tuple(f["measurement_mode"]),
               tuple(f["measurement_standard"]), tuple(f["condition"]), tuple(f["paper_size_label"]))  # fmt: skip
        groups[key].append(f)
    return [g for g in groups.values() if len({f["model"] for f in g}) >= 2]


def build_compare_chunks(facts: list[dict], entries: dict[str, dict]) -> list[dict]:
    out = []
    per_doc: dict[str, int] = defaultdict(int)
    for g in sorted(
        compare_groups(facts),
        key=lambda g: (g[0]["document_id"], min(f["pdf_page"] for f in g), g[0]["row_id"]),
    ):
        doc = g[0]["document_id"]
        cfg = DOCS[doc]
        per_doc[doc] += 1
        seq = 300 + per_doc[doc]
        assert seq < 500
        models = [m for m in cfg["models"] if any(f["model"] == m for f in g)]
        by_model = {f["model"]: f for f in g}
        label = g[0]["attribute_raw"]
        lines = [f"§ 브로슈어 사양 비교 > {g[0]['section']}" if g[0]["section"] else "§ 브로슈어 사양 비교",
                 f"비교 항목: {label}"]  # fmt: skip
        for m in models:
            lines.append(f"{m}: {by_model[m]['value_raw']}")
        seen = {}
        for m in models:
            for fid in by_model[m]["footnote_ids"]:
                seen.setdefault(fid, by_model[m]["footnote_texts"].get(fid, "(범례 미확인)"))
        lines += [f"각주 {k}: {v}" for k, v in seen.items()]
        pages = defaultdict(list)
        for m in models:
            pages[by_model[m]["pdf_page"]].append(m)
        src = ", ".join(f"{p}쪽({'·'.join(ms)})" for p, ms in sorted(pages.items()))
        fnp = sorted({p for f in g for p in f["footnote_source_pages"]})
        lines.append(
            f"출처: 브로슈어 {cfg['response_id']} {src}"
            + (f" (각주 정의 {', '.join(map(str, fnp))}쪽)" if fnp else "")
        )
        ch = base_chunk(
            doc,
            entries[doc],
            min(pages),
            seq,
            "\n".join(lines),
            models,
            "table_row",
            "table_row",
            "브로슈어 사양 비교",
            page_end=max(pages),
        )
        for f in g:
            f["source_chunk_ids"].append(ch["chunk_id"])
        out.append(ch)
    return out


def build_legend_chunks(
    doc_id: str, entry: dict, legend: dict, notes: dict[int, list[str]]
) -> list[dict]:
    cfg = DOCS[doc_id]
    if not legend and not any(notes.values()):
        return []
    page = min(v[1] for v in legend.values()) if legend else min(p for p, n in notes.items() if n)
    lines = [f"§ 브로슈어 각주 범례·안내 ({cfg['response_id']})"]
    for k, (t, p) in legend.items():
        lines.append(f"각주 {k}: {t}  [{p}쪽]")
    for p, ns in sorted(notes.items()):
        lines += [f"안내 [{p}쪽]: {n}" for n in ns]
    pages = [v[1] for v in legend.values()] + [p for p, n in notes.items() if n]
    return [base_chunk(doc_id, entry, page, 801, "\n".join(lines), cfg["models"], "footnote", "document",
                       "브로슈어 각주 범례", page_end=max(pages))]  # fmt: skip


def clean_notes(notes: list[str], legend: dict[str, tuple[str, int]]) -> list[str]:
    return [n for n in notes if not any(n in v[0] for v in legend.values())]


def build_stub_chunks(
    doc_id: str, entry: dict, facts: list[dict], skipped: dict[int, str]
) -> list[dict]:
    """D1 에서 원문을 색인하지 않은 쪽 중 다른 청크가 덮지 않는 쪽: '색인 제외' 안내 스텁(사실 생성 없음).
    쪽 커버 계약(verify_handoff)을 지키면서 범위 밖 제품 소개가 대상 모델 근거로 검색되지 않게 한다."""
    cfg = DOCS[doc_id]
    covered = {f["pdf_page"] for f in facts}
    out = []
    for page in sorted(skipped):
        if page in covered:
            continue
        text = (
            f"§ 브로슈어 {page}쪽 (원문 색인 제외 안내)\n"
            f"이 쪽은 이 문서의 대상 모델이 아닌 제품을 소개하는 쪽입니다. "
            f"대상 모델({', '.join(cfg['models'])})에 관한 내용이 없어 원문을 색인하지 않았습니다."
        )
        out.append(
            base_chunk(
                doc_id,
                entry,
                page,
                901,
                text,
                cfg["models"],
                "text",
                "manual_fix",
                "브로슈어 색인 제외 안내",
            )
        )
    return out
