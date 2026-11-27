"""성능 하락 원인 감사용 통합 재채점 (결정적 대리 지표, 생성·채점 API 호출 없음).

기존 실행 기록(records.jsonl)을 같은 기준으로 다시 채점한다. 공식 점수도, 11/24 DEV40 사실별 의미 채점(1/0.5/0)도 아니다.
- Answer 대리: 정답형은 key_facts 각각의 충족도 평균(숫자가 있는 사실은 그 숫자들이 답변에 모두 있으면 충족, 숫자가 없으면 공백 무시 부분 문자열).
  부당 거부는 0. 근거 없음 문항은 insufficient_evidence 면 1, 답변하면 0.
- Evidence 대리: 정답형에서 gold_evidence 쪽(문서, 쪽) 중 실제 인용한 비율(AND). 거부면 0. (QSG 대체 근거·의미 지지 판정은 반영하지 않는다)
- Composite 대리: 100 × (0.7 × Answer + 0.3 × Evidence). Answer 는 전체 문항(근거 없음 포함), Evidence 는 정답형 기준.
- 숫자 없는 key_facts 는 표현 차이에 약하다(과소 평가). 같은 채점기로 비교하는 용도다.
"""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

MODEL_CODE = re.compile(r"[A-Z]{2,4}-?[A-Z]?\d{3,4}[A-Z]*")
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def load_eval(p: Path) -> dict[str, dict]:
    return {
        r["qid"]: r
        for r in (
            json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()
        )
    }


def load_records(run_dir: Path) -> dict[str, dict]:
    f = Path(run_dir) / "records.jsonl"
    return {
        r["qid"]: r
        for r in (json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip())
    }


def fact_hit(kf: str, answer: str) -> float:
    ans = (answer or "").replace(",", "")
    toks = [t.replace(",", "") for t in NUM.findall(MODEL_CODE.sub(" ", kf))]
    if toks:
        return 1.0 if all(t in ans for t in toks) else sum(t in ans for t in toks) / len(toks) * 0.5
    return 1.0 if compact(kf) in compact(answer) else 0.0


def cited_pages(rec: dict) -> set[tuple[str, int]]:
    out = set()
    for c in rec.get("citations", []):
        doc, p, _ = c.split(":")
        out.add((doc, int(p[1:])))
    return out


def score_item(item: dict, rec: dict | None) -> dict:
    if rec is None:
        return {"answer": None, "evidence": None, "status": "missing"}
    refused = rec["status"] == "insufficient_evidence"
    if not item["answerable"]:
        return {"answer": 1.0 if refused else 0.0, "evidence": None, "status": rec["status"]}
    if refused or rec["status"] != "answered":
        return {"answer": 0.0, "evidence": 0.0, "status": rec["status"]}
    kfs = item.get("key_facts") or []
    a = statistics.mean(fact_hit(k, rec.get("answer", "")) for k in kfs) if kfs else None
    gold = {(g["document_id"], g["page"]) for g in item.get("gold_evidence", [])}
    e = len(gold & cited_pages(rec)) / len(gold) if gold else None
    return {"answer": a, "evidence": e, "status": rec["status"]}


def usage(rec: dict) -> tuple[int, int, float]:
    calls = rec.get("llm_calls", [])
    return (
        sum(c.get("input_tokens", 0) for c in calls),
        sum(c.get("output_tokens", 0) for c in calls),
        sum(c.get("cost_usd", 0.0) for c in calls),
    )


def summarize(items: dict, recs: dict, by_category: bool = True) -> dict:
    per = {q: score_item(it, recs.get(q)) for q, it in items.items() if q in recs}

    def agg(keys):
        a = [per[k]["answer"] for k in keys if per[k]["answer"] is not None]
        ans_keys = [k for k in keys if items[k]["answerable"]]
        e = [per[k]["evidence"] for k in ans_keys if per[k]["evidence"] is not None]
        A = statistics.mean(a) if a else None
        E = statistics.mean(e) if e else None
        return {
            "n": len(keys),
            "answer": None if A is None else round(A, 3),
            "evidence": None if E is None else round(E, 3),
            "composite": None if A is None or E is None else round(100 * (0.7 * A + 0.3 * E), 1),
            "unjust_refusal": sum(per[k]["status"] == "insufficient_evidence" for k in ans_keys),
        }

    keys = list(per)
    out = {"all": agg(keys)}
    if by_category:
        cats = defaultdict(list)
        for k in keys:
            cats[items[k].get("category", "?")].append(k)
        out["by_category"] = {c: agg(v) for c, v in sorted(cats.items())}
    tin = sum(usage(recs[k])[0] for k in keys)
    tout = sum(usage(recs[k])[1] for k in keys)
    out["tokens"] = {"in": tin, "out": tout, "per_q": round((tin + tout) / max(1, len(keys)))}
    out["per"] = per
    return out
