"""Hash-pinned synthetic exam review/freeze. Real Gold approval is disabled."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from .adapters.mock import MockAdapter
from .config import LabConfig, MockProfile, validate_config
from .contracts import EXAM_GENERATOR_VERSION, ExamItem, GoldItem, Outcome, PublicQuestion
from .corpus import digest, require_hash, require_text
from .exam import (
    build_exam,
    duplicate_questions,
    exam_jsonl,
    gold_jsonl,
    question_hash,
    sha256_text,
)
from .exam_profiles import ExamProfile
from .grading import grade_response
from .review import ReviewStatus, review_transition_allowed

SCOPE = "SYNTHETIC_FIXTURE_ONLY"


class FreezeError(ValueError):
    pass


def canonical_bytes(value: dict) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def write_new(path: Path, value: dict) -> str:
    raw = canonical_bytes(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
    return hashlib.sha256(raw).hexdigest()


def read_pinned(path: Path, expected_sha256: str) -> tuple[dict, bytes]:
    require_hash(expected_sha256)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise FreezeError("file_sha_mismatch")
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise FreezeError("invalid_exam_json") from exc
    if not isinstance(value, dict):
        raise FreezeError("invalid_exam_object")
    return value, raw


def zero_mock_profile() -> MockProfile:
    from dataclasses import fields

    return MockProfile(**{f.name: 0 for f in fields(MockProfile)})


def decode_exam(value: dict) -> tuple[list[ExamItem], list[GoldItem]]:
    try:
        items = [ExamItem(**it) for it in value["items"]]
        golds = [
            GoldItem(
                **{
                    **g,
                    "key_facts": tuple(g["key_facts"]),
                    "gold_evidence": tuple(g["gold_evidence"]),
                }
            )
            for g in value["gold"]
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise FreezeError("invalid_exam_contract") from exc
    return items, golds


def fixture_subject(value: dict) -> str:
    return digest(
        {
            key: value[key]
            for key in (
                "scope",
                "exam_id",
                "exam_version",
                "profile",
                "profile_fingerprint",
                "difficulty",
                "seed",
                "dataset_version",
                "corpus_fingerprint",
                "items",
                "gold",
                "exam_sha256",
                "gold_sha256",
                "policy_status",
            )
        }
    )


def verify_fixture(value: dict) -> tuple[list[ExamItem], list[GoldItem]]:
    base_keys = {
        "freeze_schema_version",
        "generator_version",
        "scope",
        "exam_id",
        "exam_version",
        "profile",
        "profile_fingerprint",
        "difficulty",
        "seed",
        "dataset_version",
        "corpus_fingerprint",
        "items",
        "gold",
        "exam_sha256",
        "gold_sha256",
        "policy_status",
    }
    frozen_keys = {
        "state",
        "exam_kind",
        "held_out_status",
        "review",
        "review_fingerprint",
        "review_file_sha256",
        "novelty_checked_against",
    }
    if set(value) - base_keys - frozen_keys or not base_keys <= set(value):
        raise FreezeError("unexpected_or_missing_fixture_fields")
    if value["generator_version"] != EXAM_GENERATOR_VERSION:
        raise FreezeError("unsupported_fixture_generator_version")
    if (
        type(value.get("freeze_schema_version")) is not int
        or value.get("freeze_schema_version") != 1
    ):
        raise FreezeError("unsupported_freeze_schema")
    if value.get("scope") != SCOPE or value.get("dataset_version") != "SYNTHETIC_FIXTURE":
        raise FreezeError("real_exam_not_authorized")
    try:
        profile = dict(value["profile"])
        for key in ("lesson_ids", "difficulty_weights", "focus_tags"):
            profile[key] = tuple(profile[key])
        if profile["category_weights"] is not None:
            profile["category_weights"] = tuple(profile["category_weights"])
        p = ExamProfile(**profile)
    except (KeyError, TypeError, ValueError) as exc:
        raise FreezeError("invalid_frozen_profile") from exc
    from .contracts import Difficulty

    difficulty = Difficulty(value["difficulty"])
    if value["profile_fingerprint"] != p.fingerprint or value["seed"] != p.seed:
        raise FreezeError("profile_changed")
    from .paths import validate_run_id

    validate_run_id(value["exam_id"])
    require_text(value["exam_version"])
    require_text(value["generator_version"])
    items, gold = decode_exam(value)
    if any(
        type(g.answerable) is not bool
        or (g.answerable and (not g.expected_value or not g.key_facts or not g.gold_evidence))
        or (not g.answerable and (g.expected_value is not None or g.key_facts or g.gold_evidence))
        for g in gold
    ):
        raise FreezeError("invalid_synthetic_gold")
    if len(items) != p.question_count or len(gold) != len(items):
        raise FreezeError("incomplete_exam")
    if len({i.qid for i in items}) != len(items) or [i.qid for i in items] != [g.qid for g in gold]:
        raise FreezeError("invalid_qid_mapping")
    if [i.qid for i in items] != sorted(i.qid for i in items):
        raise FreezeError("noncanonical_engine_order")
    if duplicate_questions(items) or any(i.norm_hash != question_hash(i.question) for i in items):
        raise FreezeError("duplicate_or_changed_question")
    targets, diffs = p.targets(difficulty)
    if Counter(i.category for i in items) != +Counter(targets):
        raise FreezeError("category_allocation_mismatch")
    if Counter(i.difficulty for i in items) != +Counter(diffs):
        raise FreezeError("difficulty_allocation_mismatch")
    if value["exam_sha256"] != sha256_text(exam_jsonl({0: items})):
        raise FreezeError("exam_hash_mismatch")
    if value["gold_sha256"] != sha256_text(gold_jsonl({0: gold})):
        raise FreezeError("gold_hash_mismatch")
    expected_corpus = digest(
        {
            "generator": value["generator_version"],
            "exam_sha256": value["exam_sha256"],
            "gold_sha256": value["gold_sha256"],
        }
    )
    if value["corpus_fingerprint"] != expected_corpus:
        raise FreezeError("fixture_corpus_mismatch")
    if value["policy_status"] != "MOCK_ONLY_OFFICIAL_POLICY_NOT_IMPLEMENTED":
        raise FreezeError("invalid_policy_status")
    from .contracts import Mode

    cfg = LabConfig(
        run_id=value["exam_id"],
        mode=Mode.CUSTOM,
        questions=p.question_count,
        seed=p.seed,
        difficulty=difficulty,
        reuse_exam=True,
        mock=zero_mock_profile(),
    )
    regenerated_items, regenerated_gold = build_exam(
        cfg, 0, category_targets=targets, difficulty_targets=diffs
    )
    if items != regenerated_items or gold != regenerated_gold:
        raise FreezeError("fixture_generator_provenance_mismatch")
    return items, gold


def build_fixture(profile: ExamProfile, difficulty, *, exam_id: str, exam_version: str) -> dict:
    from .contracts import Mode
    from .paths import validate_run_id

    validate_run_id(exam_id)
    require_text(exam_version)
    cfg = LabConfig(
        run_id=exam_id,
        mode=Mode.CUSTOM,
        questions=profile.question_count,
        seed=profile.seed,
        difficulty=difficulty,
        reuse_exam=True,
        mock=zero_mock_profile(),
    )
    validate_config(cfg)
    categories, diffs = profile.targets(difficulty)
    items, gold = build_exam(cfg, 0, category_targets=categories, difficulty_targets=diffs)
    exam_sha = sha256_text(exam_jsonl({0: items}))
    gold_sha = sha256_text(gold_jsonl({0: gold}))
    value = {
        "freeze_schema_version": 1,
        "generator_version": EXAM_GENERATOR_VERSION,
        "scope": SCOPE,
        "exam_id": exam_id,
        "exam_version": exam_version,
        "profile": asdict(profile),
        "profile_fingerprint": profile.fingerprint,
        "difficulty": difficulty.value,
        "seed": profile.seed,
        "dataset_version": "SYNTHETIC_FIXTURE",
        "corpus_fingerprint": digest(
            {"generator": EXAM_GENERATOR_VERSION, "exam_sha256": exam_sha, "gold_sha256": gold_sha}
        ),
        "items": [asdict(i) for i in items],
        "gold": [asdict(g) for g in gold],
        "exam_sha256": exam_sha,
        "gold_sha256": gold_sha,
        "policy_status": "MOCK_ONLY_OFFICIAL_POLICY_NOT_IMPLEMENTED",
    }
    verify_fixture(value)
    return value


def approve_fixture(
    fixture: dict,
    policy: dict,
    *,
    reviewer: str,
    reason: str,
    timestamp: str,
) -> dict:
    if set(policy) != {
        "policy_id",
        "scope",
        "corpus_fingerprint",
        "authorized_reviewers",
        "status",
    }:
        raise FreezeError("invalid_fixture_policy_fields")
    require_text(policy["policy_id"])
    items, gold = verify_fixture(fixture)
    require_text(reason)
    if datetime.fromisoformat(timestamp).utcoffset() is None:
        raise FreezeError("timezone_required")
    if (
        policy.get("scope") != SCOPE
        or policy.get("corpus_fingerprint") != fixture["corpus_fingerprint"]
    ):
        raise FreezeError("review_policy_scope_mismatch")
    reviewers = policy.get("authorized_reviewers")
    if (
        not isinstance(reviewers, (list, tuple))
        or not reviewers
        or any(not isinstance(v, str) or not v.startswith("TEST:") for v in reviewers)
        or len(set(reviewers)) != len(reviewers)
    ):
        raise FreezeError("invalid_fixture_authority")
    if not reviewer.startswith("TEST:") or reviewer not in reviewers:
        raise FreezeError("reviewer_not_authorized")
    if not policy.get("policy_id") or policy.get("status") != "TEST_ONLY_NOT_TEAM_APPROVAL":
        raise FreezeError("review_policy_not_authorized")
    # Independent existing Mock parser receives ONLY public question data, never Gold.
    mock = MockAdapter(zero_mock_profile(), fixture["seed"])
    records = []
    for item, g in zip(items, gold, strict=True):
        response = mock.answer(PublicQuestion(item.qid, item.question, 0), 0)
        grade = grade_response(0, item.qid, g, response)
        if grade.outcome != Outcome.CORRECT:
            raise FreezeError("synthetic_gold_or_evidence_inconsistent")
        if not review_transition_allowed(
            ReviewStatus.DRAFT, ReviewStatus.AUTO_VALIDATED
        ) or not review_transition_allowed(ReviewStatus.AUTO_VALIDATED, ReviewStatus.APPROVED):
            raise FreezeError("invalid_review_transition")
        records.append(
            {
                "qid": item.qid,
                "question_version": fixture["exam_version"],
                "gold_version": fixture["exam_version"],
                "question_fingerprint": digest(asdict(item)),
                "gold_fingerprint": digest(asdict(g)),
                "evidence_fingerprint": digest(g.gold_evidence),
                "status": ReviewStatus.APPROVED,
                "reviewer": reviewer,
                "timestamp": timestamp,
                "reason": reason,
                "source_verification": "SYNTHETIC_INDEPENDENT_MOCK_ORACLE",
                "history": [ReviewStatus.DRAFT, ReviewStatus.AUTO_VALIDATED, ReviewStatus.APPROVED],
            }
        )
    return {
        "scope": SCOPE,
        "fixture_subject": fixture_subject(fixture),
        "policy_fingerprint": digest(policy),
        "policy": policy,
        "records": records,
    }


def verify_review(fixture: dict, review: dict) -> None:
    if review.get("scope") != SCOPE or review.get("fixture_subject") != fixture_subject(fixture):
        raise FreezeError("review_subject_changed")
    if review.get("policy_fingerprint") != digest(review.get("policy")):
        raise FreezeError("review_policy_changed")
    rows = review.get("records", [])
    if len(rows) != len(fixture["items"]) or not rows:
        raise FreezeError("missing_review_records")
    first = rows[0]
    expected = approve_fixture(
        fixture,
        review["policy"],
        reviewer=first["reviewer"],
        reason=first["reason"],
        timestamp=first["timestamp"],
    )
    if digest(expected) != digest(review):
        raise FreezeError("review_records_changed")


def freeze_fixture(
    fixture: dict,
    review: dict,
    *,
    review_file_sha256: str,
    regression_exams: tuple[dict, ...] = (),
) -> dict:
    items, _ = verify_fixture(fixture)
    verify_review(fixture, review)
    require_hash(review_file_sha256)
    if hashlib.sha256(canonical_bytes(review)).hexdigest() != review_file_sha256:
        raise FreezeError("review_receipt_sha_mismatch")
    if fixture["profile"]["focus_tags"]:
        raise FreezeError("unverified_focus_tags")
    new_hashes = {i.norm_hash for i in items}
    for previous in regression_exams:
        previous_items, _ = verify_frozen(previous)
        if new_hashes & {i.norm_hash for i in previous_items}:
            raise FreezeError("new_exam_overlaps_regression")
    return {
        **fixture,
        "state": "FROZEN",
        "exam_kind": "NEW",
        "held_out_status": "NOT_VERIFIED",
        "review": review,
        "review_fingerprint": digest(review),
        "review_file_sha256": review_file_sha256,
        "novelty_checked_against": [v["exam_sha256"] for v in regression_exams],
    }


def verify_frozen(value: dict) -> tuple[list[ExamItem], list[GoldItem]]:
    if value.get("state") != "FROZEN" or value.get("exam_kind") != "NEW":
        raise FreezeError("exam_not_frozen")
    items, gold = verify_fixture(value)
    verify_review(value, value["review"])
    if value["review_fingerprint"] != digest(value["review"]):
        raise FreezeError("review_fingerprint_mismatch")
    require_hash(value["review_file_sha256"])
    if hashlib.sha256(canonical_bytes(value["review"])).hexdigest() != value["review_file_sha256"]:
        raise FreezeError("review_receipt_sha_mismatch")
    if value["held_out_status"] != "NOT_VERIFIED" or value["profile"]["focus_tags"]:
        raise FreezeError("unverified_exam_scope")
    return items, gold


def exam_reference(path: Path, sha256: str, kind: str) -> dict:
    if kind in {"MIXED", "WEAKNESS"}:
        raise FreezeError("exam_kind_not_implemented")
    if kind not in {"NEW", "REGRESSION", "REPLAY"}:
        raise FreezeError("invalid_exam_kind")
    value, _ = read_pinned(path, sha256)
    verify_frozen(value)
    return {
        "use_kind": kind,
        "exam_id": value["exam_id"],
        "exam_version": value["exam_version"],
        "file_sha256": sha256,
        "exam_sha256": value["exam_sha256"],
        "gold_sha256": value["gold_sha256"],
        "held_out_status": value["held_out_status"],
    }


def block_real_freeze(preview: dict) -> None:
    if not preview["allocation"]["can_construct"]:
        raise FreezeError("insufficient_or_unapproved_candidates")
    raise FreezeError("real_gold_approval_policy_not_authorized")
