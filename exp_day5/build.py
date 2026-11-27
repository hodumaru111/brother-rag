"""BROTHER10-PUBLIC-v3 브로슈어 2종 → 관계 사실 저장소 + D0/D1 청크 + v3 청크 파일 (API 0, 규칙 전용).

    python -m exp_day5.build --raw .cache/day5/raw --out .cache/day5/build \
        --base-chunks <chunks_sub400o3p_tf_af.jsonl> [--write-manifest]

산출물(모두 파생물, 커밋 금지: .cache/ 아래)
  facts.jsonl                 관계 사실 저장소(sidecar) — 모델×항목×조건×출처
  chunks_bro_d0.jsonl         D0: 브로슈어 일반 청킹(쪽 원문 + 조각)
  chunks_bro_d1.jsonl         D1: 관계 보존 청킹
  chunks_v3_d0.jsonl / _d1    기존 청크 바이트 그대로 + 신규 청크 뒤에 추가 (기존 청크 불변)
  build_report.json           수량·검증 결과
기존 청크 파일·색인은 읽기만 한다. 실패 시 아무 것도 덮어쓰지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pymupdf

from . import chunks as C
from .curated import build_curated_facts
from .facts import DOCS, build_spec_facts
from .grid import extract_grid

KST = timezone(timedelta(hours=9))
PAGE_RULE = (
    "page_start/page_end = PDF 페이지(1부터). 표시용 인쇄 쪽번호 = PDF 페이지 - printed_page_offset"
)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def manifest_entry(doc_id: str, pdf: Path) -> dict:
    cfg = DOCS[doc_id]
    actual = sha256_file(pdf)
    if actual != cfg["sha256"]:
        raise SystemExit(f"SHA-256 불일치: {pdf.name}")
    with pymupdf.open(pdf) as d:
        if d.page_count != cfg["pages"]:
            raise SystemExit(f"쪽수 불일치: {pdf.name} {d.page_count} != {cfg['pages']}")
        meta = d.metadata or {}
        label1 = d[0].get_label() or ""
        text_models = []  # 사양표 머리의 제품 열(대상·범위 밖 모두). 각주에서 언급한 이전 모델은 제외
        for pn in cfg["spec_pages"]:
            for col in extract_grid(d[pn - 1])["columns"]:
                text_models += [n for n in col["names"] if n not in text_models]
    m = re.match(r"D:(\d{4})(\d{2})(\d{2})", meta.get("creationDate", "") or "")
    offset = 0 if label1 in ("", "1") else 1 - int(label1) if label1.isdigit() else 0
    return {
        "document_id": doc_id,
        "document_type": cfg["document_type"],
        "title": cfg["title"],
        "source_url": cfg["source_url"],
        "version": cfg["version"],
        "pdf_created": f"{m[1]}-{m[2]}-{m[3]}" if m else "확인 필요",
        "pages": cfg["pages"],
        "printed_page_offset": offset,
        "cover_models": text_models,
        "models": cfg["models"],
        "file_name": cfg["file_name"],
        "sha256": actual,
        "size_bytes": pdf.stat().st_size,
        "collected_at": datetime.fromtimestamp(pdf.stat().st_mtime, KST).isoformat(),
        "page_citation_rule": PAGE_RULE,
        "note": (
            f"공식 응답 document_id={cfg['response_id']} (PUBLIC-v3 신규 브로슈어). 제품 브로슈어이며 설명서가 아니다. "
            f"사양표 제품 열 {len(text_models)}개 중 대상 {len(cfg['models'])}개만 색인. "
            "표 쪽 원문 순서로는 모델별 값을 알 수 없어 사양표는 벡터 선 기반 셀 복원으로 모델별 사실을 만든다(exp_day5). "
            + (
                "PDF 쪽 라벨이 1쪽='2'로 시작하므로 인쇄 쪽번호가 PDF 쪽번호와 다르다. 근거는 항상 PDF 쪽(1부터). "
                if offset
                else ""
            )
            + "collected_at 은 로컬 저장 시각이며 다운로드 시각과 다를 수 있다."
        ),
    }


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--base-chunks", type=Path, required=True)
    ap.add_argument("--base-manifest", type=Path, default=Path("data/manifest.json"))
    ap.add_argument(
        "--write-manifest",
        action="store_true",
        help="data/manifest.json 에 신규 2종 항목 추가(커밋 대상)",
    )
    a = ap.parse_args(argv)

    manifest = json.loads(a.base_manifest.read_text(encoding="utf-8"))
    entries = {}
    for doc_id, cfg in DOCS.items():
        entries[doc_id] = manifest_entry(doc_id, a.raw / cfg["file_name"])

    all_facts, d0, d1, report = [], [], [], {"docs": {}, "problems": []}
    for doc_id, cfg in DOCS.items():
        pdf = a.raw / cfg["file_name"]
        facts, audit = build_spec_facts(pdf, doc_id)
        legend: dict[str, tuple[str, int]] = {}
        notes: dict[int, list[str]] = {}
        with pymupdf.open(pdf) as d:
            for pn in cfg["spec_pages"]:
                g = extract_grid(d[pn - 1])
                for k, v in g["legend"].items():
                    legend.setdefault(k, (v, pn))
                notes[pn] = g["notes"]
        notes = {p: C.clean_notes(n, legend) for p, n in notes.items()}
        cur, problems = build_curated_facts(pdf, doc_id, legend)
        report["problems"] += problems
        facts += cur
        spec_pages = set(cfg["spec_pages"])
        d0_chunks = C.page_chunks(pdf, doc_id, entries[doc_id], legend, set(), False)
        d1_chunks = C.page_chunks(
            pdf, doc_id, entries[doc_id], legend, spec_pages | set(cfg["d1_skip_raw"]), True
        )
        fact_chunks = C.build_fact_chunks(facts, {doc_id: entries[doc_id]})
        cmp_chunks = C.build_compare_chunks(facts, {doc_id: entries[doc_id]})
        leg_chunks = C.build_legend_chunks(doc_id, entries[doc_id], legend, notes)
        leg_chunks += C.build_stub_chunks(doc_id, entries[doc_id], facts, cfg["d1_skip_raw"])
        for f in facts:
            f["page_chunk_ids"] = [f"{doc_id}:p{f['pdf_page']:04d}:0001"]
        d0 += d0_chunks
        d1 += d1_chunks + fact_chunks + cmp_chunks + leg_chunks
        all_facts += facts
        report["docs"][doc_id] = {
            "facts": len(facts), "spec_facts": len(facts) - len(cur), "curated_facts": len(cur),
            "d0_chunks": len(d0_chunks),
            "d1_chunks": len(d1_chunks) + len(fact_chunks) + len(cmp_chunks) + len(leg_chunks),
            "d1_raw_page_chunks": len(d1_chunks), "d1_fact_chunks": len(fact_chunks),
            "d1_compare_chunks": len(cmp_chunks), "d1_legend_chunks": len(leg_chunks),
            "audit": audit,
        }  # fmt: skip

    a.out.mkdir(parents=True, exist_ok=True)
    write_jsonl(a.out / "facts.jsonl", all_facts)
    write_jsonl(a.out / "chunks_bro_d0.jsonl", d0)
    write_jsonl(a.out / "chunks_bro_d1.jsonl", d1)
    base = a.base_chunks.read_bytes()
    assert base.endswith(b"\n")
    for tag, rows in (("d0", d0), ("d1", d1)):
        body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
        (a.out / f"chunks_v3_{tag}.jsonl").write_bytes(base + body)
    report["base_chunks_sha256"] = hashlib.sha256(base).hexdigest()
    report["base_chunk_lines"] = base.count(b"\n")
    for tag in ("d0", "d1"):
        p = a.out / f"chunks_v3_{tag}.jsonl"
        report[f"v3_{tag}_sha256"] = sha256_file(p)
        report[f"v3_{tag}_lines"] = p.read_bytes().count(b"\n")
    (a.out / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    if a.write_manifest:
        have = {d["document_id"] for d in manifest["documents"]}
        for doc_id, e in entries.items():
            if doc_id not in have:
                manifest["documents"].append(e)
        a.base_manifest.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps({k: v for k, v in report.items() if k != "docs"}, ensure_ascii=False, indent=1)
    )
    for k, v in report["docs"].items():
        print(k, {x: y for x, y in v.items() if x != "audit"})
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
