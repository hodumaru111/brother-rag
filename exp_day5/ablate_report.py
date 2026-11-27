"""선택 기능 개별 효과(ablation) 보고: 같은 문항에서 전부 켠 구성의 재추출(redraw)·Top-K 끔(nodk)·행 quota 끔(norq)·기존 F5/F6 기록을 비교한다.

생성은 이미 끝난 run 폴더를 읽는다(생성 호출 0, 채점 호출만 신규 답변 수만큼). 문항별 점수 차이와 문항 수준 노이즈(기존 기록 vs 재추출)를 함께 낸다.

    python -m exp_day5.ablate_report --env-file <.env> --out result.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from .handoff_eval import CHUNKS
from .suff_audit import load_eval

ROOT = Path(__file__).resolve().parents[1]
SETS = {  # 기호: (평가셋, 기존 전부 켠 기록(API 변환), ablation 폴더 접미사)
    "m": (".cache/safe/regrade/day5_dev_v3_review2.jsonl", ".cache/safe/api/f5_m1"),
    "c": ("docs/DAY5_MAX30C_HELDOUT.jsonl", ".cache/safe/api/f6_c1"),
    "d": ("eval/dev_team.jsonl", ".cache/safe/api/f5_d30"),
}
ARMS = ("redraw", "nodk", "norq", "cand", "candv17")


def run_dir(base: Path) -> Path:
    return next(p for p in sorted(base.iterdir()) if p.is_dir() and (p / "records.jsonl").exists())


def load_recs(d: Path) -> dict[str, dict]:
    return {
        r["qid"]: r
        for r in (
            json.loads(x)
            for x in (d / "records.jsonl").read_text(encoding="utf-8").splitlines()
            if x.strip()
        )
    }


def tokens(r: dict) -> int:
    return sum(
        c.get("input_tokens", 0) + c.get("output_tokens", 0)
        for c in r.get("llm_calls", [])
        if not c.get("cached")
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(".cache/safe/regrade/base_cache.jsonl"))
    ap.add_argument("--out", type=Path, default=Path(".cache/safe/ablate/result.json"))
    ap.add_argument("--chunks", type=Path, default=ROOT / CHUNKS)
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from brag.app.convert import to_response  # noqa: F401
    from brag.config import load_config
    from brag.generate.store import ChunkStore

    from .handoff_eval import convert_run
    from .llm_grade import Grader

    api_cfg = load_config(ROOT / "configs/base.yaml")["api"]
    store = ChunkStore.from_jsonl(a.chunks)
    g = Grader("configs/base.yaml", a.cache, 6)
    qids = json.loads(Path(".cache/safe/ablate/qids.json").read_text())
    result: dict = {"sets": {}}
    for s, (ev, orig) in SETS.items():
        items = load_eval(ROOT / ev)
        arms: dict[str, dict] = {}
        for arm in ARMS:
            base = Path(f".cache/safe/ablate/runs/{arm}_{s}")
            if not base.exists():
                continue
            out = Path(f".cache/safe/ablate/api/{arm}_{s}")
            convert_run(run_dir(base), out, api_cfg, store)
            arms[arm] = load_recs(out / "api")
        if orig:
            arms["orig"] = load_recs(ROOT / orig)
        elif s == "c":
            c6 = Path(".cache/safe/api/f6_c1")
            if (c6 / "records.jsonl").exists():
                arms["orig"] = load_recs(c6)
        scores = {
            arm: g.grade_run({q: items[q] for q in recs if q in items}, recs)
            for arm, recs in arms.items()
        }
        dk, rq = set(qids[s][0]), set(qids[s][1])
        row: dict = {"n_dk": len(dk), "n_rq": len(rq), "arms": {}}

        def mean(arm, qs, kind="ans", scores=scores, arms=arms):
            if arm not in scores:
                return None
            xs = [scores[arm][q] for q in qs if scores[arm].get(q) is not None]
            if kind == "tok":
                xs = [tokens(arms[arm][q]) for q in qs if q in arms[arm]]
            return statistics.mean(xs) if xs else None

        for arm in arms:
            row["arms"][arm] = {
                "answer_dk": mean(arm, dk),
                "answer_rq": mean(arm, rq),
                "tokens_dk": mean(arm, dk, "tok"),
                "tokens_rq": mean(arm, rq, "tok"),
            }
        diffs = {}
        for name, a_arm, b_arm, qs in (
            ("nodk−redraw (dk 문항)", "nodk", "redraw", dk),
            ("norq−redraw (rq 문항)", "norq", "redraw", rq),
            ("orig−redraw (노이즈, 같은 구성 다른 추출)", "orig", "redraw", dk | rq),
            ("cand−redraw (필터 힌트 모델별 지침 효과, 전체 문항)", "cand", "redraw", dk | rq),
            ("candv17−cand (v17 프롬프트 효과, 전체 문항)", "candv17", "cand", dk | rq),
        ):
            if a_arm in scores and b_arm in scores:
                d = {
                    q: scores[a_arm][q] - scores[b_arm][q]
                    for q in qs
                    if scores[a_arm].get(q) is not None and scores[b_arm].get(q) is not None
                }
                diffs[name] = {
                    "mean": statistics.mean(d.values()) if d else None,
                    "changed": {q: round(v, 3) for q, v in d.items() if abs(v) > 1e-9},
                    "n": len(d),
                }
        row["diffs"] = diffs
        result["sets"][s] = row
        print(f"== {s}: dk {len(dk)}문항, rq {len(rq)}문항")
        for arm, v in row["arms"].items():
            fmt = lambda x: "-" if x is None else f"{x:.3f}"  # noqa: E731
            print(
                f"  {arm:7} Answer(dk {fmt(v['answer_dk'])}, rq {fmt(v['answer_rq'])}) "
                f"토큰/문항(dk {fmt(v['tokens_dk'])[:6]}, rq {fmt(v['tokens_rq'])[:6]})"
            )
        for name, d in diffs.items():
            print(f"  {name}: 평균 {d['mean']}, n={d['n']}, 변동 {d['changed']}")
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"채점 비용 ${g.cost:.4f} → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
