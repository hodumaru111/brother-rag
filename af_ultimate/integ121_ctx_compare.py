"""#121 컨텍스트 기술 × AF-ULTIMATE 조합의 무료 오프라인 비교 (같은 185문항·같은 실제 파이프라인 검색 캡처·같은 지표, API·임베딩 0).
주의: 검색(청크 구성·색인)은 AF-07d 쪽 단위 색인 그대로다. #121 운영 구성(C0: 조각 청크+표 사실 색인)은 신규 임베딩이 필요해 이 비교에 넣지 못한다(별도 표기).
사용: python -m af_ultimate.integ121_ctx_compare <출력 폴더>"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate import ablate as AB
from af_ultimate.assembler import Assembler, Unit
from af_ultimate.ctx121 import adaptive_k, apply_select
from af_ultimate.relidx import RelIndex
from af_ultimate.rules import classify

ACC = {"F08", "F09", "F10", "F11", "F12", "F13"}
LITE = {"F10", "F12", "F13"}
SEL_LOW = dict(
    max_chars=250, by_rank=(1200, 800, 500)
)  # #121 lowtok 설정값(미채택: MIX-100 60.9~67.7)
SEL_MID = dict(
    max_chars=700, by_rank=(1500, 1200, 1000, 900)
)  # 완화 변형(비교용; #121 에 없는 값 — 임의 선정이 아니라 쪽 평균 길이 기준 보수적 변형)
CFG = {  # name: (AF flags, preset, post-processing)
    "U_BASE(AF-07d)": (set(), "balanced", None),
    "C121_adaptive_k": (set(), "balanced", "ak"),
    "C121_select_lowtok": (set(), "balanced", "sel_low"),
    "C121_ak+select_lowtok": (set(), "balanced", "ak+sel_low"),
    "C121_select_mid": (set(), "balanced", "sel_mid"),
    "U0_ACCURACY": (ACC, "accuracy", None),
    "U0_BALANCED": (ACC, "balanced", None),
    "U0_LITE": (LITE, "lite", None),
    "U1_LITE+select_mid": (LITE, "lite", "sel_mid"),
    "U1_BALANCED+select_mid": (ACC, "balanced", "sel_mid"),
    "U1_LITE+select_lowtok": (LITE, "lite", "sel_low"),
    "U1p_LITE+select_mid+steps": (LITE, "lite", "sel_mid_ps"),
    "U1p_BALANCED+select_mid+steps": (ACC, "balanced", "sel_mid_ps"),
    "U1_BALANCED+ak": (ACC, "balanced", "ak"),
}


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    rel = RelIndex(WORK, REPO)
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    meta_all = AB.load_meta()
    rows = []
    for q in cap["rows"]:
        meta = meta_all.get((q["set"], q["qid"]), {"cat": "?", "facts": []})
        base = [rel.ev[i] for i in q["context"] if i in rel.ev]
        cands = [rel.ev[i] for i in q["ranked"] if i in rel.ev and i not in set(q["context"])]
        subs = [s for s in (q.get("subqueries") or "").split(" | ") if s]
        queries = [q["question"]] + subs
        k = adaptive_k(len(subs))
        for name, (flags, preset, post) in CFG.items():
            units = (
                Assembler(rel, flags, preset)
                .assemble(q["question"], q["models"], base, cands)
                .units
                if flags
                else [Unit(chunk=c) for c in base]
            )
            if post and "ak" in post.split("+")[0]:
                units = units[:k]
            if post and "sel_low" in post:
                units = apply_select(units, queries, **SEL_LOW)
            if post and "sel_mid" in post:
                units = apply_select(units, queries, protect_steps=post.endswith("_ps"), **SEL_MID)
            m = AB.measure(q, units, rel, d0, meta, q["models"])
            m.update(
                {
                    "config": name,
                    "qid": q["qid"],
                    "set": q["set"],
                    "cat": meta["cat"],
                    "qtype": classify(q["question"])["type"],
                }
            )
            rows.append(m)
    by = defaultdict(list)
    for r in rows:
        by[r["config"]].append(r)
    base_by = {r["qid"] + r["set"]: r for r in by["U_BASE(AF-07d)"]}
    summ = {}
    reg = []
    for name, rs in by.items():
        n = len(rs)
        s = {
            "n": n,
            "tok_est_per_q": round(sum(r["tok_est"] for r in rs) / n, 1),
            "hit_core": sum(r["hit_core"] for r in rs),
            "full_core": sum(r["full_core"] for r in rs),
            "fact_hit": round(
                sum(r["fact_hit"] for r in rs) / max(sum(r["facts_n"] for r in rs), 1), 4
            ),
            "key_fact_cov": round(
                sum(r["kf_cov"] for r in rs) / max(sum(r["kf_n"] for r in rs), 1), 4
            ),
            "steps_hit": f"{sum(r['steps_hit'] for r in rs)}/{sum(r['steps_n'] for r in rs)}",
            "leak_units": sum(r["leak_units"] for r in rs),
        }
        lost = [
            r
            for r in rs
            if (r["fact_hit"] < base_by[r["qid"] + r["set"]]["fact_hit"])
            or (r["kf_cov"] < base_by[r["qid"] + r["set"]]["kf_cov"])
            or (r["steps_hit"] < base_by[r["qid"] + r["set"]]["steps_hit"])
            or (base_by[r["qid"] + r["set"]]["hit_core"] and not r["hit_core"])
            or (base_by[r["qid"] + r["set"]]["full_core"] and not r["full_core"])
        ]
        s["questions_with_regression_vs_base"] = len(lost)
        s["regression_qids"] = [r["qid"] for r in lost][:12]
        summ[name] = s
        for r in lost:
            reg.append(
                {
                    "config": name,
                    "qid": r["qid"],
                    "set": r["set"],
                    "cat": r["cat"],
                    "qtype": r["qtype"],
                }
            )
    (out / "ctx_compare.json").write_text(
        json.dumps(
            {
                "basis": "AF-07d 쪽 단위 색인 검색 캡처 185문항(개발 검증셋, 독립 홀드아웃 아님); 지표는 진단값이며 Answer/Evidence 정확도가 아님",
                "configs": summ,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    with open(out / "ctx_compare_regressions.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["config", "qid", "set", "cat", "qtype"])
        w.writeheader()
        w.writerows(reg)
    for k, v in summ.items():
        print(
            f"{k:26s} tok={v['tok_est_per_q']:7} hit={v['hit_core']} full={v['full_core']} fact={v['fact_hit']} kf={v['key_fact_cov']} steps={v['steps_hit']} leak={v['leak_units']} reg_q={v['questions_with_regression_vs_base']}"
        )


if __name__ == "__main__":
    main(sys.argv[1])

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
