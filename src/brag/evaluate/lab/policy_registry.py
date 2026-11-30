"""Immutable Lab policy versions. No scoring or online policy fetch is performed."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .corpus import digest, require_hash, require_text
from .exam_freeze import write_new
from .paths import _no_links, validate_run_id

TYPES = {"MOCK", "SELF", "FMT_DIAGNOSTIC", "OFFICIAL_CANDIDATE", "CUSTOM"}
STATUSES = {"DRAFT", "REVIEW_REQUIRED", "APPROVED", "SUPERSEDED"}
FIELDS = {
    "policy_id",
    "policy_version",
    "policy_type",
    "source_reference",
    "published_at",
    "effective_at",
    "applicable_scope",
    "scoring_rules",
    "review_status",
    "approved_by",
    "approved_at",
    "approval_context",
    "policy_fingerprint",
    "supersedes",
    "unresolved_rules",
}


class PolicyError(ValueError):
    pass


def timestamp(value):
    if not isinstance(value, str):
        raise PolicyError("timezone_required")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise PolicyError("invalid_timestamp") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise PolicyError("timezone_required")
    return result


def exact(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise PolicyError("unexpected_or_missing_fields")


def policy_fingerprint(value):
    return digest({k: v for k, v in value.items() if k != "policy_fingerprint"})


def validate_policy(value):
    exact(value, FIELDS)
    try:
        json.dumps(value, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise PolicyError("non_json_policy_value") from exc
    validate_run_id(value["policy_id"])
    validate_run_id(value["policy_version"])
    if value["policy_type"] not in TYPES or value["review_status"] not in STATUSES:
        raise PolicyError("invalid_policy_kind_or_status")
    exact(value["source_reference"], {"reference", "sha256", "verification"})
    for key in ("reference", "verification"):
        require_text(value["source_reference"][key])
    require_hash(value["source_reference"]["sha256"])
    published = timestamp(value["published_at"])
    effective = timestamp(value["effective_at"])
    if effective < published:
        raise PolicyError("effective_before_publication")
    if not isinstance(value["applicable_scope"], list) or not value["applicable_scope"]:
        raise PolicyError("missing_scope")
    for scope in value["applicable_scope"]:
        require_text(scope)
    if not isinstance(value["scoring_rules"], dict) or not value["scoring_rules"]:
        raise PolicyError("missing_rules")
    if not isinstance(value["unresolved_rules"], list):
        raise PolicyError("invalid_unresolved_rules")
    for rule in value["unresolved_rules"]:
        require_text(rule)
    if value["approval_context"] not in {"NONE", "SYNTHETIC_FIXTURE", "TEAM_ATTESTATION"}:
        raise PolicyError("invalid_approval_context")
    if not isinstance(value["approved_by"], list):
        raise PolicyError("invalid_approvers")
    for person in value["approved_by"]:
        require_text(person)
    if value["review_status"] == "APPROVED":
        if value["unresolved_rules"] or not value["approved_by"]:
            raise PolicyError("unresolved_or_unapproved_policy")
        approved = timestamp(value["approved_at"])
        if approved < published or value["approval_context"] == "NONE":
            raise PolicyError("invalid_policy_approval")
    elif (
        value["approved_by"]
        or value["approved_at"] is not None
        or value["approval_context"] != "NONE"
    ):
        raise PolicyError("approval_metadata_on_unapproved_policy")
    if value["supersedes"] is not None:
        exact(value["supersedes"], {"policy_id", "policy_version", "policy_fingerprint"})
        for key in ("policy_id", "policy_version"):
            validate_run_id(value["supersedes"][key])
        require_hash(value["supersedes"]["policy_fingerprint"])
        if value["supersedes"]["policy_id"] != value["policy_id"]:
            raise PolicyError("cross_policy_supersedes")
    require_hash(value["policy_fingerprint"])
    if value["policy_fingerprint"] != policy_fingerprint(value):
        raise PolicyError("policy_fingerprint_mismatch")
    return value


class PolicyRegistry:
    """Append-only local records. Team attestation is not a cryptographic signature."""

    def __init__(self, root: Path):
        self.root = Path(root)
        _no_links(self.root)

    def _path(self, policy_id, version):
        validate_run_id(policy_id)
        validate_run_id(version)
        path = self.root / policy_id / (version + ".json")
        _no_links(path)
        return path

    def read(self, policy_id, version):
        path = self._path(policy_id, version)
        value = json.loads(path.read_bytes())
        validate_policy(value)
        if (value["policy_id"], value["policy_version"]) != (policy_id, version):
            raise PolicyError("registry_identity_mismatch")
        return value

    def register(self, value):
        validate_policy(value)
        previous = value["supersedes"]
        if previous:
            old = self.read(previous["policy_id"], previous["policy_version"])
            if old["policy_fingerprint"] != previous["policy_fingerprint"]:
                raise PolicyError("superseded_policy_changed")
            if old["policy_version"] == value["policy_version"]:
                raise PolicyError("cannot_supersede_same_version")
        path = self._path(value["policy_id"], value["policy_version"])
        try:
            return write_new(path, value)
        except FileExistsError as exc:
            raise PolicyError("policy_version_conflict") from exc


def changed_rules(before, after):
    validate_policy(before)
    validate_policy(after)
    keys = sorted(set(before["scoring_rules"]) | set(after["scoring_rules"]))
    changed = [
        key for key in keys if before["scoring_rules"].get(key) != after["scoring_rules"].get(key)
    ]
    metadata = [
        key
        for key in ("applicable_scope", "effective_at", "unresolved_rules", "review_status")
        if before[key] != after[key]
    ]
    return {
        "changed_rules": changed,
        "affected_features": changed,
        "changed_metadata": metadata,
        "requires_review": bool(changed or metadata),
    }


def policy_sync_gate(policy, observation, *, scope, now, synthetic=False):
    validate_policy(policy)
    timestamp(now)
    exact(observation, {"available", "reference", "sha256", "policy_id", "policy_version"})
    if type(observation["available"]) is not bool:
        raise PolicyError("invalid_source_availability")

    def result(state, reason):
        return {
            "state": state,
            "reason": reason,
            "policy_fingerprint": policy["policy_fingerprint"],
            "official_score_authorized": False,
            "online_freshness_verified": False,
        }

    if not observation["available"]:
        return result("SOURCE_UNAVAILABLE", "provide_authorized_source_snapshot")
    require_hash(observation["sha256"])
    if (
        observation["reference"] != policy["source_reference"]["reference"]
        or observation["sha256"] != policy["source_reference"]["sha256"]
        or observation["policy_id"] != policy["policy_id"]
        or observation["policy_version"] != policy["policy_version"]
    ):
        return result("UPDATE_REQUIRED", "register_changed_source_as_new_version")
    if scope not in policy["applicable_scope"] or timestamp(now) < timestamp(
        policy["effective_at"]
    ):
        return result("BLOCKED", "scope_or_effective_time_mismatch")
    if policy["review_status"] != "APPROVED" or policy["unresolved_rules"]:
        return result("REVIEW_REQUIRED", "policy_or_formula_review_required")
    if timestamp(policy["approved_at"]) > timestamp(now):
        return result("BLOCKED", "policy_approval_not_current")
    if policy["approval_context"] == "SYNTHETIC_FIXTURE" and not synthetic:
        return result("BLOCKED", "fixture_approval_is_not_team_approval")
    return result("SYNCED", "matches_supplied_snapshot_not_portal_confirmation")
