"""Pinned, user-authored draft intake; no Gold, freeze or execution authority."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from brag.models import in_scope_codes

from .candidate_validation import normalized_question
from .contracts import CATEGORIES
from .corpus import digest, require_hash, require_text
from .providers import ResponseQuestion
from .review import Origin, Provenance

CATEGORY_MAP = {c: c for c in CATEGORIES}
CATEGORY_MAP.update(
    {
        "model_comparison": "model_compare",
        "howto": "usage_setup",
        "table_footnote": "table_footnote_exception",
        "compound": "multi_evidence",
    }
)
CATEGORY_MAP.update(
    zip(
        (
            "단일 사양",
            "모델 비교",
            "사용법 및 설정",
            "표·각주·예외",
            "오류 해결",
            "복합 조건",
            "QSG",
            "근거 부족",
        ),
        CATEGORIES,
        strict=True,
    )
)


@dataclass(frozen=True)
class DraftIntake:
    question: ResponseQuestion
    source_id: str
    proposed_category: str
    models: tuple[str, ...]
    input_sha256: str
    status: str = "DRAFT"
    answerable: None = None
    gold: None = None

    @property
    def model_scope_status(self):
        return "DECLARED_MODELS_REVIEW_REQUIRED" if self.models else "UNRESOLVED"

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    def response_input(self):
        raise ValueError("unapproved_import_not_executable")


def import_drafts(
    path: Path, *, expected_sha256: str, source_id: str, expected_count: int | None = None
) -> tuple[DraftIntake, ...]:
    require_hash(expected_sha256)
    require_text(source_id)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("input_file_changed")
    obj = json.loads(raw)
    if isinstance(obj, dict) and obj.get("format") == "unverified_question_candidate_pool_v1":
        obj = normalize_user_pool(obj)
    if not isinstance(obj, dict) or set(obj) != {"schema_version", "origin", "items"}:
        raise ValueError("invalid_draft_envelope")
    if type(obj["schema_version"]) is not int or obj["schema_version"] != 1:
        raise ValueError("unsupported_import_schema")
    origin = Origin(obj["origin"])
    Provenance(
        origin,
        source_id,
        "user_authored_import",
        "draft-intake-1",
        parent_reference=expected_sha256,
    ).validate(synthetic=False)
    if origin != Origin.TEAM:
        raise ValueError("user_authored_source_required")
    if not isinstance(obj["items"], list) or not obj["items"]:
        raise ValueError("empty_or_invalid_items")
    if expected_count is not None and (
        type(expected_count) is not int or expected_count < 1 or len(obj["items"]) != expected_count
    ):
        raise ValueError("candidate_count_mismatch")
    ids, questions, result = set(), set(), []
    required = {"id", "question", "proposed_category", "models", "status", "answerable", "gold"}
    for item in obj["items"]:
        if not isinstance(item, dict) or set(item) != required:
            raise ValueError("invalid_draft_fields")
        require_text(item["id"])
        require_text(item["question"])
        if item["status"] != "DRAFT" or item["gold"] is not None or item["answerable"] is not None:
            raise ValueError("unapproved_gold_or_answerability")
        category = (
            CATEGORY_MAP.get(item["proposed_category"])
            if isinstance(item["proposed_category"], str)
            else None
        )
        if category is None:
            raise ValueError("unknown_category")
        models = item["models"]
        if (
            not isinstance(models, list)
            or any(not isinstance(m, str) for m in models)
            or len(set(models)) != len(models)
        ):
            raise ValueError("invalid_target_models")
        if any(not isinstance(m, str) or in_scope_codes(m) != [m] for m in models):
            raise ValueError("model_not_allowed")
        mentioned = set(in_scope_codes(item["question"]))
        if mentioned - set(models):
            raise ValueError("question_model_scope")
        # Out-of-scope codes must not pass merely because in_scope_codes ignores them.
        from brag.models import extract_models

        if any(not m.in_scope for m in extract_models(item["question"])):
            raise ValueError("question_model_scope")
        norm = normalized_question(item["question"])
        if not norm or item["id"] in ids or norm in questions:
            raise ValueError("duplicate_or_empty_question")
        ids.add(item["id"])
        questions.add(norm)
        result.append(
            DraftIntake(
                ResponseQuestion(item["id"], item["question"]),
                source_id,
                category,
                tuple(models),
                expected_sha256,
            )
        )
    return tuple(result)


def normalize_user_pool(obj: dict) -> dict:
    """Explicit adapter for the supplied draft format; preserves original IDs/questions."""
    allowed = {
        "format",
        "pool_id",
        "created_date",
        "profile_hint",
        "lesson_range",
        "provenance",
        "notes_ko",
        "questions",
    }
    if set(obj) != allowed or not isinstance(obj["questions"], list):
        raise ValueError("invalid_user_pool_envelope")
    require_text(obj["pool_id"])
    provenance = obj["provenance"]
    if (
        not isinstance(provenance, str)
        or "self-authored" not in provenance
        or "not official hidden" not in provenance
    ):
        raise ValueError("source_attestation_review_required")
    required = {
        "candidate_id",
        "question",
        "proposed_category",
        "review_status",
        "answerable",
        "expected_answer",
        "evidence_references",
        "review_note",
    }
    items = []
    for item in obj["questions"]:
        if not isinstance(item, dict) or set(item) != required or item["evidence_references"] != []:
            raise ValueError("invalid_unverified_question")
        require_text(item["question"])
        items.append(
            {
                "id": item["candidate_id"],
                "question": item["question"],
                "proposed_category": item["proposed_category"],
                "models": in_scope_codes(item["question"]),
                "status": item["review_status"],
                "answerable": item["answerable"],
                "gold": item["expected_answer"],
            }
        )
    return {"schema_version": 1, "origin": "team_fixed", "items": items}
