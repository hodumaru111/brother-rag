"""C0(#121 운영 구성) 오프라인 재현 vs AF-07d(쪽 단위) vs AF-ULTIMATE — 같은 185문항·같은 질문 분해/질의 임베딩 캐시·같은 지표(진단값, 개발 검증셋).
사용: python -m af_ultimate.c0_compare <C0 capture json> <출력 json>"""

import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
from af_ultimate import ablate as AB
from af_ultimate.assembler import Assembler, Unit
from af_ultimate.ctx121 import load_select
from af_ultimate.relidx import RelIndex


def search_metrics(rows):
    """검색 단계(search_ranked 상위 20): MRR, Hit@5/8, Full@8 — 정답 그룹(문서,쪽) 기준(조각 청크는 쪽으로 환산)."""
    mrr = h5 = h8 = f8 = 0
    for q in rows:
        ids = q["search_ranked"]
        pages = [(c.rsplit(":", 2)[0], int(c.rsplit(":", 2)[1][1:])) for c in ids]
        goldp = {(g[0], g[1]) for grp in q["groups"] for g in grp}
        first = next((n for n, p in enumerate(pages, 1) if p in goldp), None)
        mrr += 1 / first if first else 0

        def sat(k):
            return [any(p in {(g[0], g[1]) for g in grp} for p in pages[:k]) for grp in q["groups"]]

        h5 += any(sat(5))
        h8 += any(sat(8))
        f8 += all(sat(8))
    n = len(rows)
    return {"n": n, "MRR": round(mrr / n, 4), "Hit@5": h5, "Hit@8": h8, "Full@8": f8}


def main(c0_path, out):
    from brag.generate.store import ChunkStore

    c0 = json.load(open(c0_path, encoding="utf-8"))
    af = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in af["rows"]}
    rel = RelIndex(WORK, REPO)
    meta_all = AB.load_meta()
    store = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
    S = load_select()
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    res = {
        "search": {
            "C0": search_metrics(c0["rows"]),
            "AF-07d": search_metrics([byq[(r["set"], r["qid"])] for r in c0["rows"]]),
        }
    }
    agg = defaultdict(lambda: defaultdict(float))
    per = defaultdict(list)
    for r in c0["rows"]:
        key = (r["set"], r["qid"])
        q = byq[key]
        meta = meta_all.get(key, {"cat": "?", "facts": []})
        subs = [s for s in (r.get("subqueries") or "").split(" | ") if s]
        queries = [r["question"]] + subs
        units = [Unit(chunk=store.get(i)) for i in r["context"] if store.get(i)]
        for i in r["extra_rows"]:
            c = store.get(i)
            if c:
                units.append(
                    Unit(
                        chunk=c.model_copy(
                            update={
                                "text": S.select_lines(
                                    c.text, queries, S.simple_tokenize, max_chars=200, head_lines=1
                                )
                            }
                        ),
                        origin="extra_row",
                    )
                )
        base = [rel.ev[i] for i in q["context"] if i in rel.ev]
        cands = [rel.ev[i] for i in q["ranked"] if i in rel.ev and i not in set(q["context"])]
        sets = {"C0": units, "AF-07d": [Unit(chunk=c) for c in base]}
        for name, flags, pre in (
            ("U0_ACCURACY", {"F08", "F09", "F10", "F11", "F12", "F13"}, "accuracy"),
            ("U0_LITE", {"F10", "F12", "F13"}, "lite"),
        ):
            sets[name] = (
                Assembler(rel, flags, pre).assemble(q["question"], q["models"], base, cands).units
            )
        for name, us in sets.items():
            m = AB.measure(q, us, rel, d0, meta, q["models"])
            for k in (
                "hit_core",
                "hit_any",
                "full_core",
                "full_any",
                "tok_est",
                "facts_n",
                "fact_hit",
                "kf_n",
                "kf_cov",
                "steps_n",
                "steps_hit",
                "leak_units",
            ):
                agg[name][k] += m[k]
            agg[name]["n"] += 1
            per[name].append(
                (r["qid"], m["hit_any"], m["full_any"], m["fact_hit"], m["kf_cov"], m["steps_hit"])
            )
    res["context"] = {}
    for name, a in agg.items():
        n = a["n"]
        res["context"][name] = {
            "n": int(n),
            "tok_est_per_q": round(a["tok_est"] / n, 1),
            "hit": int(a["hit_any"]),
            "full": int(a["full_any"]),
            "fact": round(a["fact_hit"] / max(a["facts_n"], 1), 4),
            "key_fact": round(a["kf_cov"] / max(a["kf_n"], 1), 4),
            "steps": f"{int(a['steps_hit'])}/{int(a['steps_n'])}",
            "leak": int(a["leak_units"]),
        }
    reg = {}
    for name in ("U0_ACCURACY", "U0_LITE"):
        reg[name] = [
            p[0]
            for p, b in zip(per[name], per["C0"], strict=False)
            if (p[1] < b[1] or p[2] < b[2] or p[3] < b[3] or p[4] < b[4] or p[5] < b[5])
        ]
    reg["C0_vs_AF-07d"] = [
        p[0]
        for p, b in zip(per["C0"], per["AF-07d"], strict=False)
        if (p[1] < b[1] or p[2] < b[2] or p[3] < b[3] or p[4] < b[4] or p[5] < b[5])
    ]
    res["questions_where_first_is_worse_than_second"] = {
        k: {"count": len(v), "qids": v[:15]}
        for k, v in {
            "U0_ACCURACY_worse_than_C0": reg["U0_ACCURACY"],
            "U0_LITE_worse_than_C0": reg["U0_LITE"],
            "C0_worse_than_AF-07d": reg["C0_vs_AF-07d"],
        }.items()
    }
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스 구조상 의도)
# ruff: noqa: B023  (sat() 는 같은 반복 안에서만 호출)
