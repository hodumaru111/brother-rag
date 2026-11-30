"""필수 근거의 단계별 손실 분석 (Evidence Matrix 의 실행 기록 버전, API 호출 없음).

    python -m exp_day5.suff_funnel --eval <eval.jsonl> --run <run 폴더> [--grade-cache .cache/suff/grade_cache.jsonl] [--out out.json]

필수 근거 단위 = 문항의 key_facts 각각. 숫자가 있는 사실만 '원문 문자열이 청크 본문에 있는가'를 결정적으로 판정한다(숫자 없는 사실은 표현이
다양해 판정하지 않고 'untestable' 로 둔다 — 충분 문맥 자동 판정기(Sufficient Context 의 autorater) 로 따로 본다).
단계: 검색 후보(search_ranked 상위 20) → 모델 필터 뒤 후보(candidates) → 최종 컨텍스트(context + extra_rows) → 답변(의미 채점 캐시) → 인용(정답 쪽).
extra_rows 는 파이프라인에서 질문 관련 줄만 max_chars 로 줄여 넣는다(기록에는 줄인 본문이 없음). 본문이 300자를 넘는 보충 칸에서만 발견된 사실은
'trimmed_risk' 로 표시한다. gold·정답 문장은 분석에만 쓴다.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from .llm_grade import _key, grade_identity, legacy_row_usable, load_grade_cache
from .suff_audit import MODEL_CODE, NUM, load_eval, load_records

ROOT = Path(__file__).resolve().parents[1]


def load_chunks(paths: list[Path]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in paths:
        for ln in Path(p).read_text(encoding="utf-8").splitlines():
            if ln.strip():
                c = json.loads(ln)
                out[c["chunk_id"]] = c["text"]
    return out


def numeric_tokens(fact: str) -> list[str]:
    return [t.replace(",", "") for t in NUM.findall(MODEL_CODE.sub(" ", fact))]


def present(fact: str, texts: list[str]) -> bool | None:
    toks = numeric_tokens(fact)
    if not toks:
        return None
    body = " ".join(texts).replace(",", "")
    return all(t in body for t in toks)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, action="append", required=True)
    ap.add_argument("--grade-cache", type=Path, default=ROOT / ".cache/suff/grade_cache.jsonl")
    ap.add_argument(
        "--judge-model",
        default="",
        help="새 형식 채점 캐시 조회용 판정 모델명(채점 계약 지문에 포함). 비우면 모델명이 빈 계약만 조회한다",
    )
    ap.add_argument(
        "--legacy-cache",
        action="store_true",
        help="옛 형식(질문+답변 키) 채점 캐시 행도 읽는다(역사적 진단 전용, PARSE_FAIL 행은 항상 제외)",
    )
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    items = load_eval(a.eval)
    recs = load_records(a.run)
    sub = (
        next(p for p in a.run.iterdir() if p.is_dir())
        if not (a.run / "trace.jsonl").exists()
        else a.run
    )
    trace = {}
    tf = sub / "trace.jsonl"
    if tf.exists():
        for ln in tf.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                t = json.loads(ln)
                trace[t["qid"]] = t
    store = load_chunks(a.chunks)
    cache, legacy_cache = load_grade_cache(a.grade_cache)
    fun = Counter()
    rows = {}
    for qid, it in items.items():
        if qid not in recs or not it["answerable"]:
            continue
        tr = trace.get(qid, {})
        rec = recs[qid]
        facts = it.get("key_facts") or []
        stages = {
            "search": [store.get(c, "") for c in tr.get("search_ranked", [])],
            "cand": [store.get(c, "") for c in tr.get("candidates", [])],
            "ctx": [store.get(c, "") for c in tr.get("context", [])],
        }
        extra_ids = [c for c in tr.get("extra_rows", []) if c not in tr.get("context", [])]
        stages["ctx"] += [store.get(c, "") for c in extra_ids]
        gr = None
        if rec["status"] == "answered":
            ans = rec.get("answer", "")
            gr = cache.get(grade_identity(it, ans, model=a.judge_model))
            if gr is None and a.legacy_cache:
                old = legacy_cache.get(_key(it["question"], ans))
                gr = old if legacy_row_usable(old, len(facts)) else None
        fact_rows = []
        for i, f in enumerate(facts):
            pr = {k: present(f, v) for k, v in stages.items()}
            score = (
                0.0
                if rec["status"] != "answered"
                else (gr["scores"][i] if gr and i < len(gr["scores"]) else None)
            )
            trimmed = (
                bool(pr["ctx"])
                and not present(
                    f, [store.get(c, "") for c in tr.get("context", []) if c not in extra_ids]
                )
                and any(len(store.get(c, "")) > 300 for c in extra_ids)
            )
            fact_rows.append({"fact": f, **pr, "answer_score": score, "trimmed_risk": trimmed})
            if pr["ctx"] is None:
                fun["untestable"] += 1
                continue
            fun["testable"] += 1
            fun["in_search"] += bool(pr["search"])
            fun["in_cand"] += bool(pr["cand"])
            fun["in_ctx"] += bool(pr["ctx"])
            if score is not None:
                fun["answered_ok"] += score == 1.0
                if pr["ctx"] and score < 1.0:
                    fun["GEN_LOSS(ctx 에 있는데 답변 누락·오답)"] += 1
                elif not pr["ctx"] and pr["cand"]:
                    fun["ASSEMBLY_LOSS(후보엔 있는데 최종 탈락)"] += 1
                elif not pr["ctx"] and pr["search"]:
                    fun["POOL_LOSS(검색 20 에 있는데 후보 탈락)"] += 1
                elif not pr["ctx"]:
                    fun["RETRIEVAL_LOSS(검색 20 에도 없음)"] += 1
        gold = {(g["document_id"], g["page"]) for g in it.get("gold_evidence", [])}

        def pages(ids):
            return {(c.split(":")[0], int(c.split(":")[1][1:])) for c in ids}

        rows[qid] = {
            "status": rec["status"],
            "facts": fact_rows,
            "gold_pages_in": {
                "search": len(gold & pages(tr.get("search_ranked", []))) / max(1, len(gold)),
                "ctx": len(gold & pages(tr.get("context", []) + extra_ids)) / max(1, len(gold)),
                "cited": len(gold & pages(rec.get("citations", []))) / max(1, len(gold)),
            },
        }
    n = len(rows)
    pg = {
        k: sum(r["gold_pages_in"][k] for r in rows.values()) / max(1, n)
        for k in ("search", "ctx", "cited")
    }
    print(
        f"정답형 {n}문항, 필수 사실 {fun['testable'] + fun['untestable']}개(숫자 판정 가능 {fun['testable']}, 불가 {fun['untestable']})"
    )
    t = max(1, fun["testable"])
    print(
        f"사실 단위 깔때기(판정 가능 {fun['testable']}개): 검색20 {fun['in_search'] / t:.2f} → 후보 {fun['in_cand'] / t:.2f} → 최종 컨텍스트 {fun['in_ctx'] / t:.2f} → 답변 정확 {fun['answered_ok'] / t:.2f}"
    )
    print(
        f"쪽 단위(정답 쪽 평균 포함률): 검색20 {pg['search']:.2f} → 최종 컨텍스트 {pg['ctx']:.2f} → 인용 {pg['cited']:.2f}"
    )
    for k in sorted(k for k in fun if "_LOSS" in k):
        print(f"  손실 유형 {k}: {fun[k]}")
    if a.out:
        a.out.write_text(
            json.dumps(
                {"funnel": dict(fun), "pages": pg, "per_q": rows}, ensure_ascii=False, indent=1
            ),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
