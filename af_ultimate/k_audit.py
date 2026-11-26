"""적응형 K 상한·생성 근거(Context) 예산 감사 — 무료 오프라인(API·임베딩 0). r_study run 결과(run_*.json)를 다시 읽기만 한다.

사용: python -m af_ultimate.k_audit <r_study 출력 폴더> [출력 json]
- 단계별 개수(문항별): 설정 kmax · 파이프라인 주 근거 수(k_final) · 모델 필터 뒤 후보 수 · 검색 순위 길이(상위 20 상한) ·
  재정렬 입력 수 · 문서별 보강 근거 수 · 보충 칸(사양 행) 수 · 고유 ID 수 · 최종 생성 근거 수·글자·추정 토큰. 실제 공급자 토큰은 오프라인에 없음(null).
- 적응형 K 후보 비교(같은 run, 같은 순서):
  A0 기존 r_adaptive(상한=생성 근거 전체 길이, 보충 칸을 주 근거처럼 뒤에서 자름, C0 보충 칸 전문)
  A1 주 근거에만 적응형 K(상한 8), 보충 칸 유지·따로 집계
  A2 A1 + 보충 칸이 남긴 주 근거와 사실 원자가 모두 겹치면 제외(선택적 중복 제거)
  A3 A1 + 필수 근거 보존: 질문 모델·질문 숫자가 남긴 근거에 없고 잘린 주 근거에 있으면 그 근거를 되살림(사유 기록, 상한 8 안)
  A4 A3 + 질문 유형별 최소 K(사양 3 / 비교·복합 5 / 절차·문제해결 6 / 일반 8)
규칙은 질문 문장·모델 코드·숫자만 쓴다(Gold·qid 미사용). 정답 근거·핵심 사실은 채점(지표)에만 쓴다.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from af_ultimate import ablate as AB
from af_ultimate import evalsets
from af_ultimate.assembler import Unit
from af_ultimate.r_adaptive import KMAX, choose_k
from af_ultimate.r_study import REPO, WORK, units_c0
from af_ultimate.relidx import RelIndex
from af_ultimate.rules import classify
from af_ultimate.text import fact_atoms, nlines

THETA, KMIN = 0.6, 5  # #125 R3-ADAPT-RR 과 같은 값(개발셋에서 고른 값 — 과적합 가능성 그대로)
TYPE_KMIN = {"spec": 3, "compare": 5, "complex": 5, "howto": 6, "troubleshoot": 6, "general": 8}
NUM = re.compile(r"\d+(?:\.\d+)?")


def legacy_units(r, data, rel, store):
    """A0: 이전 r_adaptive 의 생성 근거 = trace.context 전부(보충 칸도 전문), 순서 그대로."""
    get = rel.ev.get if data == "AF" else store.get
    return [Unit(chunk=get(i)) for i in r["context"] if get(i)]


def split(r, data, rel, store, S):
    us = (
        units_c0(r, store, S)
        if data == "C0"
        else [Unit(chunk=rel.ev[i]) for i in r["context"] if i in rel.ev]
    )
    return [u for u in us if u.origin != "extra_row"], [u for u in us if u.origin == "extra_row"]


def protect(question, models, main, k):
    """A3: 남긴 근거(main[:k])에 질문 모델·질문 숫자가 없는데 잘린 근거에 있으면 처음 것을 되살린다."""
    kept, extra, why = list(main[:k]), [], []
    text = lambda us: "\n".join(u.chunk.text for u in us)  # noqa: E731
    needs = [("model", m) for m in models] + [
        ("number", x)
        for x in dict.fromkeys(NUM.findall(re.sub(r"(DCP|MFC|HL)-\w+", " ", question)))
    ]
    for kind, tok in needs:
        if tok in text(kept + extra):
            continue
        hit = next((u for u in main[k:] if u not in extra and tok in u.chunk.text), None)
        if hit is not None:
            extra.append(hit)
            why.append(f"{kind}:{tok}")
    order = {id(u): n for n, u in enumerate(main)}
    return sorted(kept + extra, key=lambda u: order[id(u)]), why


def dedup_supp(kept, supp):
    """A2: 보충 칸의 사실 원자가 남긴 주 근거에 모두 있으면 뺀다(같은 쪽이라도 다른 사실이면 유지)."""
    have = set()
    for u in kept:
        have |= fact_atoms(u.chunk.text)
    out, dropped = [], 0
    for u in supp:
        a = fact_atoms(u.chunk.text)
        if a and a <= have:
            dropped += 1
        else:
            out.append(u)
    return out, dropped


def variants(r, q, data, rel, store, S):
    models = q["models"]
    main, supp = split(r, data, rel, store, S)
    texts = [u.chunk.text for u in main]
    res = {}
    leg = legacy_units(r, data, rel, store)
    k0 = choose_k(r["question"], models, [u.chunk.text for u in leg], KMIN, len(leg), THETA)
    res["A0"] = dict(final=leg[:k0], selected_k=k0, supp=0, why=[])
    k1 = choose_k(r["question"], models, texts, KMIN, min(KMAX, len(main)), THETA)
    res["A1"] = dict(final=main[:k1] + supp, selected_k=k1, supp=len(supp), why=[])
    s2, dropped = dedup_supp(main[:k1], supp)
    res["A2"] = dict(
        final=main[:k1] + s2,
        selected_k=k1,
        supp=len(s2),
        why=[f"supp_dedup:{dropped}"] if dropped else [],
    )
    kept3, why3 = protect(r["question"], models, main, k1)
    res["A3"] = dict(final=kept3 + supp, selected_k=len(kept3), supp=len(supp), why=why3)
    kmin4 = TYPE_KMIN[classify(r["question"])["type"]]
    k4 = choose_k(r["question"], models, texts, min(kmin4, KMAX), min(KMAX, len(main)), THETA)
    kept4, why4 = protect(r["question"], models, main, k4)
    res["A4"] = dict(final=kept4 + supp, selected_k=len(kept4), supp=len(supp), why=why4)
    return res, main, supp


def dup_rate(units):
    """같은 줄이 두 근거 이상에 들어간 비율(Parent-Child·겹침 조각 중복)."""
    c = Counter(ln for u in units for ln in set(nlines(u.chunk.text)))
    return (sum(1 for v in c.values() if v > 1) / len(c)) if c else 0.0


def rank_metrics(rows, key):
    from af_ultimate.r_study import first_gold_rank, page

    out = {}
    for k in (3, 5, 8, 10):
        out[f"hit@{k}"] = sum(
            any(
                page(c) in {tuple(g) for grp in r["groups"] for g in grp}
                for c in (r.get(key) or [])[:k]
            )
            for r in rows
        )
    ranks = [first_gold_rank((r.get(key) or [])[:20], r["groups"]) for r in rows]
    out["mrr@20"] = round(sum(1 / x for x in ranks if x) / max(len(rows), 1), 4)
    return out


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def main(folder, dest=None):
    from af_ultimate.ctx121 import load_select
    from brag.generate.store import ChunkStore

    folder = Path(folder)
    meta_run = json.loads((folder / "run_meta.json").read_text(encoding="utf-8"))
    rel = RelIndex(WORK, REPO)
    S = load_select()
    store = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
    meta_all = AB.load_meta()
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in cap["rows"]}
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    res = {
        "run": {k: meta_run.get(k) for k in ("reranker", "eval_profile", "items", "items_digest")},
        "profile_now": evalsets.profile_name(),
        "theta": THETA,
        "kmin": KMIN,
        "configured_kmax": KMAX,
        "stages": {},
        "ranking": {},
        "variants": {},
        "per_question": [],
    }
    for data, run in (("C0", "C0_k8"), ("AF", "AF_k8"), ("C0", "C0_k5"), ("AF", "AF_k5")):
        rows = json.loads((folder / f"run_{run}.json").read_text(encoding="utf-8"))
        st = defaultdict(list)
        for r in rows:
            main, supp = split(r, data, rel, store, S)
            fin = main + supp
            st["k_final(pipeline)"].append(r.get("k_final"))
            st["candidates_after_model_filter"].append(r.get("n_candidates"))
            st["search_ranked_len(top20 cap)"].append(len(r.get("search_ranked") or []))
            st["reranked_count"].append(
                min(r.get("n_candidates") or 0, 20) if r.get("rr_status") == "ok" else 0
            )
            st["coverage_added"].append(
                len(r["coverage_added"]) if r.get("coverage_added") is not None else None
            )
            st["supplemental_rows"].append(len(supp))
            st["trace_context_ids"].append(len(r["context"]))
            st["unique_context_ids"].append(len(set(r["context"])))
            st["final_context_count"].append(len(fin))
            st["final_context_chars"].append(sum(len(u.chunk.text) for u in fin))
            st["estimated_context_tokens"].append(
                round(sum((len(u.chunk.text) + AB.HDR) * AB.TPC for u in fin))
            )
            st["over_kmax(reason=supplemental_rows)"].append(
                int(len(fin) > KMAX and len(main) <= KMAX)
            )
            st["main_over_kmax(defect)"].append(int(len(main) > KMAX))
        summ = {}
        for k, v in st.items():
            vv = [x for x in v if x is not None]
            summ[k] = (
                {
                    "mean": round(sum(vv) / len(vv), 2),
                    "max": max(vv),
                    "p90": pct(vv, 0.9),
                    "sum": sum(vv),
                }
                if vv
                else "UNAVAILABLE(이전 run 에 기록 없음)"
            )
        summ["actual_input_tokens"] = summ["actual_output_tokens"] = (
            "UNAVAILABLE(오프라인, 공급자 usage 없음)"
        )
        res["stages"][run] = summ
        res["ranking"][run] = {
            "search_ranked": rank_metrics(rows, "search_ranked"),
            "final_ranked": rank_metrics(rows, "ranked"),
        }
        if not run.endswith("k8"):
            continue
        agg = defaultdict(lambda: defaultdict(float))
        sizes = defaultdict(list)
        perq = defaultdict(dict)
        whys = defaultdict(Counter)
        for r in rows:
            key = (r["set"], r["qid"])
            q = byq[key]
            meta = meta_all.get(key, {"cat": "?", "facts": []})
            vs, main, supp = variants(r, q, data, rel, store, S)
            for name, v in vs.items():
                m = AB.measure(q, v["final"], rel, d0, meta, q["models"])
                a = agg[name]
                for k in (
                    "hit_any",
                    "full_any",
                    "fact_hit",
                    "facts_n",
                    "kf_cov",
                    "kf_n",
                    "steps_hit",
                    "steps_n",
                    "tok_est",
                ):
                    a[k] += m[k]
                a["n"] += 1
                a["selected_k"] += v["selected_k"]
                a["selected_over_kmax"] += v["selected_k"] > KMAX
                a["final_over_kmax"] += len(v["final"]) > KMAX
                a["final_count"] += len(v["final"])
                a["dup"] += dup_rate(v["final"])
                sizes[name].append(m["tok_est"])
                perq[name][key] = (
                    m["hit_any"],
                    m["full_any"],
                    m["kf_cov"],
                    m["steps_hit"],
                    m["fact_hit"],
                )
                for w in v["why"]:
                    whys[name][w.split(":")[0]] += 1
        out = {}
        for name, a in agg.items():
            n = a["n"]
            reg = Counter()
            for key, b in perq[name].items():
                base = perq["A1"][key]
                for i, lab in enumerate(("hit", "full", "key_fact", "steps", "fact")):
                    reg[f"{lab}_worse_vs_A1"] += b[i] < base[i]
                    reg[f"{lab}_better_vs_A1"] += b[i] > base[i]
            out[name] = {
                "n": int(n),
                "hit(OR)": int(a["hit_any"]),
                "full(AND)": int(a["full_any"]),
                "gold_drop_rate_full": round(1 - a["full_any"] / n, 4),
                "fact": round(a["fact_hit"] / max(a["facts_n"], 1), 4),
                "key_fact": round(a["kf_cov"] / max(a["kf_n"], 1), 4),
                "steps": f"{int(a['steps_hit'])}/{int(a['steps_n'])}",
                "mean_selected_k": round(a["selected_k"] / n, 2),
                "selected_k_over_kmax_q": int(a["selected_over_kmax"]),
                "mean_final_context": round(a["final_count"] / n, 2),
                "final_over_kmax_q": int(a["final_over_kmax"]),
                "dup_line_rate": round(a["dup"] / n, 4),
                "tok_mean": round(a["tok_est"] / n, 1),
                "tok_max": max(sizes[name]),
                "tok_p90": pct(sizes[name], 0.9),
                "reasons": dict(whys[name]),
                **dict(reg),
            }
        res["variants"][data] = out
        for key in perq["A1"]:
            res["per_question"].append(
                {"data": data, "set": key[0], "qid": key[1],
                 **{nm: list(map(float, perq[nm][key])) for nm in perq}}
            )  # fmt: skip
    if dest:
        Path(dest).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        json.dumps(
            {k: v for k, v in res.items() if k != "per_question"}, ensure_ascii=False, indent=1
        )
    )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
