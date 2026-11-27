"""생성 실행 결과 집계 (내부 근사 채점 — 공식 점수가 아니다).

    python -m exp_day5.gen_report --eval eval/day5_dev_v3.jsonl --runs d0=<run 폴더들...> d1=<...>

근사 지표
- num_recall : 정답 문장의 숫자(소수·천 단위 쉼표 제거)가 답변에 들어 있는 비율 (값 누락·오귀속 탐지용, 의미 채점 아님)
- forbid_hit : 문항의 금지 숫자(wrong_numbers)가 답변에 나온 횟수 (오귀속 탐지)
- refusal_ok : 정상 거부 문항에서 status=insufficient_evidence 인지
- cite_hit/full : 인용 청크가 정답 (문서, 쪽) 중 하나/전부를 덮는지 (청크 ID 의 쪽과 매핑)
- 토큰·비용·지연: 기록(llm_calls) 합계
LLM 심사·사람 판독을 대체하지 않는다. 숫자가 없는 판단형 문항은 num_recall 이 None 이다.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
# 정답에 포함된 숫자 중 모델 코드·규격 번호·쪽 번호처럼 값이 아닌 것은 뺀다
SKIP_CONTEXT = re.compile(r"(?:ISO|IEC|DCP|MFC|HL|TN|DR|BTD|ITU|dB)")
WRONG_NUMBERS = {  # 오귀속 함정 문항의 '답이면 안 되는' 값 (원문의 다른 열 값)
    "D5-001": ["148.5", "6.3", "7.2"],
    "D5-002": ["64"],
    "D5-005": ["16.0", "27.0"],
    "D5-006": ["30/32"],
    "D5-013": ["3.5"],
    "D5-017": [],
    "D5-018": [],
}


def gold_numbers_all(text: str) -> list[str]:
    """규격 번호 등 맥락 제외 없이 4자리 이상 숫자만 (조건·각주 문장용)."""
    return list(dict.fromkeys(m.group(0) for m in re.finditer(r"\d{4,}", text)))


def gold_numbers(text: str) -> list[str]:
    out = []
    for m in NUM.finditer(text):
        a = text[max(0, m.start() - 6) : m.start()]
        if SKIP_CONTEXT.search(a):
            continue
        out.append(m.group(0).replace(",", ""))
    return list(dict.fromkeys(out))


def load_run(d: Path) -> list[dict]:
    f = next(d.glob("*/records.jsonl"))
    return [json.loads(ln) for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]


def chunk_pages(cid: str) -> tuple[str, int]:
    doc, p, _ = cid.split(":")
    return doc, int(p[1:])


def score(items: dict, recs: list[dict]) -> dict:
    per = {}
    for r in recs:
        it = items[r["qid"]]
        ans = (r.get("answer") or "").replace(",", "")
        gn = gold_numbers(it.get("gold_answer") or "")
        nr = (sum(n in ans for n in gn) / len(gn)) if (gn and it["answerable"]) else None
        forbid = sum(w in ans for w in WRONG_NUMBERS.get(r["qid"], []))
        cites = {chunk_pages(c) for c in r.get("citations", [])}
        gold = [(g["document_id"], g["page"]) for g in it.get("gold_evidence", [])]
        cite_hit = any(c in cites for c in gold) if gold else None
        cite_full = all(c in cites for c in gold) if gold else None
        calls = r.get("llm_calls", [])
        # 측정 조건·각주 회수: 문항 conditions 문장 속 숫자(규격 번호 등)가 답변에 있는가 (규격 번호가 없으면 None)
        cond_nums = [n for c in (it.get("conditions") or []) for n in gold_numbers_all(c)]
        cr = (
            (sum(n in ans for n in cond_nums) / len(cond_nums))
            if (cond_nums and it["answerable"])
            else None
        )
        complex_q = len(gn) >= 2 or len(gold) >= 2
        per[r["qid"]] = {
            "complex": complex_q, "cond_recall": cr, "no_cite": r["status"] == "answered" and not cites,
            "status": r["status"], "num_recall": nr, "forbid": forbid, "cite_hit": cite_hit, "cite_full": cite_full,
            "in_tok": sum(c["input_tokens"] for c in calls), "out_tok": sum(c["output_tokens"] for c in calls),
            "cost": sum(c["cost_usd"] for c in calls), "lat": r["latency_ms"],
        }  # fmt: skip
    return per


def summarize(items: dict, per: dict) -> dict:
    ans = [k for k, v in items.items() if v["answerable"] and k in per]
    neg = [k for k, v in items.items() if not v["answerable"] and k in per]
    nr = [per[k]["num_recall"] for k in ans if per[k]["num_recall"] is not None]
    lat = sorted(per[k]["lat"] for k in per)
    return {
        "answerable_n": len(ans),
        "answered": sum(per[k]["status"] == "answered" for k in ans),
        "unjust_refusal": sum(per[k]["status"] == "insufficient_evidence" for k in ans),
        "num_recall_mean": round(statistics.mean(nr), 3) if nr else None,
        "num_recall_full": sum(x == 1.0 for x in nr),
        "num_recall_n": len(nr),
        "forbidden_value_hits": sum(per[k]["forbid"] for k in ans),
        "cite_hit": sum(bool(per[k]["cite_hit"]) for k in ans),
        "cite_full": sum(bool(per[k]["cite_full"]) for k in ans),
        "refusal_ok": f"{sum(per[k]['status'] == 'insufficient_evidence' for k in neg)}/{len(neg)}",
        # 내부 근사(공식 산식 100×(0.7 Answer+0.3 Evidence) 의 대리: Answer=숫자 회수 평균, Evidence=정답 쪽 전부 인용 비율). 공식 점수 아님
        "answer_proxy": round(statistics.mean(nr), 3) if nr else None,
        "evidence_proxy": round(sum(bool(per[k]["cite_full"]) for k in ans) / len(ans), 3) if ans else None,
        "composite_proxy": round(100 * (0.7 * statistics.mean(nr) + 0.3 * sum(bool(per[k]["cite_full"]) for k in ans) / len(ans)), 1) if nr and ans else None,
        "complex_full_recall": f"{sum(per[k]['num_recall'] == 1.0 for k in ans if per[k]['complex'] and per[k]['num_recall'] is not None)}/{sum(per[k]['complex'] and per[k]['num_recall'] is not None for k in ans)}",
        "cond_recall_mean": (round(statistics.mean(c), 3) if (c := [per[k]["cond_recall"] for k in ans if per[k]["cond_recall"] is not None]) else None),
        "cond_recall_n": sum(per[k]["cond_recall"] is not None for k in ans),
        "answer_min_num_recall": min(nr) if nr else None,
        "false_answers": sum(per[k]["status"] == "answered" for k in neg),
        "answered_without_citation": sum(per[k]["no_cite"] for k in per),
        "in_tok_total": sum(v["in_tok"] for v in per.values()),
        "out_tok_total": sum(v["out_tok"] for v in per.values()),
        "cost_usd": round(sum(v["cost"] for v in per.values()), 5),
        "lat_p50_ms": int(lat[len(lat) // 2]),
        "lat_p95_ms": int(lat[min(len(lat) - 1, int(len(lat) * 0.95))]),
    }  # fmt: skip


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument(
        "--runs", nargs="+", required=True, help="이름=폴더 (예: d0_r1=.cache/day5/runs/d0_r1)"
    )
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    items = {}
    for ln in a.eval.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            r = json.loads(ln)
            items[r["qid"]] = r
    result, pers = {}, {}
    for spec in a.runs:
        name, path = spec.split("=", 1)
        pers[name] = score(items, load_run(Path(path)))
        result[name] = summarize(items, pers[name])
    groups: dict[str, list[str]] = {}
    for n in pers:
        groups.setdefault(n.rsplit("_r", 1)[0], []).append(n)
    for g, names in groups.items():
        lows = []
        for q in items:
            vals = [
                pers[n][q]["num_recall"]
                for n in names
                if q in pers[n] and pers[n][q]["num_recall"] is not None
            ]
            if vals:
                lows.append(min(vals))
        result[f"{g}_min_over_runs"] = {
            "num_recall_mean_of_min": round(statistics.mean(lows), 3) if lows else None,
            "worst_questions": sorted(
                [(q, min(pers[n][q]["num_recall"] for n in names if pers[n][q]["num_recall"] is not None)) for q in items
                 if any(q in pers[n] and pers[n][q]["num_recall"] is not None for n in names)],
                key=lambda x: x[1])[:6],
        }  # fmt: skip
    if a.out:
        a.out.write_text(
            json.dumps({"summary": result, "per": pers}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
