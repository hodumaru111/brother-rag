# ruff: noqa
"""D0/D1/D2 BM25 비교 (API 없음). 프로젝트 BM25Retriever + 모델 필터(in_scope_codes) 그대로, 토큰화만 캐시."""

import os
import sys, json, csv, re, time, hashlib
from pathlib import Path
from collections import defaultdict

REPO = Path(
    os.environ.get("AF_REPO") or Path(__file__).resolve().parents[2]
)  # 저장소 루트(작업 폴더 tools/ 에 복사하면 AF_REPO 지정)
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
sys.stdout.reconfigure(encoding="utf-8")
from brag.models import in_scope_codes
from brag.retrieve.bm25 import BM25Retriever
from brag.schemas import Chunk

OUT = Path(__file__).resolve().parents[1]


def L(p):
    return [json.loads(l) for l in open(p, encoding="utf-8")]


TOK = {}


class CBM(BM25Retriever):
    def _tokenize(self, t):
        r = TOK.get(t)
        if r is None:
            r = TOK[t] = super()._tokenize(t)
        return r


def evalitems(path, label):
    return [
        {
            "set": label,
            "qid": r["qid"],
            "question": r["question"],
            "groups": [[(g["document_id"], g["page"])] for g in r["gold_evidence"]],
        }
        for r in L(path)
        if r.get("answerable", True) and r.get("gold_evidence")
    ]


def mock100(path):
    items = []
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        if r["유형"] == "근거 없음" or not r["기대 근거"].strip():
            continue
        groups = []
        for grp in r["기대 근거"].split(" + "):
            alts = [
                ("inkjet_ko" if d == "잉크젯" else "laser_ko", int(p))
                for d, p in re.findall(r"(잉크젯|레이저) (\d+)쪽", grp)
            ]
            if alts:
                groups.append(alts)
        if groups:
            items.append(
                {"set": "MOCK100", "qid": r["문항"], "question": r["질문"], "groups": groups}
            )
    return items


from af_ultimate import (
    evalsets,
)  # 평가셋 경로·해시·프로필(AF_EVAL_PROFILE, AF_EVAL_DIR, AF_MOCK100_CSV)

items, SETKIND = evalsets.load_items()
print(
    {s: sum(i["set"] == s for i in items) for s in dict.fromkeys(i["set"] for i in items)},
    len(items),
)
CORP = {
    "D0": OUT / "D0-baseline/chunks.jsonl",
    "D1": OUT / "D1-selective/chunks.jsonl",
    "D2": OUT / "D2-parent-child/chunks.jsonl",
    "REF_H1_as_is": OUT / "reports/ref_h1_as_is_chunks.jsonl",
    "SANITY_v0_1099": REPO / "data/processed/chunks.jsonl",
}
if os.environ.get("AF_SANITY_PC_CHUNKS"):  # (선택) 별도 실험 말뭉치
    CORP["SANITY_PC_1137"] = Path(os.environ["AF_SANITY_PC_CHUNKS"])
KS = (1, 3, 5, 8)


def covers(h, g):
    return h.document_id == g[0] and h.page_start <= g[1] <= h.page_end


rows = []
per = {}
for name, path in CORP.items():
    chunks = [Chunk.model_validate(r) for r in L(path)]
    t0 = time.time()
    bm = CBM(chunks, kiwi_multi_dict=False)
    cl = {c.chunk_id: len(c.text) for c in chunks}
    for it in items:
        models = in_scope_codes(it["question"])
        hits = bm.search(it["question"], models, len(chunks))
        allg = [g for grp in it["groups"] for g in grp]
        ranks = [h.rank for h in hits if any(covers(h, g) for g in allg)]
        d = {
            "corpus": name,
            "set": it["set"],
            "qid": it["qid"],
            "n_models": len(models),
            "n_groups": len(it["groups"]),
            "best_rank": min(ranks) if ranks else None,
        }
        for k in KS:
            top = hits[:k]
            sat = [any(covers(h, g) for h in top for g in grp) for grp in it["groups"]]
            d[f"hit{k}"] = any(sat)
            d[f"cov{k}"] = sum(sat) / len(sat)
            d[f"full{k}"] = all(sat)
        top8 = hits[:8]
        seen = set()
        dup = 0
        for h in top8:
            key = (h.document_id, h.page_start)
            dup += key in seen
            seen.add(key)
        d["dup_page_top8"] = dup
        d["gold_page_multi_top8"] = any(sum(1 for h in top8 if covers(h, g)) > 1 for g in allg)
        # 가정 분석(코드 변경 아님): 같은 (문서, 쪽)은 최상위 1개만 남기는 페이지 단위 dedup 후 지표
        seen_p = set()
        dd = []
        for h in hits:
            key = (h.document_id, h.page_start)
            if key not in seen_p:
                seen_p.add(key)
                dd.append(h)
        for k in (5, 8):
            top = dd[:k]
            sat = [any(covers(h, g) for h in top for g in grp) for grp in it["groups"]]
            d[f"hit{k}_dd"] = any(sat)
            d[f"full{k}_dd"] = all(sat)
        rk_dd = [i for i, h in enumerate(dd, 1) if any(covers(h, g) for g in allg)]
        d["best_rank_dd"] = rk_dd[0] if rk_dd else None
        d["top8"] = [h.chunk_id for h in top8]
        d["top8_chars"] = sum(cl[h.chunk_id] for h in top8)
        d["top8_chars_dd"] = sum(cl[h.chunk_id] for h in dd[:8])
        miss_docs = [
            grp[0][0] for grp in it["groups"] if not any(covers(h, g) for h in top8 for g in grp)
        ]
        d["missing_docs_top8"] = miss_docs
        per[(name, it["set"], it["qid"])] = d
        rows.append(d)
    print(name, len(chunks), "chunks", round(time.time() - t0), "s")


# 요약
def summ(rs):
    n = len(rs)
    rk = [r["best_rank"] for r in rs if r["best_rank"]]
    o = {"n": n}
    for k in KS:
        o[f"Hit@{k}"] = sum(r[f"hit{k}"] for r in rs)
    o["MRR"] = round(sum(1 / r["best_rank"] for r in rs if r["best_rank"]) / n, 4)
    for k in (5, 8):
        o[f"Recall@{k}"] = round(sum(r[f"cov{k}"] for r in rs) / n, 4)
        o[f"Full@{k}"] = sum(r[f"full{k}"] for r in rs)
    o["dup_page_top8_total"] = sum(r["dup_page_top8"] for r in rs)
    o["gold_page_multi_top8_q"] = sum(r["gold_page_multi_top8"] for r in rs)
    o["DD_Hit@5"] = sum(r["hit5_dd"] for r in rs)
    o["DD_Hit@8"] = sum(r["hit8_dd"] for r in rs)
    o["DD_Full@8"] = sum(r["full8_dd"] for r in rs)
    o["DD_MRR"] = round(sum(1 / r["best_rank_dd"] for r in rs if r["best_rank_dd"]) / n, 4)
    o["mean_top8_chars"] = round(sum(r["top8_chars"] for r in rs) / n)
    o["mean_top8_chars_dd"] = round(sum(r["top8_chars_dd"] for r in rs) / n)
    o["not_found"] = n - len(rk)
    o["mean_best_rank"] = round(sum(rk) / len(rk), 2) if rk else None
    return o


S = {}
groups = {
    "ALL": lambda r: True,
    "SELECTION": lambda r: SETKIND[r["set"]] == "selection",
    "CONSUMED_HOLDOUT": lambda r: SETKIND[r["set"]] == "consumed_holdout",
}
for c in CORP:
    S[c] = {g: summ([r for r in rows if r["corpus"] == c and f(r)]) for g, f in groups.items()}
    S[c]["by_set"] = {
        s: summ([r for r in rows if r["corpus"] == c and r["set"] == s])
        for s in dict.fromkeys(i["set"] for i in items)
    }
    S[c]["multi_model_q"] = summ([r for r in rows if r["corpus"] == c and r["n_models"] > 1])
# 문항별 변화 (D0 대비)
chg = []
for (c, s, q), d in per.items():
    if c not in ("D1", "D2"):
        continue
    b = per[("D0", s, q)]
    for k in (5, 8):
        for kind, a, bb in (
            ("hit", b[f"hit{k}"], d[f"hit{k}"]),
            ("full", b[f"full{k}"], d[f"full{k}"]),
        ):
            if a != bb:
                chg.append(
                    {
                        "corpus": c,
                        "set": s,
                        "qid": q,
                        "metric": f"{kind}@{k}",
                        "d0": a,
                        "variant": bb,
                        "d0_best_rank": b["best_rank"],
                        "var_best_rank": d["best_rank"],
                    }
                )
    if b["best_rank"] != d["best_rank"] and not any(
        x["corpus"] == c and x["qid"] == q and x["set"] == s for x in chg
    ):
        chg.append(
            {
                "corpus": c,
                "set": s,
                "qid": q,
                "metric": "best_rank",
                "d0": b["best_rank"],
                "variant": d["best_rank"],
                "d0_best_rank": b["best_rank"],
                "var_best_rank": d["best_rank"],
            }
        )
inp = {n: v.get("sha256_16") for n, v in evalsets.check()["sets"].items()}
json.dump(
    {"summary": S, "inputs_sha8": inp, "set_kind": SETKIND, "n_items": len(items)},
    open(OUT / "reports/bm25_summary.json", "w", encoding="utf-8"),
    ensure_ascii=False,
    indent=1,
)
with open(OUT / "reports/bm25_per_question.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    keys = (
        ["corpus", "set", "qid", "n_models", "n_groups", "best_rank"]
        + [f"{m}{k}" for k in KS for m in ("hit",)]
        + [
            "cov5",
            "cov8",
            "full5",
            "full8",
            "dup_page_top8",
            "gold_page_multi_top8",
            "top8_chars",
            "missing_docs_top8",
        ]
    )
    w.writerow(keys)
    for r in rows:
        w.writerow([r[k] if k != "missing_docs_top8" else "|".join(r[k]) for k in keys])
with open(OUT / "reports/bm25_changes_vs_D0.csv", "w", encoding="utf-8-sig", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(chg[0]) if chg else ["none"])
    w.writeheader()
    [w.writerow(x) for x in chg]
for c in CORP:
    print(
        c,
        json.dumps(
            {
                g: {k: v for k, v in S[c][g].items()}
                for g in ("ALL", "SELECTION", "CONSUMED_HOLDOUT")
            },
            ensure_ascii=False,
        ),
    )
print("changes", len(chg))
