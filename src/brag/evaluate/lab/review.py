"""Candidate Gold sidecars. No approval authority is enabled by default."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime
from enum import StrEnum

from .corpus import EvidenceReference, SourceCorpus, digest, require_hash, require_text


class ReviewError(ValueError):
    pass


class ReviewStatus(StrEnum):
    DRAFT = "DRAFT"
    AUTO_VALIDATED = "AUTO_VALIDATED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


def review_transition_allowed(previous, following):
    allowed = {
        ReviewStatus.DRAFT: {
            ReviewStatus.AUTO_VALIDATED,
            ReviewStatus.REVIEW_REQUIRED,
            ReviewStatus.REJECTED,
        },
        ReviewStatus.AUTO_VALIDATED: {
            ReviewStatus.REVIEW_REQUIRED,
            ReviewStatus.APPROVED,
            ReviewStatus.REJECTED,
        },
        ReviewStatus.REVIEW_REQUIRED: {ReviewStatus.AUTO_VALIDATED, ReviewStatus.REJECTED},
        ReviewStatus.APPROVED: set(),
        ReviewStatus.REJECTED: set(),
    }
    return (
        isinstance(previous, ReviewStatus)
        and isinstance(following, ReviewStatus)
        and following in allowed[previous]
    )


class Origin(StrEnum):
    SYNTHETIC = "synthetic_fixture"
    PUBLIC_DEV = "public_dev"
    TEAM = "team_fixed"
    PDF_SELF = "pdf_self_generated"
    REGRESSION = "approved_regression"
    WEAKNESS = "approved_weakness"


@dataclass(frozen=True)
class Provenance:
    origin: Origin
    source_id: str
    generation_method: str
    generator_version: str
    parent_reference: str | None = None
    exposure: str = "development"

    def validate(self, *, synthetic: bool) -> None:
        if not isinstance(self.origin, Origin):
            raise ReviewError("unknown_or_forbidden_origin")
        for value in (self.source_id, self.generation_method, self.generator_version):
            require_text(value)
        if synthetic != (self.origin == Origin.SYNTHETIC):
            raise ReviewError("synthetic_source_mismatch")
        if self.exposure not in {"development", "regression", "held_out"}:
            raise ReviewError("invalid_exposure")
        if self.origin in {Origin.PUBLIC_DEV, Origin.TEAM, Origin.REGRESSION, Origin.WEAKNESS}:
            if not isinstance(self.parent_reference, str) or not self.parent_reference.strip():
                raise ReviewError("missing_parent_provenance")
            if self.exposure == "held_out":
                raise ReviewError("exposed_source_not_holdout")


@dataclass(frozen=True)
class KeyFact:
    fact_id: str
    text: str
    # All facts required. OR between options; AND between refs within each option.
    support_options: tuple[tuple[EvidenceReference, ...], ...]
    applicable_models: tuple[str, ...] = ()

    def validate(self, corpus: SourceCorpus, models: tuple[str, ...]) -> None:
        require_text(self.fact_id)
        require_text(self.text)
        if not isinstance(self.support_options, tuple) or not self.support_options:
            raise ReviewError("missing_support")
        scope = self.applicable_models or models
        if (
            not isinstance(self.applicable_models, tuple)
            or len(set(scope)) != len(scope)
            or not set(scope) <= set(models)
        ):
            raise ReviewError("fact_model_scope")
        for option in self.support_options:
            if not isinstance(option, tuple) or not option or len(option) != len(set(option)):
                raise ReviewError("invalid_support_option")
            for reference in option:
                reference.validate(corpus, scope)

    def supported_by(self, references: frozenset[EvidenceReference]) -> bool:
        return any(set(option) <= references for option in self.support_options)


@dataclass(frozen=True)
class ReviewEvent:
    status: ReviewStatus
    reason: str
    reviewer: str | None
    timestamp: str | None
    subject_sha256: str


@dataclass(frozen=True)
class GoldSidecar:
    question_id: str
    question_sha256: str
    expected_answer: str
    key_facts: tuple[KeyFact, ...]
    applicable_models: tuple[str, ...]
    provenance: Provenance
    corpus_fingerprint: str
    answerable: bool = True
    status: ReviewStatus = ReviewStatus.DRAFT
    history: tuple[ReviewEvent, ...] = ()

    @property
    def subject_sha256(self) -> str:
        obj = asdict(self)
        obj.pop("status")
        obj.pop("history")
        return digest(obj)

    def validate(self, corpus: SourceCorpus) -> None:
        for value in (self.question_id, self.expected_answer):
            require_text(value)
        require_hash(self.question_sha256)
        if self.corpus_fingerprint != corpus.fingerprint:
            raise ReviewError("corpus_changed")
        if not isinstance(self.status, ReviewStatus):
            raise ReviewError("invalid_review_status")
        if type(self.answerable) is not bool or not self.answerable:
            raise ReviewError("single_spec_must_be_answerable")
        if not self.applicable_models or len(set(self.applicable_models)) != len(
            self.applicable_models
        ):
            raise ReviewError("invalid_models")
        self.provenance.validate(synthetic=corpus.synthetic)
        if not isinstance(self.key_facts, tuple) or not self.key_facts:
            raise ReviewError("immutable_facts_required")
        if not isinstance(self.applicable_models, tuple) or not isinstance(self.history, tuple):
            raise ReviewError("immutable_sidecar_required")
        if len({f.fact_id for f in self.key_facts}) != len(self.key_facts):
            raise ReviewError("missing_or_duplicate_facts")
        for fact in self.key_facts:
            fact.validate(corpus, self.applicable_models)
        if self.history:
            if self.history[-1].status != self.status:
                raise ReviewError("history_status_mismatch")
            if any(e.subject_sha256 != self.subject_sha256 for e in self.history):
                raise ReviewError("reviewed_content_changed")
        elif self.status != ReviewStatus.DRAFT:
            raise ReviewError("missing_review_history")

    def transition(
        self,
        status: ReviewStatus,
        *,
        reason: str,
        reviewer: str | None = None,
        timestamp: str | None = None,
        approved_reviewers: frozenset[str] = frozenset(),
    ) -> GoldSidecar:
        if not review_transition_allowed(self.status, status):
            raise ReviewError("invalid_transition")
        require_text(reason)
        if status == ReviewStatus.APPROVED:
            if not reviewer or reviewer not in approved_reviewers or not timestamp:
                raise ReviewError("approval_policy_not_authorized")
            if datetime.fromisoformat(timestamp).utcoffset() is None:
                raise ReviewError("timezone_required")
        event = ReviewEvent(status, reason, reviewer, timestamp, self.subject_sha256)
        return replace(self, status=status, history=(*self.history, event))

    def require_approved(
        self, corpus: SourceCorpus, reviewers: frozenset[str] = frozenset()
    ) -> None:
        self.validate(corpus)
        if self.status != ReviewStatus.APPROVED or not self.history:
            raise ReviewError("gold_not_approved")
        event = self.history[-1]
        if not event.reviewer or event.reviewer not in reviewers:
            raise ReviewError("approval_policy_not_authorized")
        if not event.timestamp or datetime.fromisoformat(event.timestamp).utcoffset() is None:
            raise ReviewError("timezone_required")
