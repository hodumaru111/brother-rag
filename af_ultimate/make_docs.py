"""측정값이 들어가는 보고서 3종(ablation JSON, per-question CSV, token budget, regression)을 결과 파일에서 자동 생성한다(수치 수기 입력 방지)."""

from __future__ import annotations

import csv
import json
import shutil
import statistics as st
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
OUT = WORK / "af_ultimate"
LIVE_LLM, LIVE_GEN, LIVE_REWRITE, LIVE_EMB = 4644.2, 4123.4, 520.8, 4790.1 - 4644.2


def main():
    A = json.load(open(OUT / "ablation/ablation_results.json", encoding="utf-8"))
    S = A["summary"]
    P = list(csv.DictReader(open(OUT / "ablation/per_question.csv", encoding="utf-8-sig")))
    audit = json.load(open(OUT / "audit/answer_audit.json", encoding="utf-8"))
    dev = {"DEV30", "DRAFT10"}
    sub = {}
    for cfg in A["configs"]:
        rs = [r for r in P if r["config"] == cfg and r["set"] in dev]
        n = len(rs)
        sub[cfg] = {
            "n": n,
            "tok_est": round(sum(int(r["tok_est"]) for r in rs) / n),
            "hit_core": sum(r["hit_core"] == "True" for r in rs),
            "units": round(sum(int(r["n_units"]) for r in rs) / n, 2),
        }
    b = sub["BASE"]["tok_est"]
    for v in sub.values():
        v["delta"] = v["tok_est"] - b
        v["proj_llm_tok_q"] = round(LIVE_LLM + v["delta"])
        v["reduction_pct"] = round(100 * v["delta"] / LIVE_LLM, 1)
    mock = {}
    outs = [
        d
        for d in sorted((WORK / "af_generation").glob("live-*"))
        if (d / "ultimate_manifest.json").is_file()
        and json.loads((d / "ultimate_manifest.json").read_text(encoding="utf-8")).get("mock")
    ]
    if outs:
        for rd in sorted((outs[-1] / "runs").iterdir()):
            arm = rd.name.split("_live_")[1].rsplit("_", 1)[0]
            recs = [json.loads(ln_) for ln_ in open(rd / "records.jsonl", encoding="utf-8")]
            gi = [
                sum(c["input_tokens"] for c in r["llm_calls"] if c["purpose"] == "generate")
                for r in recs
            ]
            mock[arm] = {
                "n": len(recs),
                "gen_in_est_mean": round(st.mean(gi)),
                "answered": sum(r["status"] == "answered" for r in recs),
            }
        mb = mock.get("AF-07d-HOOK", {}).get("gen_in_est_mean")
        for _a, v in mock.items():
            v["vs_hook_pct"] = round(100 * (v["gen_in_est_mean"] - mb) / mb, 1) if mb else None
    abl = {
        "source": "af_ultimate/ablate.py on real RagPipeline replay capture (AF-07d)",
        "disclaimer": "오프라인 예상·진단. 실제 API 토큰·Answer·Evidence 아님. 185문항=개발 검증셋(독립 홀드아웃 아님).",
        **A,
        "dev40_subset(36 gold-bearing of 40; 4 no_evidence excluded)": sub,
        "live_reference(af_generation DEV40 AF-07d, 잠정)": {
            "llm_tok_q": LIVE_LLM,
            "generation_tok_q": LIVE_GEN,
            "rewrite_tok_q": LIVE_REWRITE,
            "embedding_tok_q": round(LIVE_EMB, 1),
        },
        "mock_real_pipeline_prompt_estimates": mock,
        "answer_audit_AF13": audit,
    }
    json.dump(
        abl,
        open(OUT / "AF_ULTIMATE_ABLATION_RESULTS.json", "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=1,
    )
    shutil.copyfile(OUT / "ablation/per_question.csv", OUT / "AF_ULTIMATE_PER_QUESTION.csv")
    rows = [
        "| 구성 | 기술 | Hit(core) | Full(core) | 사실 회수 | 예상 컨텍스트 tok | 평균 단위 | 중복 원자 | fallback | 회귀 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    regc = S.get("_reg_counts", {})
    for cfg, (flags, preset) in ((k, (v["flags"], v["preset"])) for k, v in A["configs"].items()):
        s = S[cfg]
        nreg = sum(v for k, v in regc.items() if k.startswith(cfg + ":"))
        rows.append(
            f"| {cfg} | {'+'.join(flags) or '없음'}{(' / ' + preset) if flags and preset else ''} | {s['hit_core']} | {s['full_core']} | {s['fact_recall']} | {s['tok_est_mean']} | {s['avg_units']} | {s['dup_atom_ratio']} | {s['fallbacks']} | {nreg} |"
        )
    tok = [
        "| 구성 | 185문항 예상 tok(BASE 대비) | DEV40(36) 예상 tok | 예상 감소 | **투영 LLM tok/q**(실측 4,644 기준) | 1차 ≤4,000 | 2차 ≤3,500 |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for cfg in (
        "BASE",
        "A3_F10",
        "A5_F12",
        "A5_F12_lite",
        "B2_F10+F12",
        "C_ACCURACY",
        "C_BALANCED",
        "C_LITE",
    ):
        v = sub[cfg]
        s = S[cfg]
        tok.append(
            f"| {cfg} | {s['tok_est_mean']} ({s['tok_est_mean'] - S['BASE']['tok_est_mean']:+d}) | {v['tok_est']} | {v['reduction_pct']}% | **{v['proj_llm_tok_q']}** | {'예상 달성' if v['proj_llm_tok_q'] <= 4000 else '미달'} | {'예상 달성' if v['proj_llm_tok_q'] <= 3500 else '미달'} |"
        )
    mk = [
        "| 팔 | 문항 | 응답 | 생성 입력 tok(mock 추정, 글자×0.72) | AF-07d-HOOK 대비 |",
        "|---|---:|---:|---:|---:|",
    ] + [
        f"| {a} | {v['n']} | {v['answered']} | {v['gen_in_est_mean']} | {v['vs_hook_pct']}% |"
        for a, v in mock.items()
    ]
    (OUT / "_tables.md").write_text(
        "## ablation\n"
        + "\n".join(rows)
        + "\n\n## token\n"
        + "\n".join(tok)
        + "\n\n## mock\n"
        + "\n".join(mk)
        + "\n",
        encoding="utf-8",
    )
    print("\n".join(rows))
    print("\n".join(tok))
    print("\n".join(mk))


if __name__ == "__main__":
    main()
