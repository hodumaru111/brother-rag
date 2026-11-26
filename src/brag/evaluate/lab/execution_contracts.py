"""Execution sidecar and offline preflight only; no transport or budget spending."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from pathlib import Path

from .corpus import digest, require_hash, require_text
from .exam_freeze import read_pinned, verify_frozen, write_new
from .paths import _no_links, validate_run_id
from .policy_registry import PolicyError, exact, policy_sync_gate, timestamp, validate_policy

LIMIT_KEYS = {"max_llm_calls", "max_embedding_calls", "max_cost_usd"}
BINDING_FIELDS = {
    "binding_version",
    "scope",
    "purpose",
    "exam_id",
    "exam_sha256",
    "gold_version",
    "gold_sha256",
    "corpus_version",
    "corpus_manifest_sha256",
    "chunks_sha256",
    "chunking_version",
    "index_version",
    "config_fingerprint",
    "policy_id",
    "policy_version",
    "policy_fingerprint",
    "adapter",
    "target_environment",
    "models",
    "question_count",
    "repeats",
    "limits",
}
APPROVAL_FIELDS = {
    "approval_version",
    "approval_context",
    "approver",
    "approved_at",
    "expires_at",
    "purpose",
    "subject_fingerprint",
    "limits",
    "provider_limits_confirmed",
}
HASH_FIELDS = (
    "exam_sha256",
    "gold_sha256",
    "corpus_manifest_sha256",
    "chunks_sha256",
    "config_fingerprint",
    "policy_fingerprint",
)


def limits_valid(value):
    exact(value, LIMIT_KEYS)
    for key in ("max_llm_calls", "max_embedding_calls"):
        if type(value[key]) is not int or value[key] < 0:
            raise PolicyError("invalid_call_limit")
    cost = value["max_cost_usd"]
    if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
        raise PolicyError("invalid_cost_limit")


def validate_binding(value):
    exact(value, BINDING_FIELDS)
    if type(value["binding_version"]) is not int or value["binding_version"] != 1:
        raise PolicyError("unsupported_binding_version")
    if value["scope"] not in {"SYNTHETIC_FIXTURE", "SELF_EVALUATION"}:
        raise PolicyError("unauthorized_exam_scope")
    for key in ("exam_id", "policy_id", "policy_version"):
        validate_run_id(value[key])
    for key in HASH_FIELDS:
        require_hash(value[key])
    for key in (
        "purpose",
        "gold_version",
        "corpus_version",
        "chunking_version",
        "index_version",
        "adapter",
        "target_environment",
    ):
        require_text(value[key])
    if not isinstance(value["models"], list) or not value["models"]:
        raise PolicyError("missing_models")
    if len(set(value["models"])) != len(value["models"]):
        raise PolicyError("duplicate_models")
    for model in value["models"]:
        require_text(model)
    for key in ("question_count", "repeats"):
        if type(value[key]) is not int or value[key] < 1:
            raise PolicyError("invalid_execution_size")
    limits_valid(value["limits"])
    return value


def binding_fingerprint(value):
    validate_binding(value)
    return digest(value)


def bind_frozen_fixture(path, file_sha256, *, policy, metadata):
    """Bridge to existing freeze verifier. Actual Gold/freeze remains disabled."""
    value, _ = read_pinned(Path(path), file_sha256)
    verify_frozen(value)
    validate_policy(policy)
    value_binding = {
        **metadata,
        "binding_version": 1,
        "scope": "SYNTHETIC_FIXTURE",
        "exam_id": value["exam_id"],
        "exam_sha256": value["exam_sha256"],
        "gold_sha256": value["gold_sha256"],
        "question_count": len(value["items"]),
        "policy_id": policy["policy_id"],
        "policy_version": policy["policy_version"],
        "policy_fingerprint": policy["policy_fingerprint"],
    }
    validate_binding(value_binding)
    return value_binding


def export_binding(value, path, *, approval=None):
    validate_binding(value)
    subject = binding_fingerprint(value)
    if approval is not None:
        validate_approval(approval, value)
    return write_new(
        Path(path),
        {
            "contract_version": "lab-execution-sidecar-1",
            "binding": value,
            "subject_fingerprint": subject,
            "approval_fingerprint": digest(approval) if approval is not None else None,
            "execution_authorized": False,
        },
    )


def validate_approval(approval, binding, *, now=None):
    exact(approval, APPROVAL_FIELDS)
    validate_binding(binding)
    if type(approval["approval_version"]) is not int or approval["approval_version"] != 1:
        raise PolicyError("unsupported_approval_version")
    if approval["approval_context"] not in {"TEAM_ATTESTATION", "SYNTHETIC_FIXTURE"}:
        raise PolicyError("invalid_approval_context")
    require_text(approval["approver"])
    approved, expires = timestamp(approval["approved_at"]), timestamp(approval["expires_at"])
    if expires <= approved:
        raise PolicyError("invalid_approval_interval")
    if now is not None and not approved <= timestamp(now) < expires:
        raise PolicyError("approval_not_current")
    if approval["subject_fingerprint"] != binding_fingerprint(binding):
        raise PolicyError("approval_subject_changed")
    if approval["purpose"] != binding["purpose"]:
        raise PolicyError("approval_purpose_mismatch")
    limits_valid(approval["limits"])
    if approval["limits"] != binding["limits"]:
        raise PolicyError("approval_budget_changed")
    if type(approval["provider_limits_confirmed"]) is not bool:
        raise PolicyError("invalid_provider_confirmation")
    if (
        approval["approval_context"] == "SYNTHETIC_FIXTURE"
        and binding["scope"] != "SYNTHETIC_FIXTURE"
    ):
        raise PolicyError("fixture_approval_cannot_authorize_real_execution")
    return approval


@dataclass(frozen=True)
class PreflightEvidence:
    """Caller-supplied attestations, never automatic proof of source/Gold ownership.

    None means NOT_OBSERVED. A future transport must independently verify checks.
    No key strings, question/answer bodies, endpoints, or credential paths accepted.
    """

    subject_fingerprint: str
    synthetic_fixture: bool
    gold_approved: bool | None = None
    exam_frozen: bool | None = None
    corpus_integrity: bool | None = None
    target_config_confirmed: bool | None = None
    materials_authorized: bool | None = None
    hidden_materials_excluded: bool | None = None
    credentials_present: bool | None = None
    repeat_cache_compatible: bool | None = None
    output_writable: bool | None = None
    duplicate_execution_absent: bool | None = None
    existing_runs_preserved: bool | None = None

    def validate(self, binding):
        require_hash(self.subject_fingerprint)
        if self.subject_fingerprint != binding_fingerprint(binding):
            raise PolicyError("preflight_subject_changed")
        if type(self.synthetic_fixture) is not bool:
            raise PolicyError("invalid_evidence_scope")
        for key, value in asdict(self).items():
            if key not in {"subject_fingerprint", "synthetic_fixture"}:
                if value is not None and type(value) is not bool:
                    raise PolicyError("invalid_preflight_attestation")
        if self.synthetic_fixture != (binding["scope"] == "SYNTHETIC_FIXTURE"):
            raise PolicyError("preflight_scope_mismatch")


ACTIONS = {
    "gold_approved": "obtain_independent_gold_review_and_team_approval",
    "exam_frozen": "verify_pinned_exam_and_gold_before_execution",
    "corpus_integrity": "verify_allowed_corpus_manifest_chunks_and_index_hashes",
    "target_config_confirmed": "confirm_target_models_config_and_environment",
    "materials_authorized": "provide_self_evaluation_material_provenance",
    "hidden_materials_excluded": "verify_no_official_hidden_materials",
    "credentials_present": "securely_configure_credentials_without_recording_values",
    "repeat_cache_compatible": "review_independent_repeat_and_cache_policy",
    "output_writable": "verify_authorized_output_location_without_overwriting",
    "duplicate_execution_absent": "check_existing_results_and_execution_lock",
    "existing_runs_preserved": "verify_existing_run_manifest_and_file_hashes",
}


def preflight(binding, policy, observation, approval, evidence, *, now):
    validate_binding(binding)
    validate_policy(policy)
    timestamp(now)
    evidence.validate(binding)
    checks = []

    def add(name, ok, action):
        checks.append(
            {
                "check": name,
                "status": "PASS" if ok else "BLOCKED",
                "required_action": None if ok else action,
            }
        )

    add(
        "policy_binding",
        (binding["policy_id"], binding["policy_version"], binding["policy_fingerprint"])
        == (policy["policy_id"], policy["policy_version"], policy["policy_fingerprint"]),
        "select_exact_pinned_policy_version",
    )
    sync = policy_sync_gate(
        policy, observation, scope=binding["scope"], now=now, synthetic=evidence.synthetic_fixture
    )
    add("policy_sync", sync["state"] == "SYNCED", sync["reason"])
    approval_error = "explicit_execution_and_budget_approval_required"
    valid_approval = False
    if approval is not None:
        try:
            validate_approval(approval, binding, now=now)
            valid_approval = True
        except (ValueError, TypeError, KeyError) as exc:
            approval_error = (
                str(exc) if isinstance(exc, PolicyError) else "invalid_approval_contract"
            )
    add("execution_approval", valid_approval, approval_error)
    add(
        "provider_limits",
        valid_approval and approval["provider_limits_confirmed"] is True,
        "confirm_provider_limits_without_claiming_unknown_conditions",
    )
    for key, action in ACTIONS.items():
        observed = getattr(evidence, key)
        add(key, observed is True, action)
        checks[-1]["observation"] = "NOT_OBSERVED" if observed is None else "ATTESTED"
    # Neither metadata nor a synthetic fixture grants execution authority.
    add(
        "real_adapter_and_runtime_guard",
        False,
        "future_step_requires_verified_adapter_request_boundary_budget_guard_and_separate_approval",
    )
    return {
        "contract_version": "lab-preflight-1",
        "scope": binding["scope"],
        "subject_fingerprint": binding_fingerprint(binding),
        "policy_sync": sync,
        "checks": checks,
        "contracts_ready": all(c["status"] == "PASS" for c in checks[:-1]),
        "execution_ready": False,
        "evaluation_executed": False,
        "paid_api_calls": 0,
        "evidence_kind": "SYNTHETIC_FIXTURE"
        if evidence.synthetic_fixture
        else "CALLER_ATTESTATION",
        "policy_score_status": "NOT_COMPUTED",
        "approval_authentication": "NOT_CRYPTOGRAPHICALLY_VERIFIED",
    }


def compare_execution_bindings(before, after):
    validate_binding(before)
    validate_binding(after)
    changed = sorted(key for key in BINDING_FIELDS if before[key] != after[key])
    return {
        "compatible": not changed,
        "changed_fields": changed,
        "comparison_status": "MATCHING_CONTRACTS_ONLY" if not changed else "BLOCKED",
        "performance_effect": "NOT_VALIDATED",
    }


def inspect_output(path: Path, *, existing_run: Path | None = None):
    """Read-only structural check; does not acquire a lock or prove write permission."""
    _no_links(path)
    if existing_run is not None:
        _no_links(existing_run)
    return {
        "duplicate_execution_absent": not path.exists(),
        "parent_exists": path.parent.is_dir(),
        "write_permission": "NOT_OBSERVED",
        "lock_acquired": False,
    }
