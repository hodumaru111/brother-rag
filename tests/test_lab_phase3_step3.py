"""Plan-only improvement integration. All evaluation data is synthetic."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_exam_profiles import CONFIG
from test_lab_phase3_step2 import payload
from test_lab_phase3_step2 import policy as trace_policy

from brag.evaluate.lab.exam_profiles import load_profile_registry
from brag.evaluate.lab.improvement import PriorityPolicy, owner_handoffs, prioritize
from brag.evaluate.lab.improvement_commands import export_improvement, read_improvement
from brag.evaluate.lab.offline_trace import load_trace
from brag.evaluate.lab.reevaluation import comparison_readiness, reevaluation_plans
from brag.evaluate.lab.trace_analysis import analyze_bundle


def priority_policy(**updates):
    values = dict(
        min_samples=3,
        recurring_affected_items=2,
        recurring_error_rate=0.3,
        broad_groups=2,
        repeat_count=2,
        p0_causes=("TIMEOUT", "GOLD_ANSWER_ERROR", "SOURCE_MISSING"),
        critical_quality_causes=("NUMERIC_UNIT_ERROR", "CITATION_MISMATCH"),
    )
    return PriorityPolicy(**{**values, **updates})


def bundle(tmp_path, causes, *, name="trace.json"):
    obj = payload()
    base = obj["items"][0]
    items = []
    for index, cause in enumerate(causes):
        item = copy.deepcopy(base)
        qid = f"Q{index + 1}"
        item["qid"] = qid
        item["binding"]["qid"] = qid
        item["grade"]["qid"] = qid
        if cause == "TIMEOUT":
            item["response"].update(
                execution_status="timeout", abstained=None, citations=None, text=None
            )
            item["grade"].update(
                outcome="TIMEOUT",
                error_type="timeout",
                behavior="none",
                value_match=None,
                facts_covered=0,
                evidence_ok=None,
            )
        elif cause == "CORRECT_REFUSAL":
            item["gold"].update(answerable=False, facts=[])
            for stage in item["stages"].values():
                stage["facts"] = []
            item["response"].update(abstained=True, citations=None)
            item["grade"].update(
                behavior="refused", facts_covered=0, facts_total=0, evidence_ok=None
            )
        elif cause == "FALSE_REFUSAL":
            item["response"]["abstained"] = True
            item["grade"].update(
                outcome="WRONG",
                error_type="false_refusal",
                behavior="refused",
                value_match=None,
                facts_covered=0,
                evidence_ok=None,
            )
        elif cause == "PENDING":
            item["gold"]["verified"] = False
        elif cause == "SUSPECTED":
            item["grade"].update(outcome="WRONG", error_type="wrong_answer", value_match=False)
            item["stages"]["context"] = None
        elif cause:
            codes = cause if isinstance(cause, tuple) else (cause,)
            item["checks"] = [
                {"cause": c, "verdict": "FAIL", "review_ref": "synthetic:comparison"} for c in codes
            ]
        items.append(item)
    obj["items"] = items
    path = tmp_path / name
    path.write_text(json.dumps(obj), "utf-8")
    return load_trace(path, trace_policy(tmp_path))


def rows(tmp_path, causes):
    return analyze_bundle(bundle(tmp_path, causes), (1, 3))


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "profiles.yaml"
    path.write_text(json.dumps(CONFIG), "utf-8")
    return load_profile_registry(path)


def test_normal_answer_and_refusal_not_improvements(tmp_path):
    r = prioritize(rows(tmp_path, [None, "CORRECT_REFUSAL"]), priority_policy())
    assert r["items"] == [] and r["unique_affected_execution_items"] == 0


@pytest.mark.parametrize(
    "causes,expected",
    [
        (["TIMEOUT"], "P0"),
        (["NUMERIC_UNIT_ERROR", "NUMERIC_UNIT_ERROR", None, None], "P1"),
        (["NUMERIC_UNIT_ERROR"] + [None] * 7, "P2"),
        (["STEP_ORDER_ERROR"] + [None] * 7, "P3"),
        (["NUMERIC_UNIT_ERROR"], "REVIEW_REQUIRED"),
    ],
)
def test_priority_rules(tmp_path, causes, expected):
    r = prioritize(rows(tmp_path, causes), priority_policy())
    assert r["items"][0]["priority"] == expected
    assert r["items"][0]["expected_effect"] == "UNVERIFIED_NOT_ESTIMATED"
    assert r["items"][0]["implementation_authorized"] is False


def test_rate_counts_and_merge(tmp_path):
    report = prioritize(
        rows(tmp_path, ["NUMERIC_UNIT_ERROR", "NUMERIC_UNIT_ERROR", None, None]), priority_policy()
    )
    item = report["items"][0]
    assert len(report["items"]) == 1 and item["confirmed_affected_items"] == 2
    assert item["error_rate_denominator"] == 4 and item["confirmed_error_rate"] == 0.5
    assert item["distinct_question_count"] == 2 and item["scope_sample_count"] == 4


def test_uncertain_evidence_not_low_priority_or_assigned_blame(tmp_path):
    report = prioritize(rows(tmp_path, ["SUSPECTED"]), priority_policy())
    assert report["items"]
    for item in report["items"]:
        assert item["priority"] == "REVIEW_REQUIRED"
        assert item["work_queue"] == "EVIDENCE_REVIEW"
        assert item["suggested_owner"] == "REVIEW_REQUIRED"
        assert item["evidence_requests"]


def test_missing_gold_review_request(tmp_path):
    report = prioritize(rows(tmp_path, ["PENDING"]), priority_policy())
    assert report["items"][0]["error_category"] == "GOLD_PENDING"
    assert any(
        r["status"] == "GOLD_REVIEW_REQUIRED"
        for i in report["items"]
        for r in i["evidence_requests"]
    )


@pytest.mark.parametrize(
    "cause,owner",
    [
        ("GOLD_ANSWER_ERROR", "A"),
        ("SOURCE_MISSING", "A"),
        ("TABLE_STRUCTURE_LOSS", "A/B"),
        ("MODEL_FILTER_ERROR", "B"),
        ("NUMERIC_UNIT_ERROR", "C"),
        ("FALSE_REFUSAL", "B/C"),
    ],
)
def test_owner_areas_not_personal_responsibility(tmp_path, cause, owner):
    data = rows(tmp_path, [cause])
    # FALSE_REFUSAL is a computed cause, not a manual semantic check.
    report = prioritize(data, priority_policy())
    assert report["items"][0]["suggested_owner"] == owner
    assert owner_handoffs(report)[owner]


def test_shared_cause_multiple_errors_not_duplicate_items(tmp_path):
    report = prioritize(
        rows(tmp_path, [("NUMERIC_UNIT_ERROR", "FORMAT_VIOLATION")] + [None] * 3), priority_policy()
    )
    assert report["improvement_item_count"] == 2
    assert report["unique_affected_execution_items"] == 1
    downstream = next(i for i in report["items"] if i["error_category"] == "FORMAT_VIOLATION")
    assert (
        downstream["depends_on"]
        and downstream["dependency_semantics"] == "VALIDATION_PREREQUISITE_NOT_PROVEN_CAUSAL_CHAIN"
    )


def test_deterministic_order_and_stable_ids(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR", "STEP_ORDER_ERROR", None, None])
    a = prioritize(data, priority_policy())
    b = prioritize(list(reversed(data)), priority_policy())
    assert a["items"] == b["items"]


def test_repeated_question_does_not_inflate_sample_confidence(tmp_path):
    original = rows(tmp_path, ["NUMERIC_UNIT_ERROR"])[0]
    copies = []
    for n in range(6):
        r = copy.deepcopy(original)
        r["round_index"] = n
        r["diagnosis"]["round_index"] = n
        copies.append(r)
    item = prioritize(copies, priority_policy())["items"][0]
    assert item["confirmed_affected_items"] == 6 and item["distinct_question_count"] == 1
    assert item["eligible_distinct_questions"] == 1 and item["priority"] == "REVIEW_REQUIRED"


def test_scope_and_unknown_versions_not_pooled(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR"])
    other = copy.deepcopy(data[0])
    other["identity"]["config_fingerprint"] = "d" * 64
    other["run_id"] = "different-run"
    other["diagnosis"]["run_id"] = "different-run"
    report = prioritize(data + [other], priority_policy())
    assert len(report["items"]) == 2


def test_missing_versions_requests_evidence(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR", None, None, None])
    for row in data:
        row["identity"]["corpus_version"] = None
    item = prioritize(data, priority_policy())["items"][0]
    assert item["priority"] == "REVIEW_REQUIRED"
    assert any(r["status"] == "CONFIG_VERSION_REQUIRED" for r in item["evidence_requests"])


@pytest.mark.parametrize(
    "update",
    [
        {"min_samples": 0},
        {"recurring_error_rate": float("nan")},
        {"recurring_error_rate": 1.1},
        {"repeat_count": 1},
        {"p0_causes": ("CORRECT",)},
        {"p0_causes": ("NOT_A_CAUSE",)},
    ],
)
def test_invalid_policy(tmp_path, update):
    with pytest.raises(ValueError):
        priority_policy(**update).validate()


def test_invalid_input_and_duplicate(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR"])
    with pytest.raises(ValueError):
        prioritize(data + data, priority_policy())
    bad = copy.deepcopy(data)
    bad[0]["origin"] = "official_hidden"
    with pytest.raises(ValueError):
        prioritize(bad, priority_policy())
    bad = copy.deepcopy(data)
    bad[0]["diagnosis"]["qid"] = "other"
    with pytest.raises(ValueError):
        prioritize(bad, priority_policy())


def test_all_five_plan_modes_and_gold_gate(tmp_path, registry):
    report = prioritize(rows(tmp_path, ["NUMERIC_UNIT_ERROR"]), priority_policy())
    plans = reevaluation_plans(report, registry)
    assert not plans["evaluation_executed"] and plans["real_gold_approved_by_planner"] == 0
    p = plans["plans"][0]
    assert {m["mode"] for m in p["modes"]} == {
        "Regression",
        "Weakness",
        "New/Held-out",
        "A/B",
        "Repeat",
    }
    assert p["comparison_readiness"]["status"] == "AFTER_DATA_UNAVAILABLE"
    for mode in p["modes"]:
        assert mode["approved_available"] == 0 and mode["approved_shortfall"] == 30
        assert (
            not mode["execution_ready"]
            and not mode["freeze_performed"]
            and not mode["run_executed"]
        )
    assert (
        "INDEPENDENCE_AND_FACT_FAMILY_REVIEW_REQUIRED"
        in next(m for m in p["modes"] if m["mode"] == "New/Held-out")["blocked_by"]
    )


def test_profile_question_counts_reused(tmp_path, registry):
    report = prioritize(rows(tmp_path, ["TIMEOUT"]), priority_policy())
    for n in (30, 50, 100):
        plans = reevaluation_plans(report, registry, questions=n)
        assert all(m["requested_questions"] == n for p in plans["plans"] for m in p["modes"])
    with pytest.raises(ValueError):
        reevaluation_plans(report, registry, questions=10)


def test_comparison_reuses_step2_compatibility(tmp_path):
    left = bundle(tmp_path, ["NUMERIC_UNIT_ERROR"], name="a.json")
    obj = left.data
    obj["identity"]["exam_sha256"] = "b" * 64
    path = tmp_path / "b.json"
    path.write_text(json.dumps(obj), "utf-8")
    right = load_trace(path, trace_policy(tmp_path))
    result = comparison_readiness(left, right, axis="repeat", ks=(1,))
    assert result["status"] == "INCOMPATIBLE" and result["effect_status"] == "NOT_VALIDATED"


def test_export_and_source_unchanged(tmp_path):
    report = prioritize(rows(tmp_path, ["NUMERIC_UNIT_ERROR", None, None]), priority_policy())
    before = copy.deepcopy(report)
    out = tmp_path / "out"
    m = export_improvement(report, out, source_manifest={"format": "synthetic-test"})
    assert m["state"] == "complete" and read_improvement(out)[1] == json.loads(json.dumps(report))
    assert report == before
    with pytest.raises(FileExistsError):
        export_improvement(report, out, source_manifest={})
    (out / "priorities.csv").write_text("altered", "utf-8")
    with pytest.raises(ValueError):
        read_improvement(out)


def test_cli_end_to_end_no_adapter_calls(tmp_path, monkeypatch, capsys):
    import brag.evaluate.lab.engine as engine
    from brag.evaluate.lab.cli import main
    from brag.evaluate.lab.trace_commands import export_analysis

    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    cache = root / ".cache/evaluation-lab"
    cache.mkdir(parents=True)
    analysis = cache / "analysis"
    source_rows = rows(tmp_path, ["NUMERIC_UNIT_ERROR", None, None, None])
    export_analysis(source_rows, analysis, source_sha256="a" * 64)
    pol = cache / "policy.yaml"
    pol.write_text(json.dumps(asdict(priority_policy())), "utf-8")
    profiles = cache / "profiles.yaml"
    profiles.write_text(json.dumps(CONFIG), "utf-8")

    def forbidden(*a, **kw):
        raise AssertionError("no Adapter or run")

    monkeypatch.setattr(engine, "make_adapter", forbidden)
    output = cache / "improvement"
    plan = cache / "plans"
    assert (
        main(
            [
                "improvement-build",
                "--analysis",
                str(analysis),
                "--priority-policy",
                str(pol),
                "--out",
                str(output),
            ]
        )
        == 0
    )
    assert main(["improvement-show", "--report", str(output), "--owner", "C"]) == 0
    assert main(["improvement-show", "--report", str(output), "--requests"]) == 0
    assert (
        main(
            [
                "improvement-plan",
                "--report",
                str(output),
                "--profiles-config",
                str(profiles),
                "--out",
                str(plan),
            ]
        )
        == 0
    )
    assert (
        json.loads((plan / "REEVALUATION_PLAN.json").read_text("utf-8"))["evaluation_executed"]
        is False
    )
    import hashlib

    manifest = json.loads((plan / "plan_manifest.json").read_text("utf-8"))
    assert (
        manifest["files"]["REEVALUATION_PLAN.json"]
        == hashlib.sha256((plan / "REEVALUATION_PLAN.json").read_bytes()).hexdigest()
    )
    assert not (root / "runs").exists()
    assert "DO_NOT_LEAK" not in capsys.readouterr().out


def test_false_refusal_denominator_uses_observed_states(tmp_path):
    data = rows(tmp_path, ["FALSE_REFUSAL", None, None, "CORRECT_REFUSAL"])
    report = prioritize(data, priority_policy())
    item = next(i for i in report["items"] if i["error_category"] == "FALSE_REFUSAL")
    assert item["error_rate_denominator"] == 3
    assert item["confirmed_error_rate"] == pytest.approx(1 / 3)


def test_context_evidence_request_not_misrouted_to_source(tmp_path):
    report = prioritize(rows(tmp_path, ["SUSPECTED"]), priority_policy())
    requests = [r for i in report["items"] for r in i["evidence_requests"]]
    assert any(r["status"] == "GENERATION_CONTEXT_REQUIRED" for r in requests)


def test_mixed_confirmed_and_suspected_not_all_confirmed(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR", "NUMERIC_UNIT_ERROR", None, None])
    first = next(
        f for f in data[1]["diagnosis"]["findings"] if f["category"] == "NUMERIC_UNIT_ERROR"
    )
    first["diagnostic_status"] = "SUSPECTED"
    report = prioritize(data, priority_policy())
    item = next(i for i in report["items"] if i["error_category"] == "NUMERIC_UNIT_ERROR")
    assert item["confirmed_affected_items"] == 1 and item["suspected_items"] == 1
    assert item["diagnostic_certainty"] == "MIXED_OR_UNCONFIRMED"


def test_reordering_across_repeat_runs_preserves_item(tmp_path):
    data = rows(tmp_path, ["NUMERIC_UNIT_ERROR"])
    other = copy.deepcopy(data[0])
    other["run_id"] = "repeat-b"
    other["diagnosis"]["run_id"] = "repeat-b"
    a = prioritize(data + [other], priority_policy())
    b = prioritize([other] + data, priority_policy())
    assert a["items"] == b["items"]


def test_no_estimated_score_gain_or_success_probability(tmp_path, registry):
    report = prioritize(rows(tmp_path, ["TIMEOUT"]), priority_policy())
    plan = reevaluation_plans(report, registry)
    text = json.dumps([report, plan])
    assert "expected_score_gain" not in text and "success_probability" not in text
    assert all(i["review_required"] for i in report["items"])


def test_comparison_incompatibility_blocks_ab_plan(tmp_path, registry):
    report = prioritize(rows(tmp_path, ["NUMERIC_UNIT_ERROR"]), priority_policy())
    plan = reevaluation_plans(
        report, registry, comparison={"status": "INCOMPATIBLE", "reasons": ["MISMATCH:exam_sha256"]}
    )
    ab = next(m for m in plan["plans"][0]["modes"] if m["mode"] == "A/B")
    assert "COMPARISON_NOT_READY" in ab["blocked_by"] and ab["execution_ready"] is False


def test_real_origin_does_not_grant_execution(tmp_path, registry):
    data = rows(tmp_path, ["TIMEOUT"])
    data[0]["origin"] = "approved_non_hidden"
    report = prioritize(data, priority_policy())
    plan = reevaluation_plans(report, registry)
    assert all(not m["execution_ready"] for p in plan["plans"] for m in p["modes"])


def test_tampered_analysis_export_is_rejected(tmp_path):
    from brag.evaluate.lab.trace_commands import export_analysis, read_analysis_report

    data = rows(tmp_path, [None])
    out = tmp_path / "analysis"
    export_analysis(data, out, source_sha256="a" * 64)
    (out / "analysis.jsonl").write_text("{}", "utf-8")
    with pytest.raises(ValueError):
        read_analysis_report(out)


@pytest.mark.parametrize(
    "update",
    [
        {"priority_policy_version": "unknown"},
    ],
)
def test_report_input_cannot_silently_change_diagnostic_policy(tmp_path, update):
    data = rows(tmp_path, ["TIMEOUT"])
    data[0]["diagnosis"]["diagnostic_policy_version"] = "unknown"
    with pytest.raises(ValueError):
        prioritize(data, priority_policy())


def test_draft_pool_stays_unapproved_without_freeze(tmp_path, registry):
    from test_lab_phase2_step1 import corpus as make_corpus
    from test_lab_phase2_step4 import curated

    from brag.evaluate.lab.offline_questions import generate_single_spec

    corpus = make_corpus.__wrapped__()
    fact = curated(corpus)
    spec = fact.specification
    candidates = generate_single_spec(
        corpus,
        (spec,),
        requested=1,
        seed=0,
        verified_source_fact_hashes=frozenset({spec.fingerprint}),
    ).candidates
    report = prioritize(rows(tmp_path, ["NUMERIC_UNIT_ERROR"]), priority_policy())
    report["items"][0]["models"] = []
    report["items"][0]["content_domains"] = []
    plans = reevaluation_plans(
        report, registry, candidates=candidates, corpus=corpus, source_records=(fact.verification,)
    )
    assert plans["plans"][0]["allocation_preview"]["acquired"] == 1
    assert plans["plans"][0]["allocation_preview"]["approved"] == 0
    assert candidates[0].sidecar.status.value == "DRAFT"
    assert all(not m["freeze_performed"] for m in plans["plans"][0]["modes"])


def test_unclear_criteria_requests_policy_not_only_more_samples(tmp_path):
    report = prioritize(rows(tmp_path, ["CRITERIA_UNCLEAR"]), priority_policy())
    assert any(
        r["status"] == "POLICY_REVIEW_REQUIRED"
        for i in report["items"]
        for r in i["evidence_requests"]
    )


def test_missing_comparison_generates_explicit_request(tmp_path, registry):
    report = prioritize(rows(tmp_path, ["TIMEOUT"]), priority_policy())
    plan = reevaluation_plans(report, registry)
    assert (
        plan["plans"][0]["additional_evidence_requests"][0]["status"] == "CONFIG_VERSION_REQUIRED"
    )
