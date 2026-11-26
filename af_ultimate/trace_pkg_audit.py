"""B 트레이스 패키지(B_PR123_125_TRACE_PKG) 분석 — 패키지 파일과 기존 청크·근거 전용 단위 본문(ID 연결)만 읽는다(API·임베딩 0).
사용: python -m af_ultimate.trace_pkg_audit <패키지 폴더(압축 해제)> [출력 json]   (AF_EVAL_PROFILE=P44, AF_WORK 설정)
- 본문을 찾지 못한 ID 는 unresolved 로 세고 사실 회수 실패로 세지 않는다.
- 핵심 사실 회수·정답 쪽 포함은 평가셋 Gold 로 채점하는 지표이며 생성 정확도가 아니다(점수는 B 채점기 값 그대로 인용)."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from af_ultimate import ablate as AB
from af_ultimate import evalsets
from af_ultimate.assembler import Unit
from af_ultimate.r_study import REPO, WORK
from af_ultimate.relidx import RelIndex
from af_ultimate.text import norm


def L(p):
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def pid(cid):
    """패키지 ID 'laser_ko:p0623:2003' → (문서, 쪽)."""
    d, p, _ = cid.rsplit(":", 2)
    return d, int(p[1:])


class Ctx:
    def __init__(self):
        self.rel = RelIndex(WORK, REPO)
        self.by = dict(self.rel.ev)
        eo, amb = self.rel.evidence_only_index()
        self.by.update({k: v for k, v in eo.items() if k not in amb})
        self.items = {i["qid"]: i for i in evalsets.load_items()[0]}
        self.meta = {k[1]: v for k, v in evalsets.load_meta().items()}
        self.d0 = {}
        for ln in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
            c = json.loads(ln)
            self.d0[(c["document_id"], c["page_start"])] = c["text"]

    def units(self, ids):
        return [Unit(chunk=self.by[i]) for i in ids if i in self.by], [
            i for i in ids if i not in self.by
        ]

    def measure(self, qid, ids):
        it = self.items.get(qid)
        us, unres = self.units(ids)
        if not it:
            return None
        m = AB.measure({"groups": it["groups"]}, us, self.rel, self.d0, self.meta[qid], [])
        return {
            "hit": m["hit_any"], "full": m["full_any"], "kf": f"{m['kf_cov']}/{m['kf_n']}",
            "kf_miss": [f for f in self.meta[qid]["facts"] if not AB.kf_covered(f, norm("\n".join(u.chunk.text for u in us)).translate(AB._INV))],
            "units": len(ids), "unresolved": len(unres), "chars": sum(len(u.chunk.text) for u in us),
        }  # fmt: skip

    def holders(self, qid, ids_pool):
        """풀(검색 순위 후보) 안에서 핵심 사실을 담은 근거와 그 순위."""
        out = []
        for f in self.meta[qid]["facts"]:
            for n, cid in enumerate(ids_pool, 1):
                c = self.by.get(cid)
                if c and AB.kf_covered(f, norm(c.text).translate(AB._INV)):
                    out.append((f, n, cid))
                    break
        return out


def main(pkg, dest=None):
    pkg = Path(pkg)
    cx = Ctx()
    r3 = {r["qid"]: r for r in L(pkg / "01_R3-ADAPT-RR_per_question.jsonl")}
    u1 = {r["qid"]: r for r in L(pkg / "04_AF-U1-LITE-SEL_per_question.jsonl")}
    res = {
        "profile": evalsets.profile_name(),
        "cases": {},
        "r3_vs_u1": [],
        "top10": [],
        "fmt": [],
        "qsg": {},
    }
    ctxkey = "af_ultimate_context(최종 선택·조립)"
    for qid, r in r3.items():
        u = u1[qid]
        m3, mu = cx.measure(qid, r["trace"][ctxkey]), cx.measure(qid, u["trace"][ctxkey])
        row = {
            "qid": qid, "answer": (r["answer_score"], u["answer_score"]),
            "status": (r["status"], u["status"]), "selected_k": (r["trace"]["selected_k"], u["trace"]["selected_k"]),
            "ctx": (m3, mu), "tokens_in": (r["tokens_in"], u["tokens_in"]),
        }  # fmt: skip
        res["r3_vs_u1"].append(row)
    # 문항 ID 하드코딩 금지: R3 가 만점이 아닌 문항(오답·부분 점수)을 규칙으로 선택한다
    for qid in sorted(q for q, r in r3.items() if q in u1 and (r["answer_score"] or 0) < 1.0):
        r, u = r3[qid], u1[qid]
        pool3 = r["trace"]["candidates"]
        res["cases"][qid] = {
            "R3_ctx": cx.measure(qid, r["trace"][ctxkey]),
            "U1_ctx": cx.measure(qid, u["trace"][ctxkey]),
            "R3_pre_assembly_ctx(8)": cx.measure(qid, r["trace"]["retrieved_context(검색 상위, 조립 전)"]),
            "fact_holders_in_R3_candidates(fact,rank,id)": cx.holders(qid, pool3),
            "fact_holders_in_U1_context(fact,rank,id)": cx.holders(qid, u["trace"][ctxkey]),
            "R3_final_ids": r["trace"][ctxkey],
            "U1_final_ids": u["trace"][ctxkey],
            "R3_cited": r["citations"], "U1_cited": u["citations"],
        }  # fmt: skip
    for r in L(pkg / "03_R2-TOP10_improved_vs_BAL-RR_and_TOP8.jsonl"):
        added = r["added_context_in_top10"]
        res["top10"].append({
            "qid": r["qid"], "vs": r["vs"], "answer": r["answer_score"], "added": len(added),
            "added_gold_pages": r["added_gold_pages"],
            "added_units_holding_key_fact": cx.holders(r["qid"], added) if r["qid"] in cx.meta else "UNMEASURED(문항 평가셋 밖)",
        })  # fmt: skip
    for r in L(pkg / "05_FMT20_H08_H09_H10.jsonl"):
        gold = {(g.split(":")[0], int(g.split(":p")[1])) for g in r["gold_pages"]}
        top = r["retrieved_top10"]
        res["fmt"].append({
            "arm": r["arm"], "qid": r["qid"], "fmt": r["required_format"], "score": r["score"], "fact": r["fact"],
            "format_ok": r["format_ok"], "status": r["status"],
            "gold_page_in_top10": any(pid(c) in gold for c in top),
            "gold_page_rank": next((n for n, c in enumerate(top, 1) if pid(c) in gold), None),
            "key_facts": r["key_facts"], "gold_pages": r["gold_pages"],
        })  # fmt: skip
    q = L(pkg / "06_QSG_improved_vs_k5mx.jsonl")
    res["qsg"] = {
        "rows": len(q),
        "arms": dict(Counter(r["arm"] for r in q)),
        "gold_qsg_page_in_top10": {
            arm: sum(any(pid(c) in {(g.split(":")[0], int(g.split(":p")[1])) for g in r["gold_pages"]} for c in r[arm]["retrieved_top10"]) for r in q if r["arm"] == arm)
            for arm in {r["arm"] for r in q}
        },
        "k5_mx_gold_in_top10": sum(any(pid(c) in {(g.split(":")[0], int(g.split(":p")[1])) for g in r["gold_pages"]} for c in r["k5_mx"]["retrieved_top10"]) for r in q),
        "qids": sorted({r["qid"] for r in q}),
    }  # fmt: skip
    if dest:
        Path(dest).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return res


if __name__ == "__main__":
    r = main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(r, ensure_ascii=False, indent=1)[:12000])
