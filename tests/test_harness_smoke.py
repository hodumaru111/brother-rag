"""데이터·API 없이 러너 → 지표까지 하네스 전체가 도는지 확인 (CI)."""

from brag.evaluate.metrics import compute_metrics
from brag.io import read_jsonl
from brag.run import run
from brag.schemas import EvalItem, RunRecord


def test_smoke(tmp_path):
    run_dir = run("configs/experiments/smoke.yaml", "eval/dev_template.jsonl", str(tmp_path))
    recs = [RunRecord.model_validate(r) for r in read_jsonl(run_dir / "records.jsonl")]
    items = [EvalItem.model_validate(r) for r in read_jsonl("eval/dev_template.jsonl")]
    assert len(recs) == len(items) == 3
    assert (run_dir / "config.yaml").exists() and (run_dir / "meta.json").exists()
    m = compute_metrics(items, recs)
    assert m["no_evidence_refusal_rate"] == 1.0
