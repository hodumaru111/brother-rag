"""Stage A/B/C 무료 오프라인 ablation. 입력: capture_<arm>.json(실제 B2 파이프라인 replay 상태) + RelIndex.
출력(--out): ablation_results.json, per_question.csv, regressions.csv.  API 0회, 신규 임베딩 0.
주의: 토큰은 글자 수 기반 '예상'이며 실제 API 토큰이 아니다(DEV40 AF-07d 실측 생성 입력 토큰으로 상수 보정)."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(WORK / "tools"))
from af_ultimate.assembler import Assembler
from af_ultimate.relidx import RelIndex
from af_ultimate.rules import classify
from af_ultimate.text import STEP, fact_atoms, norm

TPC = 0.7206
HDR = 90  # 토큰/글자, 청크당 머리말([n] 제목/절 + [적용 모델]) 글자 근사
_INV = str.maketrans(
    {
        "▲": "a",
        "▼": "b",
        "▶": "c",
        "◀": "d",
        "➔": "«",
        **{c: chr(ord("a") + i) for i, c in enumerate("❶❷❸❹❺❻❼❽❾❿⓫⓬⓭")},
    }
)  # AF-05 복원 기호 → 원 추출 글자(비교 전용)
CONFIGS = {
    "BASE": (set(), None),
    "A1_F08": ({"F08"}, "balanced"),
    "A2_F09": ({"F09"}, "balanced"),
    "A3_F10": ({"F10"}, "balanced"),
    "A4_F11": ({"F11"}, "balanced"),
    "A5_F12": ({"F12"}, "balanced"),
    "A5_F12_acc": ({"F12"}, "accuracy"),
    "A5_F12_lite": ({"F12"}, "lite"),
    "A6_F13": ({"F13"}, "balanced"),
    "B1_F08+F09": ({"F08", "F09"}, "balanced"),
    "B2_F10+F12": ({"F10", "F12"}, "balanced"),
    "B3_F08+F09+F10": ({"F08", "F09", "F10"}, "balanced"),
    "B4_F11+F13": ({"F11", "F13"}, "balanced"),
    "B5_F12+F13": ({"F12", "F13"}, "balanced"),
    "C_ACCURACY": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "accuracy"),
    "C_BALANCED": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced"),
    "C_LITE": ({"F10", "F12", "F13"}, "lite"),
}


def covers(u, g):
    return u.chunk.document_id == g[0] and u.chunk.page_start <= g[1] <= u.chunk.page_end


def load_meta():
    """문항별 key_facts(평가셋 파일에서 읽기 전용; 조립기에는 전달하지 않음)와 문항 유형(Gold 메타, 집계용)."""
    kf = {}
    sys.path.insert(0, str(REPO / "src"))
    src = (
        open(WORK / "tools/bm25_compare.py", encoding="utf-8")
        .read()
        .split("KS = (1, 3, 5, 8)")[0]
        .replace('sys.stdout.reconfigure(encoding="utf-8")', "pass")
        .replace("print({s: sum", "(lambda *a: None)({s: sum")
    )
    ns = {"__name__": "x", "__file__": str(WORK / "tools/bm25_compare.py")}
    exec(src, ns)
    import csv as _c

    for p, lab, _ in ns["SETS"]:
        for r in ns["L"](p):
            kf[(lab, r["qid"])] = {"cat": r["category"], "facts": r.get("key_facts") or []}
    HO = ns["MAIN"] / "runs/hybrid-chunk-trial-v4/03_BM25_EVAL/holdout"
    for p, lab in (
        (HO / "OPUS_HOLDOUT_15.draft.jsonl", "OPUS_HOLDOUT15"),
        (HO / "V4_HOLDOUT_B.draft.jsonl", "V4_HOLDOUT_B"),
    ):
        for r in ns["L"](p):
            kf[(lab, r["qid"])] = {"cat": r["category"], "facts": r.get("key_facts") or []}
    CAT = {
        "기능·사양": "spec",
        "설정·오류": "howto",
        "모델 구분": "disambiguation",
        "복합·예외": "compound",
    }
    mock_csv = os.environ.get(
        "AF_MOCK100_CSV"
    )  # MOCK100 평가표(비공개·커밋 금지). 없으면 해당 세트 메타 없이 진행
    for r in (
        _c.DictReader(open(mock_csv, encoding="utf-8-sig"))
        if mock_csv and os.path.isfile(mock_csv)
        else []
    ):
        kf[("MOCK100", r["문항"])] = {
            "cat": CAT.get(r["유형"], "no_evidence"),
            "facts": [x.strip() for x in r["핵심 사실"].split(" / ") if x.strip()],
        }
    return kf


def kf_covered(fact, text_norm):
    toks = [t for t in re.findall(r"[0-9A-Za-z가-힣.]{2,}", fact)]
    if not toks:
        return False
    return sum(norm(t) in text_norm for t in toks) / len(toks) >= 0.8


def measure(q, units, rel, d0pages, meta, qm):
    groups = q["groups"]
    allg = [tuple(g) for grp in groups for g in grp]
    text = "\n".join(u.chunk.text for u in units)
    core = [u for u in units if u.origin in ("base", "residual_parent", "candidate_extension")]
    r = {}
    for tag, us in (("core", core), ("any", units)):
        sat = [any(covers(u, g) for u in us for g in grp) for grp in groups]
        r[f"hit_{tag}"] = any(sat)
        r[f"full_{tag}"] = all(sat)
    r["chars"] = sum(len(u.chunk.text) for u in units)
    r["tok_est"] = round(sum((len(u.chunk.text) + HDR) * TPC for u in units))
    r["n_units"] = len(units)
    fa = fact_atoms(text)
    tn = norm(text).translate(_INV)
    facts = meta["facts"]
    nf = [(f, {a for a in fact_atoms(f) if not re.fullmatch(r"\d{1,2}", a)}) for f in facts]
    nf = [(f, a) for f, a in nf if a]
    r["facts_n"] = len(nf)
    r["fact_hit"] = sum(a <= fa or all(x in tn for x in a) for _, a in nf)
    norm("\n".join(u.chunk.text for u in units if any(covers(u, g) for g in allg)))
    gfa = fact_atoms("\n".join(u.chunk.text for u in units if any(covers(u, g) for g in allg)))
    r["fact_hit_gold"] = sum(a <= gfa for _, a in nf)
    r["kf_n"] = len(facts)
    r["kf_cov"] = sum(kf_covered(f, tn) for f in facts)
    steps = (
        [
            ln_
            for g in allg
            for ln_ in d0pages.get(g, "").split("\n")
            if STEP.match(ln_) and STEP.match(ln_).group(2)
        ]
        if meta["cat"] == "howto"
        else []
    )
    r["steps_n"] = len(steps)
    r["steps_hit"] = sum(norm(ln_).translate(_INV) in tn for ln_ in steps)
    atoms_ct = Counter(
        a for u in units for a in {x for x in fact_atoms(u.chunk.text) if len(x) >= 3}
    )
    r["dup_atoms"] = sum(1 for a, n in atoms_ct.items() if n > 1)
    r["atoms_total"] = len(atoms_ct)
    pg = Counter((u.chunk.document_id, u.chunk.page_start) for u in core)
    r["dup_page_slots"] = sum(n - 1 for n in pg.values() if n > 1)
    r["leak_units"] = sum(1 for u in units if qm and not set(qm) & set(u.chunk.applicable_models))
    fn_atoms = [u for u in units if u.is_atom and rel.fn.get(u.id)]
    r["fn_atoms"] = len(fn_atoms)
    ids = {v.id for v in units}
    r["fn_kept"] = sum(
        1 for u in fn_atoms if any(x.chunk_id in ids for x in rel.footnote_units(u.id))
    )
    return r


def run(capture, out, dev40_only=False):
    cap = json.load(open(capture, encoding="utf-8"))
    rel = RelIndex(WORK, REPO)
    d0pages = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0pages[(c["document_id"], c["page_start"])] = c["text"]
    meta_all = load_meta()
    rows = []
    for q in cap["rows"]:
        key = (q["set"], q["qid"])
        meta = meta_all.get(key, {"cat": "?", "facts": []})
        base = [rel.ev[i] for i in q["context"] if i in rel.ev]
        cands = [rel.ev[i] for i in q["ranked"] if i in rel.ev and i not in set(q["context"])]
        cls = classify(q["question"])
        for name, (flags, preset) in CONFIGS.items():
            res = Assembler(rel, flags, preset or "balanced").assemble(
                q["question"], q["models"], base, cands
            )
            m = measure(q, res.units, rel, d0pages, meta, q["models"])
            m.update(
                {
                    "config": name,
                    "set": q["set"],
                    "qid": q["qid"],
                    "kind": q["kind"],
                    "cat": meta["cat"],
                    "qtype": cls["type"],
                    "added": ",".join(sorted({a["origin"] for a in res.log["added"]})),
                    "dropped": len(res.log["dropped"]),
                    "residual": len(res.log["residual"]),
                    "fallback": res.log["fallback"],
                    "issues": ";".join(res.log["issues"]),
                    "ids": "|".join(u.id for u in res.units),
                }
            )
            rows.append(m)
    return cap, rows


def summarize(cap, rows):
    srch = {}
    for q in cap["rows"]:
        allg = [g for grp in q["groups"] for g in grp]
        rk = [
            i
            for i, cid in enumerate(q["search_ranked"], 1)
            if any(cid.startswith(f"{d}:p{p:04d}:") for d, p in allg)
        ]

        def sat(k, q=q):
            return [
                any(
                    cid.startswith(f"{d}:p{p:04d}:")
                    for cid in q["search_ranked"][:k]
                    for d, p in grp
                )
                for grp in q["groups"]
            ]

        srch[(q["set"], q["qid"])] = {
            "h5": any(sat(5)),
            "h8": any(sat(8)),
            "f8": all(sat(8)),
            "rr": 1 / rk[0] if rk else 0,
        }
    S = {}
    for name in CONFIGS:
        rs = [r for r in rows if r["config"] == name]
        n = len(rs)
        f = sum(r["facts_n"] for r in rs)
        st = sum(r["steps_n"] for r in rs)
        kf = sum(r["kf_n"] for r in rs)
        S[name] = {
            "n": n,
            "hit_core": sum(r["hit_core"] for r in rs),
            "full_core": sum(r["full_core"] for r in rs),
            "hit_any": sum(r["hit_any"] for r in rs),
            "full_any": sum(r["full_any"] for r in rs),
            "fact_recall": round(sum(r["fact_hit"] for r in rs) / f, 4),
            "fact_recall_gold": round(sum(r["fact_hit_gold"] for r in rs) / f, 4),
            "kf_cov": round(sum(r["kf_cov"] for r in rs) / kf, 4),
            "procedure_completeness": round(sum(r["steps_hit"] for r in rs) / st, 4)
            if st
            else None,
            "chars_mean": round(sum(r["chars"] for r in rs) / n),
            "tok_est_mean": round(sum(r["tok_est"] for r in rs) / n),
            "dup_atom_ratio": round(
                sum(r["dup_atoms"] for r in rs) / max(1, sum(r["atoms_total"] for r in rs)), 4
            ),
            "dup_page_slots": sum(r["dup_page_slots"] for r in rs),
            "leak_units": sum(r["leak_units"] for r in rs),
            "fn_atoms": sum(r["fn_atoms"] for r in rs),
            "fn_kept": sum(r["fn_kept"] for r in rs),
            "fallbacks": sum(bool(r["fallback"]) for r in rs),
            "avg_units": round(sum(r["n_units"] for r in rs) / n, 2),
        }
        S[name]["by_type"] = {
            t: {
                "n": sum(r["qtype"] == t for r in rs),
                "hit_core": sum(r["hit_core"] for r in rs if r["qtype"] == t),
                "tok_est": round(
                    sum(r["tok_est"] for r in rs if r["qtype"] == t)
                    / max(1, sum(r["qtype"] == t for r in rs))
                ),
            }
            for t in sorted({r["qtype"] for r in rs})
        }
        S[name]["holdout_consumed"] = {
            "n": sum(r["kind"] != "selection" for r in rs),
            "hit_core": sum(r["hit_core"] for r in rs if r["kind"] != "selection"),
        }
    base = {(r["set"], r["qid"]): r for r in rows if r["config"] == "BASE"}
    reg = []
    for r in rows:
        if r["config"] == "BASE":
            continue
        b = base[(r["set"], r["qid"])]
        for m in ("hit_core", "full_core"):
            if b[m] and not r[m]:
                reg.append(
                    {
                        "config": r["config"],
                        "set": r["set"],
                        "qid": r["qid"],
                        "qtype": r["qtype"],
                        "metric": m,
                        "base": b[m],
                        "value": r[m],
                        "units_base": b["n_units"],
                        "units": r["n_units"],
                    }
                )
        if r["fact_hit"] < b["fact_hit"]:
            reg.append(
                {
                    "config": r["config"],
                    "set": r["set"],
                    "qid": r["qid"],
                    "qtype": r["qtype"],
                    "metric": "fact_loss",
                    "base": b["fact_hit"],
                    "value": r["fact_hit"],
                    "units_base": b["n_units"],
                    "units": r["n_units"],
                }
            )
        if r["steps_hit"] < b["steps_hit"]:
            reg.append(
                {
                    "config": r["config"],
                    "set": r["set"],
                    "qid": r["qid"],
                    "qtype": r["qtype"],
                    "metric": "step_loss",
                    "base": b["steps_hit"],
                    "value": r["steps_hit"],
                    "units_base": b["n_units"],
                    "units": r["n_units"],
                }
            )
        if r["kf_cov"] < b["kf_cov"]:
            reg.append(
                {
                    "config": r["config"],
                    "set": r["set"],
                    "qid": r["qid"],
                    "qtype": r["qtype"],
                    "metric": "keyfact_cov_loss",
                    "base": b["kf_cov"],
                    "value": r["kf_cov"],
                    "units_base": b["n_units"],
                    "units": r["n_units"],
                }
            )
        if r["leak_units"] > b["leak_units"]:
            reg.append(
                {
                    "config": r["config"],
                    "set": r["set"],
                    "qid": r["qid"],
                    "qtype": r["qtype"],
                    "metric": "model_leak",
                    "base": b["leak_units"],
                    "value": r["leak_units"],
                    "units_base": b["n_units"],
                    "units": r["n_units"],
                }
            )
    S["_retrieval_stage(unchanged)"] = {
        "Hit@5": sum(v["h5"] for v in srch.values()),
        "Hit@8": sum(v["h8"] for v in srch.values()),
        "Full@8": sum(v["f8"] for v in srch.values()),
        "MRR": round(sum(v["rr"] for v in srch.values()) / len(srch), 4),
        "n": len(srch),
    }
    S["_reg_counts"] = dict(Counter(f"{x['config']}:{x['metric']}" for x in reg))
    return S, reg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capture", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cap, rows = run(a.capture, out)
    S, reg = summarize(cap, rows)
    json.dump(
        {
            "arm": cap["arm"],
            "n_questions": cap["n"],
            "configs": {k: {"flags": sorted(v[0]), "preset": v[1]} for k, v in CONFIGS.items()},
            "summary": S,
            "note": "BM25 아님: 실제 B2 파이프라인(Hybrid+rule rerank+rewrite replay+doc_coverage) 캡처 위의 컨텍스트 조립 효과. 토큰=예상값. 185문항=개발 검증셋(독립 홀드아웃 아님).",
        },
        open(out / "ablation_results.json", "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=1,
    )
    for nm, data in (("per_question.csv", rows), ("regressions.csv", reg)):
        with open(out / nm, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in data for k in r)))
            w.writeheader()
            w.writerows(data)
    for name in CONFIGS:
        s = S[name]
        print(
            f"{name:16s} hit_core {s['hit_core']:3d} full_core {s['full_core']:3d} fact {s['fact_recall']} gold {s['fact_recall_gold']} kf {s['kf_cov']} proc {s['procedure_completeness']} tok {s['tok_est_mean']} units {s['avg_units']} dup {s['dup_atom_ratio']} fb {s['fallbacks']}"
        )
    print(S["_retrieval_stage(unchanged)"], S["_reg_counts"])


if __name__ == "__main__":
    main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
