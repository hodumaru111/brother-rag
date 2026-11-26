"""Focused tests for the Evaluation Lab web UI logic (no Streamlit, no network, no API calls)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "ui"))
import lab_ui as L  # noqa: E402


def doc(label, **over):
    cond = {
        "exam_sha256": "e",
        "gold_sha256": "g",
        "policy_fingerprint": "p",
        "repeats": 1,
        "chunks_sha256": "c",
        "index_version": "i",
        "code_sha": "s",
        "config_fingerprint": "f",
        "question_count": 4,
        "gold_version": "v",
        "policy_id": "x",
        "policy_version": "1",
    }
    cond.update(over.pop("cond", {}))
    return {
        "schema": L.EXPORT_SCHEMA,
        "label": label,
        "complete": over.pop("complete", True),
        "conditions": cond,
        "questions": [],
    }


def test_docs_and_tests_only_pr_is_not_rag_candidate():
    assert L.classify_files(["docs/a.md", "tests/test_x.py"])[0] == "DOCS_OR_TESTS_ONLY"
    assert L.classify_files(["src/brag/pipeline.py"])[0] == "RAG_CANDIDATE"
    assert L.classify_files(["af_ultimate/live.py"])[0] == "RAG_CANDIDATE"
    assert L.classify_files(["src/brag/evaluate/lab/cli.py"])[0] != "RAG_CANDIDATE"


def test_comparability_blocks_different_exam_gold_policy_repeats_or_incomplete():
    assert L.comparability(
        [doc("a"), doc("b", cond={"code_sha": "other", "config_fingerprint": "other"})]
    )[0]
    for key, val in (
        ("exam_sha256", "x"),
        ("gold_sha256", "x"),
        ("policy_fingerprint", "x"),
        ("repeats", 2),
    ):
        ok, why = L.comparability([doc("a"), doc("b", cond={key: val})])
        assert not ok and any(key in w for w in why)
    ok, why = L.comparability([doc("a"), doc("b", complete=False)])
    assert not ok and any("미완료" in w for w in why)
    assert not L.comparability([doc("a")])[0]


def test_corpus_difference_needs_explicit_override():
    a, b = doc("a"), doc("b", cond={"chunks_sha256": "other"})
    assert not L.comparability([a, b])[0]
    assert L.comparability([a, b], allow_corpus_diff=True)[0]


def test_exam_options_reflect_cli_limits():
    assert L.exam_options(2) == []
    assert L.exam_options(4) == [3, 4]
    assert ("정규", 30) in L.exam_options(30) and ("정규", 50) not in L.exam_options(30)


def test_unapproved_bank_has_no_gold_approval():
    bank, review, auth = L.bank_paths("Reasoning 30 (검수 대기 후보)")
    assert review is None and L.gold_status(bank, review, auth)["approved"] is False


def test_all_lesson_profiles_are_exposed_from_existing_registry():
    profs, reg = L.load_profiles()
    assert list(profs) == [
        "balanced",
        "baseline",
        "scale",
        "structure",
        "workflow",
        "integration",
        "custom",
    ]
    assert profs["baseline"]["lesson_ids"] == [1, 2, 3] and profs["integration"]["lesson_ids"] == [
        13,
        14,
        15,
    ]
    assert reg["correlation_status"] == "UNVERIFIED_USER_HYPOTHESIS"
    prev, err = L.profile_preview("structure", 30)
    assert prev and not err and prev["profile"]["profile_id"] == "structure"


def test_breakdown_groups_by_type_and_difficulty():
    rows = [
        {
            "qid": "a",
            "status": "answered",
            "abstained": False,
            "strict_gold_evidence": True,
            "input_tokens": 10,
        },
        {
            "qid": "b",
            "status": "answered",
            "abstained": True,
            "strict_gold_evidence": False,
            "input_tokens": 5,
        },
    ]
    q = {"a": {"type": "single_spec"}, "b": {"type": "no_evidence"}}
    out = L.breakdown(rows, q, "type", {"a": "MATCH_NUMERIC_STRICT"})
    assert out["single_spec"]["numeric_match"] == 1 and out["no_evidence"]["answered"] == 0
