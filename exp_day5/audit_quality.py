"""관계 사실·D1 신규 청크 품질 최종 점검 (읽기 전용, API 0).

    python -m exp_day5.audit_quality --facts .cache/day5/build/facts.jsonl \
        --chunks data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl [--out .cache/day5/audit.json]

점검 (범위: facts.jsonl 전체, D1 신규 청크 전체 — 사람 눈으로 모든 셀을 다시 본 것은 아니다)
 A 열 귀속       : 사실의 모델이 문서 대상 모델이고, 단일 모델 청크는 그 모델만 적용·본문에 다른 모델 값이 없다
 B 비교 행       : 비교 청크의 각 모델 줄 값이 사실의 원문 값과 같고, 묶음 사실의 측정 조건이 모두 같다
 C 병합 셀       : 병합/공용 셀 사실은 자기 열을 포함해 covers_columns 를 기록했고, 같은 셀을 덮는 열끼리 값이 같다
 D 수치·단위     : 사실 원문 값(value_raw)이 청크 본문에 그대로 있고 정규화 값의 수치·단위가 원문과 어긋나지 않는다
 E 각주          : 표식마다 문장이 있고 본문에 들어 있다. 값 쪽과 정의 쪽이 다르면 정의 쪽 범례 청크가 있다
 F API 인용      : 값 쪽 청크 + 범례 청크를 같이 인용했을 때 실제 변환 코드(valid_citation_chunks·build_evidence)가
                   두 쪽을 모두 근거로 내보내는가 (질문 모델 필터 포함)
 G 대시·미기재   : 대시 사실은 원문 표기를 그대로 두고 '미지원' 같은 단정 문구가 없다
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

from brag.app.convert import build_evidence, valid_citation_chunks
from brag.config import load_config
from brag.schemas import FINAL_STAGE_ORDER, Chunk

from .facts import DOCS

UNSUPPORTED = re.compile(r"미지원|지원하지 않|지원 안|not supported", re.I)
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def load(p: Path) -> list[dict]:
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    facts = load(a.facts)
    chunks = [c for c in load(a.chunks) if c["document_id"] in DOCS]
    by_id = {c["chunk_id"]: c for c in chunks}
    doc_map = load_config(Path("configs/base.yaml"))["api"]["document_ids"]
    problems: dict[str, list[str]] = defaultdict(list)
    stats: Counter = Counter()
    all_models = {m for d in DOCS.values() for m in d["models"]}

    fact_chunk = {}  # fact_id -> 사실 청크
    for f in facts:
        cids = [c for c in f["source_chunk_ids"] if c in by_id]
        stats["facts"] += 1
        # --- A 열 귀속
        if f["model"] not in DOCS[f["document_id"]]["models"]:
            problems["A"].append(f"{f['fact_id']}: 모델이 대상이 아님")
        band = range(201, 300) if f["table_id"] else range(501, 800)  # 표 사실 / 홍보·소개 사실
        own = [c for c in cids if int(by_id[c]["chunk_id"].split(":")[2]) in band]
        if not own:
            problems["A"].append(f"{f['fact_id']}: 단일 모델 사실 청크 없음")
            continue
        for cid in own:
            fact_chunk[f["fact_id"]] = by_id[cid]
            c = by_id[cid]
            if c["applicable_models"] != [f["model"]]:
                problems["A"].append(
                    f"{cid}: applicable_models {c['applicable_models']} != [{f['model']}]"
                )
            body = c["text"].replace(f["value_raw"], "")  # 셀 원문이 스스로 언급하는 모델명은 제외
            others = [m for m in all_models if m != f["model"] and m in body]
            if others:
                problems["A"].append(f"{cid}: 본문에 다른 모델 {others}")
            stats["A_checked"] += 1
        # --- D 수치·단위
        ch = fact_chunk.get(f["fact_id"])
        if ch is not None and f["value_status"] == "stated":
            if f["value_raw"] not in ch["text"]:
                problems["D"].append(f"{f['fact_id']}: 원문 값이 청크 본문에 없음")
            vn = f.get("value_normalized") or {}
            for it in vn.get("items", []) if isinstance(vn, dict) else []:
                v = it.get("value")
                if v is not None:
                    s = f"{v:g}" if isinstance(v, float) else str(v)
                    toks = {t.replace(",", "") for t in NUM.findall(f["value_raw"])}
                    if s not in toks and not any(abs(float(t) - float(v)) < 1e-9 for t in toks):
                        problems["D"].append(f"{f['fact_id']}: 정규화 값 {v} 가 원문 수치와 불일치")
                u = it.get("unit")
                if u and u not in f["value_raw"] and u not in " ".join(f.get("unit", [])):
                    problems["D"].append(f"{f['fact_id']}: 단위 {u} 가 원문에 없음")
            stats["D_checked"] += 1
        # --- C 병합 셀
        ap_ = f.get("applicability") or {}
        if ap_.get("type") not in (None, "own_column", "page_structure"):
            stats["C_merged"] += 1
            if f["model"] not in ap_.get("covers_columns", []):
                problems["C"].append(f"{f['fact_id']}: covers_columns 에 자기 열 없음")
        # --- E 각주
        for fid in f["footnote_ids"]:
            txt = f["footnote_texts"].get(fid)
            if not txt:
                problems["E"].append(f"{f['fact_id']}: 각주 {fid} 문장 없음")
            elif ch is not None and txt not in ch["text"]:
                problems["E"].append(f"{f['fact_id']}: 각주 {fid} 문장이 청크 본문에 없음")
        if f.get("footnote_unresolved"):
            problems["E"].append(f"{f['fact_id']}: 해석 못 한 각주 {f['footnote_unresolved']}")
        # --- G 대시
        if f["value_status"] == "dash_marked":
            stats["G_dash"] += 1
            if ch is not None and (
                f["value_raw"] not in ch["text"] or UNSUPPORTED.search(ch["text"])
            ):
                problems["G"].append(f"{f['fact_id']}: 대시 표기 변형 또는 단정 문구")

    # --- C: 같은 셀(병합)을 덮는 열끼리 값 동일
    cells = defaultdict(list)
    for f in facts:
        ap_ = f.get("applicability") or {}
        if ap_.get("type") == "merged_or_shared" and f["table_id"]:
            cells[
                (
                    f["table_id"],
                    f["row_id"],
                    tuple(sorted(ap_["covers_columns"])),
                    f["attribute_raw"],
                )
            ].append(f)
    for k, g in cells.items():
        if len({x["value_raw"] for x in g}) > 1:
            problems["C"].append(f"{k}: 같은 병합 셀인데 값이 다름")

    # --- B 비교 행 (쪽마다 라벨 띄어쓰기가 달라 공백을 무시하고 원문 라벨로 맞춘다)
    for c in chunks:
        seq = int(c["chunk_id"].split(":")[2])
        if not 301 <= seq < 500:
            continue
        stats["B_compare_chunks"] += 1
        label = re.search(r"비교 항목: (.+)", c["text"])
        lines = dict(re.findall(r"^((?:DCP|MFC|HL)-[A-Z0-9]+): (.+)$", c["text"], re.M))
        if len(lines) < 2 or sorted(lines) != sorted(c["applicable_models"]):
            problems["B"].append(
                f"{c['chunk_id']}: 모델 줄 {sorted(lines)} != applicable {c['applicable_models']}"
            )
            continue
        members = {}
        for f in facts:
            if (
                f["document_id"] == c["document_id"]
                and label
                and f["attribute_raw"].replace(" ", "") == label.group(1).replace(" ", "")
                and (f["section"] or "") in c["text"]
                and f["model"] in lines
                and f["pdf_page"] in range(c["page_start"], c["page_end"] + 1)
                and f["table_id"]
            ):
                members.setdefault(f["model"], []).append(f)
        for m, v in lines.items():
            cand = members.get(m, [])
            if not any(x["value_raw"] == v for x in cand):
                problems["B"].append(f"{c['chunk_id']}: {m} 줄 값이 사실 값과 다름")
        keyset = {
            (
                tuple(x["measurement_mode"]),
                tuple(x["measurement_standard"]),
                tuple(x["condition"]),
                tuple(x["paper_size_label"]),
            )
            for xs in members.values()
            for x in xs
            if any(x["value_raw"] == lines.get(x["model"]) for _ in [0])
        }
        if len(keyset) > 1:
            problems["B"].append(f"{c['chunk_id']}: 측정 조건이 다른 사실이 한 비교 행에 섞임")

    # --- E/F 값 쪽과 정의 쪽이 다른 각주 + 실제 API 인용 변환
    legends = {
        (c["document_id"], p): c
        for c in chunks
        if c["chunk_type"] == "footnote"
        for p in range(c["page_start"], c["page_end"] + 1)
    }
    cross = [
        f
        for f in facts
        if f["footnote_ids"] and any(p != f["pdf_page"] for p in f["footnote_source_pages"])
    ]
    stats["E_cross_page_facts"] = len(cross)
    ok_pages = 0
    for f in cross:
        ch = fact_chunk.get(f["fact_id"])
        for p in f["footnote_source_pages"]:
            lg = legends.get((f["document_id"], p))
            if lg is None:
                problems["E"].append(f"{f['fact_id']}: 정의 쪽 {p} 의 범례 청크 없음")
                continue
            if f["model"] not in lg["applicable_models"]:
                problems["F"].append(
                    f"{f['fact_id']}: 범례 청크가 질문 모델 {f['model']} 에 적용되지 않아 인용이 버려짐"
                )
            if ch is None:
                continue
            hits = [
                SimpleNamespace(chunk_id=ch["chunk_id"], rank=1),
                SimpleNamespace(chunk_id=lg["chunk_id"], rank=2),
            ]
            stage = FINAL_STAGE_ORDER[0]
            res = SimpleNamespace(
                citations=[ch["chunk_id"], lg["chunk_id"]],
                retrieval={stage: hits},
                detected_models=[f["model"]],
            )
            lookup = {c["chunk_id"]: Chunk(**c) for c in (ch, lg)}.get
            kept, dropped = valid_citation_chunks(res, lookup)
            ev = build_evidence(kept, doc_map)
            pages = {(e.document_id, e.pdf_page) for e in ev}
            want = {
                (DOCS[f["document_id"]]["response_id"], f["pdf_page"]),
                (DOCS[f["document_id"]]["response_id"], p),
            }
            if want <= pages and dropped == 0:
                ok_pages += 1
            else:
                problems["F"].append(
                    f"{f['fact_id']}: 인용 변환 결과 {sorted(pages)} (필요 {sorted(want)}, 버림 {dropped})"
                )
    stats["F_two_page_ok"] = ok_pages
    # 값 청크 하나만 인용하면 정의 쪽은 나오지 않는다 — 구조적 사실로 기록
    only_value = 0
    for f in cross[:1]:
        ch = fact_chunk.get(f["fact_id"])
        if ch is not None:
            only_value = len(build_evidence([Chunk(**ch)], doc_map))
    summary = {
        "stats": dict(stats),
        "problem_counts": {k: len(v) for k, v in problems.items()},
        "single_chunk_citation_pages": only_value,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for k, v in problems.items():
        for line in v[:15]:
            print(f"[{k}] {line}")
        if len(v) > 15:
            print(f"[{k}] ... 외 {len(v) - 15}건")
    if a.out:
        a.out.write_text(
            json.dumps({"summary": summary, "problems": problems}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
