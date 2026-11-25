"""기존 실제 생성 결과(DEV40, 이미 지불·완료된 기록)를 AF-13 검증기로 사후 감사하고 토큰을 보정한다. API 0회.
- 답변의 숫자+단위가 인용 근거에 있는지 / 요구 모델이 답변에 있는지 / 명시된 출력 형식을 지켰는지.
- 잠정 블라인드 Answer 점수(공식 아님)와 비교: AF-13 플래그가 Answer<1 문항을 얼마나 포착하는지.
- 보정: 실제 생성 입력 토큰(생성 단계) 대비 오프라인 예상 근거 토큰."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
from af_ultimate.relidx import RelIndex
from af_ultimate.verify import verify_answer


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", required=True)
    ap.add_argument("--grades", required=True)
    ap.add_argument("--capture", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    live = Path(a.live)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rel = RelIndex(WORK, REPO)
    d0 = {
        json.loads(ln_)["chunk_id"]: json.loads(ln_)["text"]
        for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8")
    }
    items = {
        json.loads(ln_)["qid"]: json.loads(ln_)
        for ln_ in open(live / "eval.jsonl", encoding="utf-8")
    }
    res = {}
    flagged = []
    cap = {r["qid"]: r for r in json.load(open(a.capture, encoding="utf-8"))["rows"]}
    for rd in sorted((live / "runs").iterdir()):
        arm = rd.name.split("_live_")[1].rsplit("_", 1)[0]
        if arm not in ("D0", "AF-07d"):
            continue
        grades = {
            json.loads(ln_)["qid"]: json.loads(ln_)
            for ln_ in open(Path(a.grades) / f"answer_grades_{arm}.jsonl", encoding="utf-8")
        }
        recs = [json.loads(ln_) for ln_ in open(rd / "records.jsonl", encoding="utf-8")]
        c = Counter()
        ans_lt1 = 0
        caught = 0
        gen_in = []
        rew = []
        for r in recs:
            q = items[r["qid"]]["question"]
            cites = r.get("citations") or []
            texts = [
                (rel.ev[i].text if arm == "AF-07d" and i in rel.ev else d0.get(i, ""))
                for i in cites
            ]
            v = verify_answer(q, r["answer"] or "", texts)
            g = grades.get(r["qid"], {})
            lt1 = g.get("answer_score") is not None and g["answer_score"] < 1
            for i in v["issues"]:
                c[i] += 1
            ans_lt1 += lt1
            caught += bool(v["issues"]) and lt1
            if v["issues"]:
                flagged.append(
                    {
                        "arm": arm,
                        "qid": r["qid"],
                        "issues": ";".join(v["issues"]),
                        "answer_score": g.get("answer_score"),
                        "unsupported": ",".join(v["details"]["unsupported_atoms"]),
                        "status": r["status"],
                    }
                )
            gi = [x["input_tokens"] for x in r["llm_calls"] if x["purpose"] == "generate"]
            gen_in += gi
            rew += [
                x["input_tokens"] + x["output_tokens"]
                for x in r["llm_calls"]
                if x["purpose"] == "rewrite"
            ]
        res[arm] = {
            "n": len(recs),
            "issue_counts": dict(c),
            "answer_lt1": ans_lt1,
            "flagged_and_answer_lt1": caught,
            "flagged_total": sum(1 for f in flagged if f["arm"] == arm),
            "gen_input_tokens_mean": round(sum(gen_in) / len(gen_in), 1),
            "rewrite_tokens_mean": round(sum(rew) / len(rew), 1),
        }
        if arm == "AF-07d":
            est = []
            live_gi = {
                r["qid"]: [x["input_tokens"] for x in r["llm_calls"] if x["purpose"] == "generate"]
                for r in recs
            }
            for r in recs:
                q = cap.get(r["qid"])
                if q:
                    est.append(
                        (
                            sum(
                                (len(rel.ev[i].text) + 90) * 0.7206
                                for i in q["context"]
                                if i in rel.ev
                            ),
                            live_gi[r["qid"]][0] if live_gi[r["qid"]] else None,
                        )
                    )
            est = [(e, ln_) for e, ln_ in est if ln_]
            res[arm]["calibration"] = {
                "n": len(est),
                "est_ctx_tokens_mean": round(sum(e for e, _ in est) / len(est), 1),
                "live_gen_input_mean": round(sum(ln_ for _, ln_ in est) / len(est), 1),
                "overhead_mean(prompt+question)": round(
                    sum(ln_ - e for e, ln_ in est) / len(est), 1
                ),
            }
    json.dump(
        res, open(out / "answer_audit.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1
    )
    with open(out / "answer_audit_flagged.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=["arm", "qid", "issues", "answer_score", "unsupported", "status"]
        )
        w.writeheader()
        w.writerows(flagged)
    print(json.dumps(res, ensure_ascii=False, indent=1)[:1800])


if __name__ == "__main__":
    main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
