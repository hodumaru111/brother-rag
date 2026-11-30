"""Synthetic contracts only; no team approvals, actual Gold, or RAG calls."""

from __future__ import annotations

import copy
import json
from dataclasses import asdict, replace

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab.execution_contracts import (
    ACTIONS,
    PreflightEvidence,
    bind_frozen_fixture,
    binding_fingerprint,
    compare_execution_bindings,
    export_binding,
    inspect_output,
    preflight,
    validate_approval,
)
from brag.evaluate.lab.policy_registry import (
    PolicyError,
    PolicyRegistry,
    changed_rules,
    policy_fingerprint,
    policy_sync_gate,
    validate_policy,
)

NOW = "2026-11-26T12:00:00+09:00"


def policy(**changes):
    p = {
        "policy_id": "fixture-policy",
        "policy_version": "v1",
        "policy_type": "MOCK",
        "source_reference": {
            "reference": "TEST:fixture-source",
            "sha256": "a" * 64,
            "verification": "SYNTHETIC_FIXTURE",
        },
        "published_at": "2026-11-25T12:00:00+09:00",
        "effective_at": "2026-11-25T12:27:00+09:00",
        "applicable_scope": ["SYNTHETIC_FIXTURE", "SELF_EVALUATION"],
        "scoring_rules": {"fixture_only": "not_an_official_score"},
        "review_status": "APPROVED",
        "approved_by": ["TEST:reviewer"],
        "approved_at": "2026-11-25T13:00:00+09:00",
        "approval_context": "SYNTHETIC_FIXTURE",
        "supersedes": None,
        "unresolved_rules": [],
    }
    p.update(changes)
    p["policy_fingerprint"] = policy_fingerprint(p)
    return p


def observation(p):
    return {
        "available": True,
        "reference": p["source_reference"]["reference"],
        "sha256": p["source_reference"]["sha256"],
        "policy_id": p["policy_id"],
        "policy_version": p["policy_version"],
    }


def binding(p=None, **changes):
    p = p or policy()
    b = {
        "binding_version": 1,
        "scope": "SYNTHETIC_FIXTURE",
        "purpose": "TEST:offline",
        "exam_id": "fixture-exam",
        "exam_sha256": "b" * 64,
        "gold_version": "test-v1",
        "gold_sha256": "c" * 64,
        "corpus_version": "test-v1",
        "corpus_manifest_sha256": "d" * 64,
        "chunks_sha256": "e" * 64,
        "chunking_version": "test-v1",
        "index_version": "test-v1",
        "config_fingerprint": "f" * 64,
        "policy_id": p["policy_id"],
        "policy_version": p["policy_version"],
        "policy_fingerprint": p["policy_fingerprint"],
        "adapter": "mock-contract-only",
        "target_environment": "TEST:isolated",
        "models": ["TEST:configured-model"],
        "question_count": 30,
        "repeats": 2,
        "limits": {"max_llm_calls": 0, "max_embedding_calls": 0, "max_cost_usd": 0},
    }
    b.update(changes)
    return b


def approval(b, **changes):
    a = {
        "approval_version": 1,
        "approval_context": "SYNTHETIC_FIXTURE",
        "approver": "TEST:unit",
        "approved_at": "2026-11-26T11:00:00+09:00",
        "expires_at": "2026-11-26T13:00:00+09:00",
        "purpose": b["purpose"],
        "subject_fingerprint": binding_fingerprint(b),
        "limits": copy.deepcopy(b["limits"]),
        "provider_limits_confirmed": True,
    }
    a.update(changes)
    return a


def evidence(b, **changes):
    fields = {k: True for k in ACTIONS}
    fields.update(changes)
    return PreflightEvidence(binding_fingerprint(b), b["scope"] == "SYNTHETIC_FIXTURE", **fields)


def check(p=None, b=None, a=None, e=None):
    p = p or policy()
    b = b or binding(p)
    return preflight(b, p, observation(p), a or approval(b), e or evidence(b), now=NOW)


def test_register_conflict_and_readonly_prior_version(tmp_path):
    reg = PolicyRegistry(tmp_path / "registry")
    first = policy()
    reg.register(first)
    path = tmp_path / "registry/fixture-policy/v1.json"
    original = path.read_bytes()
    with pytest.raises(PolicyError, match="conflict"):
        reg.register(first)
    second = policy(
        policy_version="v2",
        supersedes={
            "policy_id": first["policy_id"],
            "policy_version": first["policy_version"],
            "policy_fingerprint": first["policy_fingerprint"],
        },
        scoring_rules={"fixture_only": "changed"},
    )
    reg.register(second)
    assert path.read_bytes() == original
    assert changed_rules(first, second)["changed_rules"] == ["fixture_only"]
    assert reg.read("fixture-policy", "v1") == first


def test_tampered_policy_file_fails(tmp_path):
    reg = PolicyRegistry(tmp_path)
    reg.register(policy())
    path = tmp_path / "fixture-policy/v1.json"
    p = policy()
    p["scoring_rules"]["fixture_only"] = "tampered"
    path.write_text(json.dumps(p), "utf-8")
    with pytest.raises(PolicyError, match="fingerprint"):
        reg.read("fixture-policy", "v1")


@pytest.mark.parametrize("kind", ["MOCK", "SELF", "FMT_DIAGNOSTIC", "OFFICIAL_CANDIDATE", "CUSTOM"])
def test_policy_types_are_distinct(kind):
    assert validate_policy(policy(policy_type=kind))["policy_type"] == kind


@pytest.mark.parametrize("state", ["DRAFT", "REVIEW_REQUIRED", "SUPERSEDED"])
def test_unapproved_policy_blocked(state):
    p = policy(review_status=state, approved_by=[], approved_at=None, approval_context="NONE")
    assert (
        policy_sync_gate(p, observation(p), scope="SYNTHETIC_FIXTURE", now=NOW, synthetic=True)[
            "state"
        ]
        == "REVIEW_REQUIRED"
    )


def test_unresolved_formula_cannot_be_approved():
    with pytest.raises(PolicyError, match="unresolved"):
        validate_policy(policy(policy_type="OFFICIAL_CANDIDATE", unresolved_rules=["pair_min"]))


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"available": False}, "SOURCE_UNAVAILABLE"),
        ({"sha256": "b" * 64}, "UPDATE_REQUIRED"),
        ({"policy_version": "v2"}, "UPDATE_REQUIRED"),
    ],
)
def test_source_sync_states(change, expected):
    p = policy()
    obs = {**observation(p), **change}
    assert (
        policy_sync_gate(p, obs, scope="SYNTHETIC_FIXTURE", now=NOW, synthetic=True)["state"]
        == expected
    )


def test_sync_scope_and_time_and_fixture_block():
    p = policy()
    for scope, now, synthetic in [
        ("not-allowed", NOW, True),
        ("SYNTHETIC_FIXTURE", "2026-11-25T12:00:00+09:00", True),
        ("SELF_EVALUATION", NOW, False),
    ]:
        assert (
            policy_sync_gate(p, observation(p), scope=scope, now=now, synthetic=synthetic)["state"]
            == "BLOCKED"
        )
    assert (
        policy_sync_gate(p, observation(p), scope="SYNTHETIC_FIXTURE", now=NOW, synthetic=True)[
            "state"
        ]
        == "SYNCED"
    )


@pytest.mark.parametrize("field", ["published_at", "effective_at", "approved_at"])
def test_timezone_mandatory(field):
    with pytest.raises(ValueError):
        validate_policy(policy(**{field: "2026-11-26T11:00:00"}))


@pytest.mark.parametrize(
    "field,value",
    [
        ("config_fingerprint", "1" * 64),
        ("exam_sha256", "2" * 64),
        ("gold_sha256", "3" * 64),
        ("corpus_manifest_sha256", "4" * 64),
        ("policy_fingerprint", "5" * 64),
        ("models", ["TEST:other-model"]),
        ("repeats", 3),
        ("target_environment", "TEST:other"),
        ("adapter", "other"),
        ("chunking_version", "v2"),
        ("index_version", "v2"),
    ],
)
def test_approval_cannot_follow_changed_subject(field, value):
    b = binding()
    a = approval(b)
    with pytest.raises(PolicyError, match="subject_changed"):
        validate_approval(a, {**b, field: value}, now=NOW)


def test_changed_budget_also_invalidates_approval():
    b = binding()
    a = approval(b)
    updated = {**b, "limits": {**b["limits"], "max_cost_usd": 1}}
    with pytest.raises(PolicyError, match="subject_changed"):
        validate_approval(a, updated, now=NOW)
    with pytest.raises(PolicyError, match="budget_changed"):
        validate_approval({**a, "limits": updated["limits"]}, b, now=NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"approver": ""},
        {"approved_at": "2026-11-26T13:00:00+09:00"},
        {"expires_at": NOW},
        {"purpose": "other"},
        {"provider_limits_confirmed": "yes"},
        {"limits": None},
        {"limits": {"max_llm_calls": True, "max_embedding_calls": 0, "max_cost_usd": 0}},
        {"limits": {"max_llm_calls": 0, "max_embedding_calls": 0, "max_cost_usd": float("nan")}},
    ],
)
def test_invalid_or_expired_approval(change):
    b = binding()
    with pytest.raises(ValueError):
        validate_approval(approval(b, **change), b, now=NOW)


def test_synthetic_approval_not_real_team_authority():
    b = binding(scope="SELF_EVALUATION")
    with pytest.raises(PolicyError, match="fixture_approval"):
        validate_approval(approval(b), b, now=NOW)


@pytest.mark.parametrize("field", list(ACTIONS))
def test_preflight_missing_checks_have_specific_actions(field):
    b = binding()
    report = check(b=b, e=evidence(b, **{field: None}))
    row = next(c for c in report["checks"] if c["check"] == field)
    assert row["status"] == "BLOCKED" and row["observation"] == "NOT_OBSERVED"
    assert row["required_action"] == ACTIONS[field]
    assert not report["contracts_ready"] and not report["execution_ready"]


def test_all_synthetic_contracts_pass_without_running_adapter(monkeypatch):
    import brag.evaluate.lab.engine as engine

    def fail(*a, **kw):
        raise AssertionError("no actual execution")

    monkeypatch.setattr(engine, "make_adapter", fail)
    result = check()
    assert result["contracts_ready"]
    assert not result["execution_ready"] and result["paid_api_calls"] == 0
    assert result["policy_score_status"] == "NOT_COMPUTED"


def test_real_gold_and_trace_are_not_inferred():
    b = binding(scope="SELF_EVALUATION")
    e = evidence(b, gold_approved=False, corpus_integrity=None)
    result = preflight(b, policy(), observation(policy()), None, e, now=NOW)
    assert not result["execution_ready"]
    assert any(c["check"] == "gold_approved" and c["status"] == "BLOCKED" for c in result["checks"])


def test_preflight_evidence_subject_and_bool_validation():
    b = binding()
    with pytest.raises(PolicyError, match="subject_changed"):
        check(b=b, e=replace(evidence(b), subject_fingerprint="0" * 64))
    with pytest.raises(PolicyError, match="attestation"):
        check(b=b, e=evidence(b, gold_approved="approved"))


def test_binding_export_and_comparison_preserve_source(tmp_path):
    b = binding()
    path = tmp_path / "sidecar.json"
    export_binding(b, path, approval=approval(b))
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        export_binding(b, path)
    assert path.read_bytes() == before
    assert compare_execution_bindings(b, b)["compatible"]
    for field in ("policy_version", "exam_id"):
        changed = {**b, field: "other"}
        assert compare_execution_bindings(b, changed)["comparison_status"] == "BLOCKED"


def test_frozen_bridge_reuses_existing_verifier(tmp_path):
    from test_lab_exam_freeze import approve
    from test_lab_exam_profiles import CONFIG

    from brag.evaluate.lab.contracts import Difficulty
    from brag.evaluate.lab.exam_freeze import build_fixture, freeze_fixture, write_new
    from brag.evaluate.lab.exam_profiles import load_profile_registry

    config = tmp_path / "profiles.yaml"
    config.write_text(json.dumps(CONFIG), "utf-8")
    profile = load_profile_registry(config).select("balanced", focus_tags=())
    draft = build_fixture(profile, Difficulty.MIXED, exam_id="fixture", exam_version="v1")
    review = approve(draft)
    review_sha = write_new(tmp_path / "review.json", review)
    frozen = freeze_fixture(draft, review, review_file_sha256=review_sha)
    path = tmp_path / "exam.json"
    sha = write_new(path, frozen)
    derived = {
        "binding_version",
        "scope",
        "exam_id",
        "exam_sha256",
        "gold_sha256",
        "question_count",
        "policy_id",
        "policy_version",
        "policy_fingerprint",
    }
    metadata = {k: v for k, v in binding().items() if k not in derived}
    result = bind_frozen_fixture(path, sha, policy=policy(), metadata=metadata)
    assert result["exam_sha256"] == frozen["exam_sha256"]
    assert result["gold_sha256"] == frozen["gold_sha256"]
    draft_path = tmp_path / "draft.json"
    draft_sha = write_new(draft_path, draft)
    with pytest.raises(ValueError):
        bind_frozen_fixture(draft_path, draft_sha, policy=policy(), metadata=metadata)


def test_output_duplicate_check_creates_nothing(tmp_path):
    path = tmp_path / "new-output"
    assert inspect_output(path)["duplicate_execution_absent"]
    assert not path.exists()
    path.mkdir()
    assert not inspect_output(path)["duplicate_execution_absent"]


def test_cli_policy_and_preflight_safe_export(tmp_path, monkeypatch, capsys):
    from brag.evaluate.lab.cli import main

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    cache = root / ".cache/evaluation-lab"
    cache.mkdir(parents=True)

    def save(name, value):
        p = cache / name
        p.write_text(json.dumps(value), "utf-8")
        return str(p)

    p = policy()
    b = binding()
    reg = str(cache / "registry")
    assert main(["policy-register", "--file", save("p.json", p), "--registry", reg]) == 0
    base = [
        "--registry",
        reg,
        "--policy-id",
        p["policy_id"],
        "--policy-version",
        p["policy_version"],
        "--observation",
        save("obs.json", observation(p)),
        "--now",
        NOW,
    ]
    assert (
        main(
            [
                "policy-sync",
                *base,
                "--scope",
                "SYNTHETIC_FIXTURE",
                "--synthetic",
                "--out",
                str(cache / "sync.json"),
            ]
        )
        == 0
    )
    args = [
        "execution-preflight",
        *base,
        "--binding",
        save("b.json", b),
        "--approval",
        save("a.json", approval(b)),
        "--evidence",
        save("e.json", asdict(evidence(b))),
        "--out",
        str(cache / "preflight.json"),
    ]
    assert main(args) == 0
    result = json.loads((cache / "preflight.json").read_bytes())
    assert result["contracts_ready"] and not result["execution_ready"]
    assert main(args) == 2  # duplicate output must not overwrite
    secret = "DO_NOT_PRINT_CREDENTIAL"
    save("e.json", {**asdict(evidence(b)), "api_key": secret})
    args[-1] = str(cache / "invalid.json")
    assert main(args) == 2
    assert secret not in capsys.readouterr().out
    assert not (root / "runs").exists()


def test_registry_rejects_path_escape_and_unknown_fields(tmp_path):
    p = policy(policy_id="../escape")
    with pytest.raises(ValueError):
        PolicyRegistry(tmp_path).register(p)
    p = policy()
    p["unknown"] = "must-reject"
    with pytest.raises(ValueError):
        validate_policy(p)


def test_policy_nonfinite_values_rejected():
    with pytest.raises(PolicyError, match="non_json"):
        validate_policy(policy(scoring_rules={"invalid": float("nan")}))


def test_future_policy_approval_blocked():
    p = policy(approved_at="2026-11-27T12:00:00+09:00")
    assert (
        policy_sync_gate(p, observation(p), scope="SYNTHETIC_FIXTURE", now=NOW, synthetic=True)[
            "reason"
        ]
        == "policy_approval_not_current"
    )


def test_preflight_approval_failure_is_specific():
    p = policy()
    b = binding(p)
    report = preflight(b, p, observation(p), approval(b, expires_at=NOW), evidence(b), now=NOW)
    row = next(c for c in report["checks"] if c["check"] == "execution_approval")
    assert row["required_action"] == "approval_not_current"
