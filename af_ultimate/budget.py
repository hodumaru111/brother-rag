"""실제 생성 평가 비용·호출 수 재계산 (API 0회). 기존 실제 실행(DEV40) usage 원장의 '측정값'과 AF-ULTIMATE '투영값'을 분리해 기록한다.
사용: python -m af_ultimate.budget <live 원장 폴더> <출력 json>"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

PIN, POUT, PEMB = (
    0.10,
    0.50,
    0.02,
)  # USD / 1M tokens (gpt-6-luna, text-embedding-3-small; 공식 가격표 확인값)
# 투영 LLM tok/q (AF_ULTIMATE_TOKEN_BUDGET_REPORT.md, 추정): 기준 4,644.2 대비 입력 감소 비율을 생성 입력에만 적용(출력·분해 호출은 보수적으로 동일)
PROJ = {
    "AF-07d": 4644.2,
    "AF-07d-HOOK": 4644.2,
    "AF-ULT-ACC": 4223.0,
    "AF-ULT-BAL": 3993.0,
    "AF-ULT-LITE": 3518.0,
    # U1 = AF 조립 + #121 줄 추출(select_mid): 오프라인 컨텍스트 −1,589/−1,342 tok(185문항 캡처) 를 기준 LLM tok/q 에 적용한 투영(추정, 입력에만 적용)
    "AF-U1-LITE-SEL": 3190.0,
    # C0 계열: 오프라인 컨텍스트 −772 tok(C0 3,453 vs AF-07d 4,225)을 기준 LLM tok/q 에 적용(투영; C 담당 보고 문항당 ≈3.9k 와 일치). C2 = C0 + 중복 제거(−144) + 각주 단위(+14)
    "C0-121": 3872.0,
    "C2-121": 3742.0,
    "C1-121": 3941.0,  # C0 + 슬롯 400자(+69 tok, 투영)
    "C1C2-121": 3811.0,
    "AF-U1-BAL-SEL": 3450.0,
    # V2 후보(유료 평가 확정 3종 중 2종): 실측 없음. AF-U1-LITE-SEL 과 같은 입력 토큰으로 '상한 가정'한다 — FST 는 구조·순서 질문에만 구성 단위를 더해 입력이 늘 수 있고(증가분 UNMEASURED),
    # RW0 는 재작성 추론 effort=none 이라 출력이 줄 수 있다(감소분 UNMEASURED). 어느 쪽도 0 으로 보지 않으며, 실제 상한은 실행기의 호출 전 비용 예약(--max-usd/--max-calls)이 강제한다.
    "V2-U1-LITE-FST": 3190.0,
    "V2-U1-LITE-RW0": 3190.0,
}
# 기존 예산 모델 파일(실측 원장 기반)에 항목이 없는 V2 팔을 읽을 때 쓰는 기준 팔(live_run.plan_estimate). 기준 팔 항목도 없으면 UNMEASURED 로 막는다.
PROJ_ALIAS = {"V2-U1-LITE-FST": "AF-U1-LITE-SEL", "V2-U1-LITE-RW0": "AF-U1-LITE-SEL"}
PROJ_BASIS = {
    "V2-U1-LITE-FST": "투영(AF-U1-LITE-SEL 과 동일 가정; FST 추가 입력분 UNMEASURED)",
    "V2-U1-LITE-RW0": "투영(AF-U1-LITE-SEL 과 동일 가정=상한; RW0 출력 감소분 UNMEASURED)",
}


def load(ledger: Path):
    rows = [
        json.loads(ln_) for ln_ in ledger.read_text(encoding="utf-8").splitlines() if ln_.strip()
    ]
    per = defaultdict(
        lambda: defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "usd": 0.0, "emb_calls": 0})
    )
    for r in rows:
        if r["event"] not in ("completed", "failed"):
            continue
        d = per[r["arm"]][r["qid"]]
        d["calls"] += 1
        d["usd"] += r.get("cost_usd") or 0.0
        if r["kind"] == "chat":
            d["in"] += r.get("input_tokens") or 0
            d["out"] += r.get("output_tokens") or 0
        else:
            d["emb_calls"] += 1
    return per


def main(ledger, out):
    per = load(Path(ledger))
    base = per["AF-07d"]
    n = len(base)
    calls = [d["calls"] for d in base.values()]
    usd = [d["usd"] for d in base.values()]
    chat_in = sum(d["in"] for d in base.values())
    chat_out = sum(d["out"] for d in base.values())
    meas = {
        "basis_arm": "AF-07d(기존 실제 DEV40)",
        "questions": n,
        "calls_per_q_mean": round(sum(calls) / n, 2),
        "calls_per_q_p95": sorted(calls)[int(0.95 * n) - 1],
        "calls_per_q_max": max(calls),
        "usd_per_q_mean": round(sum(usd) / n, 6),
        "usd_per_q_max": round(max(usd), 6),
        "chat_in_per_q": round(chat_in / n, 1),
        "chat_out_per_q": round(chat_out / n, 1),
    }
    all_usd = sum(d["usd"] for a in per.values() for d in a.values())
    all_calls = sum(d["calls"] for a in per.values() for d in a.values())
    all_rec = sum(len(a) for a in per.values())
    meas["ledger_total"] = {"records": all_rec, "calls": all_calls, "usd": round(all_usd, 4)}
    arms = {}
    for arm, tok in PROJ.items():
        ratio = tok / PROJ["AF-07d"]  # 입력 토큰에만 비율 적용(투영)
        cin = meas["chat_in_per_q"] * ratio
        cout = meas["chat_out_per_q"]
        chat_usd = (cin * PIN + cout * POUT) / 1e6
        emb_usd = (
            meas["usd_per_q_mean"] - (meas["chat_in_per_q"] * PIN + cout * POUT) / 1e6
        )  # 임베딩 몫(측정 잔여)
        per_q = chat_usd + max(emb_usd, 0.0)
        arms[arm] = {
            "projected_usd_per_q": round(per_q, 6),
            "projected_chat_in_per_q": round(cin, 1),
            "basis": PROJ_BASIS.get(arm, "투영(추정)")
            if arm != "AF-07d"
            else "측정(기존 실제 실행) + 동일 재현 가정",
        }
    res = {
        "unit_prices_usd_per_1M": {
            "gpt-6-luna_in": PIN,
            "gpt-6-luna_out": POUT,
            "text-embedding-3-small": PEMB,
        },
        "measured": meas,
        "arms": arms,
        "new_embeddings": 0,
    }

    def plan(label, qs, arm_list, rounds):
        recs = qs * len(arm_list) * rounds
        est = sum(arms[a]["projected_usd_per_q"] for a in arm_list) * qs * rounds
        c_mean, c_p95 = meas["calls_per_q_mean"] * recs, meas["calls_per_q_p95"] * recs
        return {
            "label": label,
            "questions": qs,
            "arms": arm_list,
            "rounds": rounds,
            "records": recs,
            "est_usd": round(est, 4),
            "est_usd_conservative_x1.5": round(est * 1.5, 4),
            "est_calls_mean": round(c_mean),
            "est_calls_p95_basis": round(c_p95),
            "recommended_max_usd": round(max(est * 2, 0.01), 3),
            "recommended_max_calls": int(c_p95 * 1.25 // 10 * 10 + 10),
        }

    four = ["AF-07d", "AF-ULT-ACC", "AF-ULT-BAL", "AF-ULT-LITE"]
    res["plans"] = {
        "stage1_5q": plan("Stage1 대표 5문항 × 4팔 × 1회", 5, four, 1),
        "stage2_dev40_r1": plan("Stage2 DEV40 × 4팔 × 1회", 40, four, 1),
        "stage2_dev40_r2": plan("Stage2 DEV40 × 4팔 × 2회(독립)", 40, four, 2),
    }
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
