"""Curriculum intentions and preview; not an official exam-scope predictor."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, replace
from pathlib import Path

import yaml

from .allocation import plan_allocation
from .bank_filters import SUPPORTED_CATEGORIES
from .candidate_validation import SourceVerification, deduplicate, validate_candidate
from .config import (
    MAX_QUESTIONS,
    MIN_QUESTIONS,
    category_counts,
    difficulty_counts,
    largest_remainder,
)
from .contracts import CATEGORIES, CONCRETE_DIFFICULTIES, Difficulty
from .corpus import SourceCorpus, digest, require_hash
from .providers import Candidate

PROFILE_IDS = ("balanced", "baseline", "scale", "structure", "workflow", "integration", "custom")


class ProfileError(ValueError):
    pass


def weights(value: object, size: int) -> tuple[int, ...]:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise ProfileError("invalid_weight_dimensions")
    if any(type(v) is not int or v < 0 for v in value) or sum(value) != 100:
        raise ProfileError("weights_must_be_nonnegative_integers_summing_to_100")
    return tuple(value)


@dataclass(frozen=True)
class ExamProfile:
    profile_id: str
    profile_version: str
    display_name: str
    lesson_ids: tuple[int, ...]
    assessment_theme: str
    theme_provenance: str
    provenance: str
    verification_status: str
    category_weights: tuple[int, ...] | None
    difficulty_weights: tuple[int, ...]
    focus_tags: tuple[str, ...]
    question_count: int
    seed: int
    registry_sha256: str

    def __post_init__(self) -> None:
        if self.profile_id not in PROFILE_IDS:
            raise ProfileError("unknown_profile")
        if not isinstance(self.profile_version, str) or not re.fullmatch(
            r"[1-9]\d*\.\d+\.\d+", self.profile_version
        ):
            raise ProfileError("invalid_profile_version")
        if any(
            not isinstance(s, str) or not s.strip()
            for s in (
                self.display_name,
                self.assessment_theme,
                self.provenance,
            )
        ):
            raise ProfileError("missing_profile_metadata")
        if self.theme_provenance not in {"INTERNAL_ONLY", "USER_REPORTED_PUBLIC_LABEL"}:
            raise ProfileError("unverified_theme_provenance")
        if self.verification_status not in {"INTERNAL_PROPOSAL", "USER_CONFIGURED"}:
            raise ProfileError("not_an_official_profile")
        if not isinstance(self.lesson_ids, tuple) or any(
            type(n) is not int or not 1 <= n <= 15 for n in self.lesson_ids
        ):
            raise ProfileError("invalid_lesson_ids")
        if len(set(self.lesson_ids)) != len(self.lesson_ids):
            raise ProfileError("duplicate_lesson")
        if self.category_weights is None:
            if self.profile_id not in {"balanced", "custom"}:
                raise ProfileError("only_balanced_uses_legacy_anchors")
        else:
            if not isinstance(self.category_weights, tuple):
                raise ProfileError("immutable_category_weights_required")
            weights(self.category_weights, len(CATEGORIES))
        if not isinstance(self.difficulty_weights, tuple):
            raise ProfileError("immutable_difficulty_weights_required")
        weights(self.difficulty_weights, len(CONCRETE_DIFFICULTIES))
        if (
            type(self.question_count) is not int
            or not MIN_QUESTIONS <= self.question_count <= MAX_QUESTIONS
        ):
            raise ProfileError("questions_out_of_range")
        if type(self.seed) is not int or self.seed < 0:
            raise ProfileError("invalid_seed")
        require_hash(self.registry_sha256)
        if not isinstance(self.focus_tags, tuple) or len(set(self.focus_tags)) != len(
            self.focus_tags
        ):
            raise ProfileError("invalid_focus_tags")

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    def targets(
        self, difficulty: Difficulty = Difficulty.MIXED
    ) -> tuple[dict[str, int], dict[str, int]]:
        if not isinstance(difficulty, Difficulty):
            raise ProfileError("invalid_difficulty")
        n = self.question_count
        categories = (
            category_counts(n)
            if self.category_weights is None
            else dict(
                zip(
                    CATEGORIES,
                    largest_remainder(list(self.category_weights), n),
                    strict=True,
                )
            )
        )
        if difficulty != Difficulty.MIXED:
            difficulties = difficulty_counts(n, difficulty)
        else:
            difficulties = dict(
                zip(
                    (d.value for d in CONCRETE_DIFFICULTIES),
                    largest_remainder(list(self.difficulty_weights), n),
                    strict=True,
                )
            )
        return categories, difficulties


@dataclass(frozen=True)
class ProfileRegistry:
    profiles: tuple[ExamProfile, ...]
    allowed_tags: tuple[str, ...]
    system_validation: tuple[tuple[str, str], ...]
    correlation_status: str
    sha256: str

    def select(
        self,
        profile_id: str,
        *,
        question_count: int | None = None,
        seed: int | None = None,
        category_weights: tuple[int, ...] | None = None,
        difficulty_weights: tuple[int, ...] | None = None,
        focus_tags: tuple[str, ...] | None = None,
    ) -> ExamProfile:
        profile = next((p for p in self.profiles if p.profile_id == profile_id), None)
        if profile is None:
            raise ProfileError("unknown_profile")
        changes = {}
        if question_count is not None:
            changes["question_count"] = question_count
        if seed is not None:
            changes["seed"] = seed
        if category_weights is not None:
            changes["category_weights"] = weights(category_weights, len(CATEGORIES))
        if difficulty_weights is not None:
            changes["difficulty_weights"] = weights(difficulty_weights, len(CONCRETE_DIFFICULTIES))
        if category_weights is not None or difficulty_weights is not None:
            changes.update(
                profile_id="custom",
                verification_status="USER_CONFIGURED",
                provenance="user_custom_override",
                display_name="사용자 지정",
            )
        if focus_tags is not None:
            if not isinstance(focus_tags, tuple) or not set(focus_tags) <= set(self.allowed_tags):
                raise ProfileError("unknown_focus_tag")
            changes["focus_tags"] = focus_tags
        selected = replace(profile, **changes)
        if not set(selected.focus_tags) <= set(self.allowed_tags):
            raise ProfileError("unknown_focus_tag")
        return selected


def load_profile_registry(path: Path) -> ProfileRegistry:
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    try:
        obj = yaml.safe_load(raw)
        if obj["correlation_status"] != "UNVERIFIED_USER_HYPOTHESIS":
            raise ProfileError("official_correlation_not_verified")
        if obj["registry_version"] != "1.0.0":
            raise ProfileError("unsupported_registry_version")
        tags = tuple(obj["allowed_tags"])
        if len(tags) != len(set(tags)) or not all(isinstance(t, str) and t for t in tags):
            raise ProfileError("invalid_tag_registry")
        profiles = []
        for item in obj["profiles"]:
            item = dict(item)
            item["lesson_ids"] = tuple(item["lesson_ids"])
            if item["profile_id"] != "custom" and item["lesson_ids"] != tuple(
                obj["lesson_groups"][item["profile_id"]]
            ):
                raise ProfileError("profile_lesson_group_mismatch")
            item["category_weights"] = (
                None
                if item["category_weights"] is None
                else weights(item["category_weights"], len(CATEGORIES))
            )
            item["difficulty_weights"] = weights(
                item["difficulty_weights"], len(CONCRETE_DIFFICULTIES)
            )
            item["focus_tags"] = tuple(item["focus_tags"])
            profile = ExamProfile(
                **item, question_count=obj["question_count"], seed=obj["seed"], registry_sha256=sha
            )
            if not set(profile.focus_tags) <= set(tags):
                raise ProfileError("unknown_focus_tag")
            profiles.append(profile)
        if len(profiles) != len(PROFILE_IDS) or {p.profile_id for p in profiles} != set(
            PROFILE_IDS
        ):
            raise ProfileError("missing_or_duplicate_profile")
        system = tuple(sorted(obj["system_validation"].items()))
        if any(state != "NOT_IMPLEMENTED" for _, state in system):
            raise ProfileError("system_validation_not_implemented")
        return ProfileRegistry(tuple(profiles), tags, system, obj["correlation_status"], sha)
    except (KeyError, TypeError, yaml.YAMLError) as exc:
        raise ProfileError("invalid_profile_configuration") from exc


def preview_profile(
    registry: ProfileRegistry,
    profile: ExamProfile,
    *,
    difficulty: Difficulty = Difficulty.MIXED,
    corpus: SourceCorpus | None = None,
    candidates: tuple[Candidate, ...] = (),
    source_records: tuple[SourceVerification, ...] = (),
) -> dict:
    if profile.registry_sha256 != registry.sha256 or not set(profile.focus_tags) <= set(
        registry.allowed_tags
    ):
        raise ProfileError("profile_registry_mismatch")
    categories, difficulties = profile.targets(difficulty)
    allocation = plan_allocation(
        profile.question_count,
        difficulty,
        candidates,
        corpus,
        source_records=source_records,
        category_targets=categories,
        difficulty_targets=difficulties,
    )
    unique, _ = deduplicate(candidates)
    results = [validate_candidate(c, corpus, source_records) for c in unique] if corpus else []
    return {
        "profile": asdict(profile),
        "profile_fingerprint": profile.fingerprint,
        "correlation_status": registry.correlation_status,
        "allocation": asdict(allocation),
        "generated_candidates": len(candidates),
        "structure_validated": sum(r.structure_ok for r in results),
        "source_supported": sum(r.structure_ok and r.source_supported for r in results),
        "gold_approved": allocation.approved,
        "generator_status": {
            c: "IMPLEMENTED" if c in SUPPORTED_CATEGORIES else "NOT_IMPLEMENTED" for c in CATEGORIES
        },
        "focus_tags": {
            tag: {
                "status": "REVIEW_REQUIRED",
                "role": "ASSESSMENT_INTENT_ONLY",
                "required_evidence": "FIXED_CHUNK_CONFIGURATION"
                if tag in {"chunk_boundary", "page_boundary"}
                else "ITEM_LEVEL_VERIFICATION",
            }
            for tag in profile.focus_tags
        },
        "system_validation": dict(registry.system_validation),
        "tag_filtering_status": "NOT_IMPLEMENTED_PENDING_VERIFIED_ITEM_TAGS",
        "profile_can_construct": allocation.can_construct and not profile.focus_tags,
        "preview_only": True,
        "run_executed": False,
        "execution_status": "NOT_IMPLEMENTED"
        if allocation.can_construct
        else "BLOCKED_INCOMPLETE_OR_UNAPPROVED",
    }
