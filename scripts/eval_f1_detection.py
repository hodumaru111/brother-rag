"""F1 / F1_EXT 복합 요구사항 감지 평가(무과금·LLM 호출 0). 합성 질문 파일의 라벨과 감지 결과를 비교한다.

사용: python scripts/eval_f1_detection.py [--json out.json]
- 라벨(expected_compound)은 질문을 쓴 사람이 정한 '점검표가 도움이 될 구조인가'이며 공식 문항이 아니다.
- 점검표 길이는 질문 뒤에 붙는 글자 수(= 프롬프트 증가량)다. LLM 호출은 두 후보 모두 0 이다.
- Selector(사실 저장소) 없이 질문 문자열만으로 비교한다(두 후보 같은 조건).
"""

from __future__ import annotations

import argparse
import json
import statistics as st
from pathlib import Path

from brag.completeness.spec import analyze_question, render_checklist
from brag.models import extract_models

DATA = Path(__file__).resolve().parent.parent / "tests/data/f1_ext_synthetic_questions.jsonl"


def load(path: Path = DATA) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_variant(name: str, rows: list[dict]) -> dict:
    if name == "F1":

        def fn(q, m):
            s = analyze_question(q, m, None)
            return s.needs_checklist, render_checklist(s)

    else:
        from brag.completeness.spec_ext import analyze_question_ext, render_checklist_ext

        def fn(q, m):
            s = analyze_question_ext(q, m, None)
            return s.needs_checklist, render_checklist_ext(s)

    tp = fp = tn = fn_ = 0
    by_type: dict[str, list[int]] = {}
    lens, fps, fns = [], [], []
    for r in rows:
        models = [m.code for m in extract_models(r["question"]) if m.code]
        hit, block = fn(r["question"], models)
        exp = r["expected_compound"]
        tp += hit and exp
        fp += hit and not exp
        tn += (not hit) and not exp
        fn_ += (not hit) and exp
        by_type.setdefault(r["type"], [0, 0])
        by_type[r["type"]][0] += int(hit)
        by_type[r["type"]][1] += 1
        if hit:
            lens.append(len(block))
        if hit and not exp:
            fps.append(r["id"])
        if exp and not hit:
            fns.append(r["id"])
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn_) if tp + fn_ else 0.0
    return {
        "variant": name,
        "n": len(rows),
        "TP": tp,
        "FP": fp,
        "TN": tn,
        "FN": fn_,
        "precision": round(prec, 3),
        "recall": round(rec, 3),
        "false_positive_rate": round(fp / (fp + tn), 3) if fp + tn else 0.0,
        "false_negative_rate": round(fn_ / (fn_ + tp), 3) if fn_ + tp else 0.0,
        "trigger_rate_by_type": {t: f"{h}/{n}" for t, (h, n) in sorted(by_type.items())},
        "checklist_chars": {
            "n": len(lens),
            "mean": round(st.mean(lens), 1) if lens else 0,
            "p90": sorted(lens)[int(0.9 * (len(lens) - 1))] if lens else 0,
            "max": max(lens) if lens else 0,
        },
        "false_positive_ids": fps,
        "false_negative_ids": fns,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", type=Path)
    ap.add_argument(
        "--data",
        type=Path,
        default=DATA,
        help="합성 질문 JSONL (기본: 개발용 86문항, 보류 세트: tests/data/f1_ext_heldout_questions.jsonl)",
    )
    ap.add_argument("--variants", nargs="+", default=["F1", "F1_EXT"])
    a = ap.parse_args()
    rows = load(a.data)
    out = [run_variant(v, rows) for v in a.variants]
    for o in out:
        print(json.dumps(o, ensure_ascii=False, indent=1))
    if a.json:
        a.json.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
