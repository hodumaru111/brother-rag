"""DEV40 병렬 실행 사고(공유 af_generation 집계 혼입) 감사·복구. 원본은 건드리지 않고(백업 별도), 세션 폴더의 checkpoint/invocations 에만 '추가' 한다.
감사: 모든 실행 폴더를 팔(records.config_name·원장 arm)로 분류 → (팔, qid)별 완료 답변 회수 → 세션별 참 사용량 계산.
--apply <세션...>: 해당 세션 체크포인트에 회수한 완료 답변 추가 + 사용량 보정 이벤트(correction) 추가. 실행 중인 세션에는 적용하지 말 것.
사용: python -m af_ultimate.incident_repair --sessions <세션 폴더...> --roots <af_generation 상위 폴더...> [--apply <세션 폴더...>]"""

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path


def jl(p):
    return (
        [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]
        if Path(p).is_file()
        else []
    )  # noqa: E731


NL = chr(10)
OK = {"answered", "insufficient_evidence"}


def scan(roots):
    out = []
    for root in roots:
        for d in sorted((Path(root) / "af_generation").glob("live-*")):
            runs = sorted((d / "runs").glob("*"))
            recs = jl(runs[-1] / "records.jsonl") if runs else []
            led = jl(d / "usage.jsonl")
            arms = {r["arm"] for r in led if "arm" in r}
            names = {r["config_name"] for r in recs}
            arm = next(iter(arms)) if len(arms) == 1 else None
            done = [e for e in led if e["event"] in ("completed", "failed")]
            res = {
                "dir": d,
                "arm": arm,
                "arms_in_ledger": sorted(arms),
                "names": sorted(names),
                "recs": recs,
                "consistent": arm is not None and names <= {f"live_{arm}"},
                "calls": len(done),
                "usd": sum(e.get("cost_usd") or 0 for e in done),
                "per_q": defaultdict(
                    lambda: {
                        "calls": 0,
                        "chat_in": 0,
                        "chat_out": 0,
                        "emb_tokens": 0,
                        "usd": 0.0,
                        "failed_calls": 0,
                    }
                ),
            }
            for e in done:
                u = res["per_q"][e.get("qid")]
                u["calls"] += 1
                u["usd"] += e.get("cost_usd") or 0
                u["failed_calls"] += e["event"] == "failed"
                if e["kind"] == "chat":
                    u["chat_in"] += e.get("input_tokens") or 0
                    u["chat_out"] += e.get("output_tokens") or 0
                else:
                    u["emb_tokens"] += e.get("input_tokens") or 0
            out.append(res)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", nargs="+", required=True)
    ap.add_argument("--roots", nargs="+", required=True)
    ap.add_argument("--apply", nargs="*", default=[])
    ap.add_argument(
        "--since",
        default="live-20261125-204000",
        help="이 이름 이후의 실행 폴더만 대상(사고 이전 결과 제외)",
    )
    a = ap.parse_args(argv)
    dirs = [d for d in scan(a.roots) if d["dir"].name > a.since]
    best = {}  # (arm, qid) -> (dir, record)
    dup = []
    for d in dirs:
        if not d["consistent"]:
            continue
        for r in d["recs"]:
            if r["status"] in OK:
                k = (d["arm"], r["qid"])
                if k in best and best[k][0]["dir"] != d["dir"]:
                    dup.append((k, best[k][0]["dir"].name, d["dir"].name))
                best[k] = (
                    d,
                    r,
                )  # 정렬 순서상 마지막(가장 최근) 실행 폴더 우선 — 사고 이전 시범 실행(Stage 1)보다 DEV40 실행 결과를 사용
    rep = {
        "dirs": [
            {
                "dir": d["dir"].name,
                "arm": d["arm"],
                "consistent": d["consistent"],
                "records": len(d["recs"]),
                "calls": d["calls"],
                "usd": round(d["usd"], 6),
            }
            for d in dirs
        ],
        "duplicates_across_dirs": dup,
        "sessions": {},
    }
    for s in map(Path, a.sessions):
        meta = json.loads((s / "session.json").read_text(encoding="utf-8"))
        ck = jl(s / "checkpoint.jsonl")
        inv = jl(s / "invocations.jsonl")
        rec_calls = sum(e["actual_calls"] for e in inv if e["event"] == "finish")
        rec_usd = sum(e["actual_usd"] for e in inv if e["event"] == "finish")
        corr_c = sum(e.get("calls", 0) for e in inv if e["event"] == "correction")
        corr_u = sum(e.get("usd", 0) for e in inv if e["event"] == "correction")
        mine = [d for d in dirs if d["arm"] in meta["arms"]]
        true_calls = sum(d["calls"] for d in mine)
        true_usd = sum(d["usd"] for d in mine)
        have = {c["run_key"] for c in ck}
        per_arm = {}
        for arm in meta["arms"]:
            ok = {q for (ar, q) in best if ar == arm}
            per_arm[arm] = {
                "recovered_ok": len(ok),
                "in_checkpoint": sum(1 for c in ck if c["arm"] == arm),
                "remaining_qids": [q for q in meta["qids"] if q not in ok],
            }
        bad = [
            c["run_key"]
            for c in ck
            if c["arm"] not in {d["arm"] for d in dirs if d["dir"].name == c["live_dir"]}
        ]
        rep["sessions"][s.name] = {
            "arms": meta["arms"],
            "recorded_calls": rec_calls + corr_c,
            "recorded_usd": round(rec_usd + corr_u, 6),
            "true_calls": true_calls,
            "true_usd": round(true_usd, 6),
            "checkpoint_mislabeled": bad,
            "per_arm": per_arm,
        }
        if str(s) in a.apply or s.name in a.apply:
            add = 0
            good_dirs = {
                arm_: {d["dir"].name for d in dirs if d["arm"] == arm_} for arm_ in meta["arms"]
            }
            keep = [c for c in ck if c["live_dir"] in good_dirs.get(c["arm"], set())]
            fl = jl(s / "failures.jsonl")
            keepf = [f for f in fl if f["live_dir"] in good_dirs.get(f["arm"], set())]
            (s / "checkpoint.jsonl").write_text(
                "".join(json.dumps(c, ensure_ascii=False) + NL for c in keep), encoding="utf-8"
            )  # 원본은 백업됨; 다른 팔 폴더에서 온 항목 제거
            (s / "failures.jsonl").write_text(
                "".join(json.dumps(f, ensure_ascii=False) + NL for f in keepf), encoding="utf-8"
            )
            have = {c["run_key"] for c in keep}
            rep["sessions"][s.name]["removed"] = {
                "checkpoint": len(ck) - len(keep),
                "failures": len(fl) - len(keepf),
            }
            for arm in meta["arms"]:
                for q in meta["qids"]:
                    k = f"{meta['session']}:R1:{arm}:{q}"
                    if (arm, q) in best and k not in have:
                        d, r = best[(arm, q)]
                        row = {
                            "run_key": k,
                            "session": meta["session"],
                            "round": 1,
                            "arm": arm,
                            "qid": q,
                            "status": r["status"],
                            "brag_run_id": r["run_id"],
                            "live_dir": d["dir"].name,
                            "latency_ms": r["latency_ms"],
                            "retries": r.get("retries", 0),
                            "usage_source": "provider",
                            "actual": dict(d["per_q"].get(q, {})),
                            "citations": r.get("citations", []),
                            "citation_map": [],
                            "recovered": "incident_repair",
                            "ts": datetime.now().isoformat(timespec="seconds"),
                        }
                        with (s / "checkpoint.jsonl").open("a", encoding="utf-8") as f:
                            f.write(json.dumps(row, ensure_ascii=False) + "\n")
                        add += 1
            with (s / "invocations.jsonl").open("a", encoding="utf-8") as f:
                f.write(
                    json.dumps(
                        {
                            "event": "correction",
                            "reason": "incident_repair: 다른 세션 실행 폴더 혼입 제거",
                            "calls": true_calls - (rec_calls + corr_c),
                            "usd": true_usd - (rec_usd + corr_u),
                            "ts": datetime.now().isoformat(timespec="seconds"),
                        }
                    )
                    + "\n"
                )
            rep["sessions"][s.name]["applied"] = {
                "checkpoint_added": add,
                "calls_correction": true_calls - (rec_calls + corr_c),
            }
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
