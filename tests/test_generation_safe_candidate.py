"""Policy/template contracts only; these do not measure generated accuracy."""

import importlib.util

from brag.config import load_config
from brag.generate.prompt import load_template


def test_safe_prompt_placeholders_and_policies():
    text = load_template("v17_subq_safe")
    rendered = text.format(models="model", context="evidence", question="question")
    for policy in ("AND", "OR", "NOT", "미확인은 유지", "완전성", "때만", "각주", "[근거 번호]"):
        assert policy in rendered
    assert "{context}" not in rendered
    assert "evidence" in rendered


def test_candidate_changes_only_prompt():
    base = load_config("configs/experiments/HANDOFF_F2.yaml")
    candidate = load_config("configs/experiments/DAY5_generation_safe_candidate.yaml")
    base.pop("name")
    candidate.pop("name")
    candidate["generation"]["prompt_version"] = base["generation"]["prompt_version"]
    assert candidate == base


def test_length_audit_is_explicit_heuristic(tmp_path):
    spec = importlib.util.spec_from_file_location("audit", "scripts/audit_generation_prompt.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    path = tmp_path / "synthetic.md"
    path.write_text("<!-- ignore -->X {models} {context} {question}", encoding="utf-8")
    row = mod.compare([path], bytes_per_token=3, context="same", hint="hint")[0]
    assert row["actual_input_tokens"] == "NOT_MEASURED"
    assert "heuristic" in row["estimate_method"]
    assert row["with_hint_chars"] > row["fixed_chars"]
