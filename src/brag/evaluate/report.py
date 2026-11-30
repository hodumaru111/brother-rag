"""실행 결과 지표 계산.

    python -m brag.evaluate.report --run runs/<run_id> --eval eval/dev_team.jsonl \
        [--grades runs/<run_id>/grades.jsonl]

grades 없이 돌리면 최종 검색 결과 기준 Hit@k·거부·지연·토큰·비용만 계산된다.
단계별 검색 성능 비교는 B의 검색 실험 로그에서 별도로 확인한다.
결과는 runs/<run_id>/metrics.json 에 저장되고, 표 한 줄을 docs/EXPERIMENTS.md 에 붙여 넣는다.

전체 리포트(무결성 검사·유형별 집계·문항별 CSV·Markdown, 새 폴더에만 씀)는 `--out` 을 준다:

    python -m brag.evaluate.report --eval <평가셋> --records <records.jsonl>         [--grades <grades.jsonl>] --out <새 폴더>        (docs/EVAL_REPORT.md)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from brag.evaluate.metrics import compute_metrics
from brag.io import read_jsonl
from brag.schemas import EvalItem, Grade, RunRecord


def main(argv: list[str] | None = None) -> int | None:
    p = argparse.ArgumentParser(
        description="최종 검색 결과 기준 팀 내부 평가 리포트 (대회 공식 점수 아님).",
        epilog="단계별 비교는 B의 검색 실험 로그에서 별도로 확인합니다.",
    )
    p.add_argument("--run", help="runs/<run_id> (records.jsonl 이 있는 폴더)")
    p.add_argument("--records", help="records.jsonl 경로 (--out 과 함께, --run 대신)")
    p.add_argument("--eval", required=True)
    p.add_argument("--grades")
    p.add_argument("--out", help="아직 없는(또는 빈) 폴더. 주면 전체 리포트를 만든다")
    p.add_argument("--k", type=int, default=5)
    a = p.parse_args(argv)

    if a.out:
        if not (a.records or a.run):
            p.error("--out 에는 --records(또는 --run)가 필요합니다")
        from brag.evaluate.run_report import generate

        records_path = Path(a.records) if a.records else Path(a.run) / "records.jsonl"
        return generate(
            Path(a.eval), records_path, Path(a.grades) if a.grades else None, Path(a.out), a.k
        )
    if not a.run:
        p.error("--run 이 필요합니다 (전체 리포트는 --out 과 --records)")
    run_dir = Path(a.run)
    items = [EvalItem.model_validate(r) for r in read_jsonl(a.eval)]
    records = [RunRecord.model_validate(r) for r in read_jsonl(run_dir / "records.jsonl")]
    grades = [Grade.model_validate(r) for r in read_jsonl(a.grades)] if a.grades else None
    m = compute_metrics(items, records, grades, k=a.k)
    (run_dir / "metrics.json").write_text(json.dumps(m, ensure_ascii=False, indent=2), "utf-8")

    lat, hk = m["latency_ms"], f"hit@{a.k}"
    print(
        f"| run_id | AnsAcc | EvAcc | {hk} | Abst | 거부율(근거없음) | P95ms | tok/q | $/q | 성공률 |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|")
    print(
        f"| {run_dir.name} | {m['answer_accuracy']} | {m['evidence_accuracy']} | {m[hk]} | "
        f"{m['abstention_accuracy']} | {m['no_evidence_refusal_rate']} | {lat['p95']} | "
        f"{m['tokens']['avg_per_question']} | {m['cost_usd']['per_question']} | "
        f"{m['success_rate']} |"
    )
    print(f"Evidence 분모 정책: {m['evidence_policy']} (분모 {m['evidence_denominator_n']}문항)")
    if m["n_ungraded"]:
        print(f"⚠ 채점 안 된 문항 {m['n_ungraded']}개: {m['ungraded_qids']}")


if __name__ == "__main__":
    raise SystemExit(main())
