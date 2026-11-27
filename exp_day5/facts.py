"""PR-TableRAG 관계 사실 저장소 (출처 추적형, sidecar JSONL).

브로슈어 사양표 → 사실(fact) 1건 = (모델 × 사양 항목 × 측정 조건 × 출처 셀).
기존 Chunk 스키마는 건드리지 않는다. 사실은 별도 JSONL 로 두고 chunks.py 가 그 위에서 청크를 만든다.

원칙
- 원문 값(value_raw)과 정규화 값(value_normalized)을 분리한다. 정규화는 안전하게 파싱되는 형식만 하고,
  '최대'·'약'·(흑백)/(컬러)·각주는 지우지 않는다. 파싱이 불확실하면 value_normalized=None.
- 대상 10개 밖 모델(DCP-T236, HL-L2400D 등)은 열 경계를 먼저 복원한 뒤 사실로 만들지 않는다(귀속 금지).
- 표의 '-'/'―' 는 value_status='dash_marked' 로 원문 그대로 둔다. 미지원으로 바꾸지 않는다.
- 각주: 표식은 셀·라벨의 위첨자에서, 문장은 같은 문서의 범례에서 가져온다(범례가 다른 쪽이면 그 쪽을 기록).
- 값을 계산·추정해서 만들지 않는다.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from brag.models import in_scope_codes

from .grid import extract_grid

DASHES = {"-", "―", "—", "–"}
MODE_TOKENS = {"ESAT": "ESAT", "sESAT": "sESAT", "ESAT/sESAT": "ESAT/sESAT", "FPOT": "FPOT", "FCOT": "FCOT",
               "에코 모드": "에코 모드", "대기 모드": "대기 모드"}  # fmt: skip
PAPER_RE = re.compile(r"(?:A4/Letter|A4/LTR|A4/LGL|Letter|LTR|A4|A5|A6)")
STD_RE = re.compile(
    r"(?:ISO/IEC\s?\d{4,5}(?:\s*부록\s*[A-Z])?|ISO\s?\d{4}|ITU-T Test Chart No 1/MMR)"
)
VALUE_ITEM = re.compile(
    r"(?:(?P<q>최대|약)\s*)?(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>ipm|ppm|cpm|초|dpi|매|kg|kbps|bps|W|MB|GB|mm|페이지)"
    r"(?:\s*\((?P<mode>흑백|컬러)\))?"
)

DOCS: dict[str, dict] = {
    "bro_inkjet_t830": {
        "response_id": "BRO-INKJET-T830",
        "file_name": "BRO-INKJET-T830.pdf",
        "document_type": "inkjet_manual",
        "title": "제품 브로슈어 (잉크젯 DCP-T730DW·DCP-T830DW·MFC-T930DW)",
        "source_url": "https://www.brother-korea.com/-/media/ap2/korea/products/dcp-t830dw/dcp-t830dw_brochure.pdf",
        "sha256": "9e91abc9a92ca6fa0e7ff5178b2228d5fa931732b4cde043a616051524f7adad",
        "pages": 8,
        "models": ["DCP-T730DW", "DCP-T830DW", "MFC-T930DW"],
        "spec_pages": [6, 7],
        # D1 에서 원문 쪽 청크를 만들지 않는 쪽과 이유 (D0 일반 청킹에는 그대로 있다)
        "d1_skip_raw": {
            2: "범위 밖 모델(DCP-T236·T436W·T536DW)만 소개 — 문서 단위 태깅 시 대상 3개 모델로 오귀속",
            4: "제품별 글머리와 모델명의 추출 순서가 모호 — 열 기하로 귀속한 사실 청크(0501대)로 대체",
        },
        "page_models": {1: ["DCP-T730DW"]},  # 표지: 제품 사진·표기가 DCP-T730DW 뿐
        "version": "브로슈어 (발행일 미표기)",
    },
    "bro_laser_l2805": {
        "response_id": "BRO-LASER-L2805",
        "file_name": "BRO-LASER-L2805.pdf",
        "document_type": "laser_manual",
        "title": "제품 브로슈어 (흑백 레이저 MFC-L2805DW)",
        "source_url": "https://www.brother-korea.com/-/media/ap2/korea/products/mfc-l2805dw/20240404062046_mfc-l2805dw_fn.pdf",
        "sha256": "74f6a2f8f628ae346593f52b6d330a0cba95e2f8f9f4edc53d5f2c27e9988949",
        "pages": 6,
        "models": ["MFC-L2805DW"],
        "spec_pages": [5],
        "d1_skip_raw": {},
        "page_models": {},
        "version": "브로슈어 (URL 파일명 20240404)",
    },
}


def compact(s: str) -> str:
    return re.sub(r"[\s]+", "", s or "")


def clean_label(label: str) -> tuple[str, dict]:
    """라벨에서 괄호 안 측정 모드·용지·조건을 분리한다. 라벨 원문은 attribute_raw 로 따로 보관."""
    mode, paper, cond = [], [], []
    for inner in re.findall(r"\(([^()]*)\)", label):
        t = inner.strip()
        if t in MODE_TOKENS:
            mode.append(MODE_TOKENS[t])
        elif PAPER_RE.fullmatch(t):
            paper.append(t)
        else:
            cond.append(t)
    base = re.sub(r"\s*\([^()]*\)", "", label).strip()
    return base, {"mode": mode, "paper": paper, "cond": cond}


def parse_value(raw: str, label_paper: list[str]) -> dict | None:
    """안전하게 구조화되는 값만 정규화. 한정어(최대/약)·모드(흑백/컬러)·단위를 보존한다. 불확실하면 None."""
    text = raw.strip()
    if not text or text in DASHES:
        return None
    # 라벨이 'A4/Letter' 이고 값이 '최대 34/36 ppm' 형태: 용지별로 나눈다(순서가 라벨과 1:1)
    m = re.fullmatch(r"(?:(최대|약)\s*)?(\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)\s*(ppm|cpm)", text)
    if m and label_paper and "/" in label_paper[0]:
        papers = label_paper[0].split("/")
        if len(papers) == 2:
            q = m.group(1)
            return {"type": "per_paper", "items": [
                {"paper": papers[0], "value": float(m.group(2)), "unit": m.group(4), "qualifier": q},
                {"paper": papers[1], "value": float(m.group(3)), "unit": m.group(4), "qualifier": q},
            ]}  # fmt: skip
    items = []
    rest = text
    for it in VALUE_ITEM.finditer(text):
        items.append(
            {
                "qualifier": it.group("q"),
                "value": float(it.group("num").replace(",", "")),
                "unit": it.group("unit"),
                "mode": it.group("mode"),
            }
        )
        rest = rest.replace(it.group(0), " ", 1)
    # 남은 글자가 연결어·괄호 조건뿐일 때만 구조화 (그 외는 원문 값으로만 보관)
    leftover = re.sub(r"[\s및/,()]|\(.*?\)", "", re.sub(r"\([^()]*\)", "", rest))
    if items and not leftover:
        lead = re.match(r"\s*(최대|약)", text)
        return {
            "type": "numeric",
            "leading_qualifier": lead.group(1) if lead else None,
            "items": items,
        }
    return None


def standards_in(texts: list[str]) -> list[str]:
    out = []
    for t in texts:
        for s in STD_RE.findall(t):
            s = re.sub(r"\s+", " ", s).strip()
            if s not in out:
                out.append(s)
    return out


def build_spec_facts(pdf: Path, doc_id: str) -> tuple[list[dict], dict]:
    cfg = DOCS[doc_id]
    facts: list[dict] = []
    audit = {"doc_id": doc_id, "pages": {}, "out_of_scope_columns": [], "legend_pages": {}}
    legend: dict[str, tuple[str, int]] = {}
    grids = {}
    with pymupdf.open(pdf) as d:
        for pn in cfg["spec_pages"]:
            g = extract_grid(d[pn - 1])
            grids[pn] = g
            for k, v in g["legend"].items():
                legend.setdefault(k, (v, pn))
    in_scope_set = set(cfg["models"])
    for pn, g in grids.items():
        cols = g["columns"]
        for c in cols:
            for n in c["names"]:
                if not in_scope_codes(n):
                    audit["out_of_scope_columns"].append({"page": pn, "name": n})
        n_rows = 0
        unassigned = 0
        for r in g["rows"]:
            if r["kind"] != "row":
                continue
            n_rows += 1
            row_id = f"r{n_rows:02d}"
            base_label, lab = clean_label(r["label"])
            for cell in r["cells"]:
                if not cell["columns"]:
                    unassigned += 1
                    continue
                span_names = [n for ci in cell["columns"] for n in cols[ci]["names"]]
                for ci in cell["columns"]:
                    for name in cols[ci]["names"]:
                        codes = in_scope_codes(name)
                        if not codes or codes[0] not in in_scope_set:
                            continue
                        model = codes[0]
                        fids = list(dict.fromkeys(r["label_footnotes"] + cell["footnotes"]))
                        fn_texts = {f: legend[f][0] for f in fids if f in legend}
                        fn_pages = sorted({legend[f][1] for f in fids if f in legend})
                        unresolved = [f for f in fids if f not in legend]
                        raw = cell["text"]
                        norm = parse_value(raw, lab["paper"])
                        stds = standards_in(list(fn_texts.values()))
                        paper = list(lab["paper"]) + [
                            p for p in PAPER_RE.findall(raw) if p not in lab["paper"]
                        ]
                        if (
                            cell["columns"]
                            and len(cell["columns"]) > 1
                            or len(cols[ci]["names"]) > 1
                        ):
                            apt = "merged_or_shared"
                        else:
                            apt = "own_column"
                        fact = {
                            "fact_id": f"{doc_id}:p{pn:02d}:t1:{row_id}:{model}",
                            "document_id": doc_id,
                            "response_document_id": cfg["response_id"],
                            "pdf_page": pn,
                            "table_id": f"{doc_id}:p{pn:02d}:t1",
                            "row_id": row_id,
                            "column_id": f"c{ci}",
                            "model": model,
                            "section": r["section"],
                            "attribute_raw": r["label"],
                            "attribute_normalized": compact(base_label),
                            "value_raw": raw,
                            "value_lines": cell["lines"],
                            "value_status": "dash_marked"
                            if raw in DASHES
                            else ("explicit_support" if raw == "지원" else "stated"),
                            "value_normalized": norm,
                            "unit": sorted({i["unit"] for i in norm["items"]}) if norm else [],
                            "qualifier": sorted(set(re.findall(r"최대|약|미만|이상|이하", raw))),
                            "measurement_standard": stds,
                            "measurement_mode": lab["mode"],
                            "paper_size": paper,
                            "paper_size_label": list(lab["paper"]),
                            "condition": lab["cond"],
                            "footnote_ids": fids,
                            "footnote_texts": fn_texts,
                            "footnote_source_pages": fn_pages,
                            "footnote_unresolved": unresolved,
                            "applicability": {
                                "type": apt,
                                "covers_columns": span_names,
                                "other_models_in_cell": [n for n in span_names if n != name],
                            },
                            "source_bbox": cell["bbox"],
                            "source_chunk_ids": [],
                            "extraction_method": "vector_grid_v1",
                            "verification_status": "auto_grid",
                        }
                        facts.append(fact)
        audit["pages"][pn] = {
            "rows": n_rows,
            "unassigned_cells": unassigned,
            "columns": [c["raw"] for c in cols],
        }
        audit["legend_pages"][pn] = sorted(g["legend"])
    return facts, audit
