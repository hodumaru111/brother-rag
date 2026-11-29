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


class EvalIntegrityError(ValueError):
    """평가 집계의 무결성 위반(누락·중복·미채점·계약 불일치). 정상 완료 점수를 발행하지 않는다."""


class DuplicateRecordError(EvalIntegrityError):
    """records.jsonl 에 같은 qid 가 둘 이상 있다."""


class RecordSchemaError(EvalIntegrityError):
    """records.jsonl 행이 최소 스키마(qid·status)를 만족하지 않는다."""


def read_records(run_dir: Path) -> tuple[dict[str, dict], list[str]]:
    """(qid → 기록(같은 qid 는 마지막 값), 중복된 qid 목록(중복 횟수만큼)). 행 스키마(qid·status)를 검사한다."""
    f = Path(run_dir) / "records.jsonl"
    if not f.exists():
        raise FileNotFoundError(f"records.jsonl 없음: {run_dir}")
    out: dict[str, dict] = {}
    dups: list[str] = []
    for n, ln in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
        if not ln.strip():
            continue
        r = json.loads(ln)
        if not isinstance(r, dict) or not isinstance(r.get("qid"), str) or "status" not in r:
            raise RecordSchemaError(f"{f}:{n} 행에 qid·status 가 없다")
        if r["qid"] in out:
            dups.append(r["qid"])
        out[r["qid"]] = r
    return out, dups


def load_records(run_dir: Path, *, strict: bool = False) -> dict[str, dict]:
    """기본(strict=False)은 기존 동작(같은 qid 는 마지막 값). strict=True 면 중복 qid 를 DuplicateRecordError 로 거부한다."""
    recs, dups = read_records(run_dir)
    if strict and dups:
        raise DuplicateRecordError(f"{run_dir}: 중복 qid {sorted(set(dups))}")
    return recs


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
