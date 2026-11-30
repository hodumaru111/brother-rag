"""Offline candidate checks. Explicit source records are not Gold approvals."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from brag.models import extract_models, in_scope_codes

from .corpus import EvidenceReference, SourceCorpus, digest, require_hash, require_text
from .exam import norm_question, question_hash
from .providers import Candidate
from .review import ReviewStatus


@dataclass(frozen=True)
class SourceVerification:
    fact_key: str
    fact_text_sha256: str
    corpus_fingerprint: str
    references: tuple[EvidenceReference, ...]
    applicable_models: tuple[str, ...]
    value: str
    unit: str
    condition: str
    qualifier: str
    synthetic: bool
    method: str
    source_note: str
    measurement_basis: str = ""
    explicit_negative_scope: bool = False

    def validate(self, corpus: SourceCorpus) -> None:
        require_text(self.fact_key)
        require_hash(self.fact_text_sha256)
        require_text(self.value)
        require_text(self.method)
        require_text(self.source_note)
        if type(self.explicit_negative_scope) is not bool:
            raise ValueError("invalid_negative_scope")
        if not isinstance(self.measurement_basis, str):
            raise ValueError("invalid_measurement_basis")
        if self.corpus_fingerprint != corpus.fingerprint or self.synthetic != corpus.synthetic:
            raise ValueError("source_record_scope")
        if self.qualifier not in {"maximum", "minimum", "range", "typical", "support", "value"}:
            raise ValueError("source_qualifier")
        if not self.references or not self.applicable_models:
            raise ValueError("source_record_missing")
        for reference in self.references:
            reference.validate(corpus, self.applicable_models)


@dataclass(frozen=True)
class CandidateValidation:
    qid: str
    structure_ok: bool
    source_supported: bool
    automatic_status: ReviewStatus
    reasons: tuple[str, ...]
    fact_support: tuple[tuple[str, bool], ...]
    suggested_difficulty: str
    gold_status: ReviewStatus


def suggest_difficulty(candidate: Candidate) -> str:
    if len(candidate.sidecar.key_facts) > 1 or any(
        len(option) > 1 for fact in candidate.sidecar.key_facts for option in fact.support_options
    ):
        return "상"
    return "중" if candidate.unit or candidate.condition else "하"


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())


def _answer(candidate: Candidate) -> str:
    value = f"{candidate.value}{(' ' + candidate.unit) if candidate.unit else ''}"
    return value + (f" ({candidate.condition})" if candidate.condition else "")


def validate_candidate(
    candidate: Candidate,
    corpus: SourceCorpus,
    source_records: tuple[SourceVerification, ...] = (),
) -> CandidateValidation:
    from .rule_questions import RuleCandidate, validate_rule
    from .structured_questions import STRUCTURED_CATEGORIES, validate_structured_candidate

    if isinstance(candidate, RuleCandidate):
        if candidate.parent_candidate_id:
            from .capability_questions import validate_variant

            try:
                return validate_variant(candidate, corpus, source_records)
            except (ValueError, TypeError, AttributeError) as exc:
                return CandidateValidation(
                    candidate.question.qid,
                    False,
                    False,
                    ReviewStatus.REVIEW_REQUIRED,
                    (str(exc),),
                    (),
                    candidate.difficulty,
                    candidate.sidecar.status,
                )
        return validate_rule(candidate, corpus, source_records)

    if candidate.category in STRUCTURED_CATEGORIES:
        return validate_structured_candidate(candidate, corpus, source_records)
    reasons: list[str] = []
    if not all(
        isinstance(v, str)
        for v in (
            candidate.question.question,
            candidate.value,
            candidate.unit,
            candidate.condition,
            candidate.sidecar.expected_answer,
        )
    ):
        return CandidateValidation(
            candidate.question.qid,
            False,
            False,
            ReviewStatus.REJECTED,
            ("INVALID_CANDIDATE_FIELDS",),
            (),
            "하",
            candidate.sidecar.status,
        )
    structure = True

    def fail(code: str) -> None:
        nonlocal structure
        structure = False
        reasons.append(code)

    try:
        candidate.sidecar.validate(corpus)
    except (ValueError, TypeError, AttributeError):
        fail("INVALID_GOLD_OR_CORPUS")
    if candidate.question.qid != candidate.sidecar.question_id:
        fail("QID_MISMATCH")
    if question_hash(candidate.question.question) != candidate.sidecar.question_sha256:
        fail("QUESTION_HASH_MISMATCH")
    if candidate.category != "single_spec":
        reasons.append("GENERATOR_NOT_IMPLEMENTED")
    if candidate.difficulty not in {"하", "중", "상"}:
        fail("INVALID_DIFFICULTY")
    mentions = extract_models(candidate.question.question)
    if any(not m.in_scope for m in mentions) or set(
        in_scope_codes(candidate.question.question)
    ) != set(candidate.sidecar.applicable_models):
        fail("QUESTION_MODEL_SCOPE")
    if not candidate.value or _compact(candidate.sidecar.expected_answer) != _compact(
        _answer(candidate)
    ):
        fail("ANSWER_VALUE_UNIT_CONDITION")
    if candidate.condition and not re.search(
        r"(?<![a-z0-9])" + re.escape(_compact(candidate.condition)) + r"(?![a-z0-9])",
        _compact(candidate.question.question),
    ):
        fail("QUESTION_CONDITION_MISSING")
    if any(
        _compact(_answer(candidate)) not in _compact(f.text) for f in candidate.sidecar.key_facts
    ):
        fail("FACT_VALUE_UNIT_CONDITION")

    unit_pattern = r"(?<![a-z])(?:g/m2|kg|mm|cm|dpi|ppm|매)(?![a-z])"
    question_units = set(re.findall(unit_pattern, _compact(candidate.question.question)))
    allowed_units = set(
        re.findall(unit_pattern, _compact(candidate.unit + " " + candidate.condition))
    )
    if question_units - allowed_units:
        fail("QUESTION_UNIT_MISMATCH")
    supported: list[tuple[str, bool]] = []
    for fact in candidate.sidecar.key_facts:
        records = [r for r in source_records if r.fact_text_sha256 == digest(fact.text)]
        fact_ok = False
        for record in records:
            try:
                record.validate(corpus)
            except (ValueError, TypeError, AttributeError):
                reasons.append("INVALID_SOURCE_RECORD")
                continue
            if not set(candidate.sidecar.applicable_models) <= set(record.applicable_models):
                fail("FACT_MODEL_SCOPE")
                continue
            if (candidate.value, candidate.unit, candidate.condition) != (
                record.value,
                record.unit,
                record.condition,
            ):
                fail("SOURCE_VALUE_UNIT_CONDITION")
                continue
            question = candidate.question.question
            if record.qualifier == "maximum" and ("최대" not in question or "최소" in question):
                fail("MAXIMUM_MINIMUM_CONFUSION")
                continue
            if record.qualifier == "minimum" and ("최소" not in question or "최대" in question):
                fail("MAXIMUM_MINIMUM_CONFUSION")
                continue
            if record.qualifier == "range" and any(w in question for w in ("최대", "최소")):
                fail("RANGE_BOUND_CONFUSION")
                continue
            if record.qualifier == "typical" and not any(
                w in question for w in ("일반", "표준", "권장")
            ):
                reasons.append("TYPICAL_VALUE_REVIEW")
                continue
            if fact.supported_by(frozenset(record.references)):
                fact_ok = True
        supported.append((fact.fact_id, fact_ok))
        if not fact_ok:
            reasons.append("FACT_EVIDENCE_REVIEW_REQUIRED")
    source_supported = bool(supported) and all(ok for _, ok in supported)
    if re.search(r"이것|그것|해당\s*(값|기능)|그\s*수치", candidate.question.question):
        reasons.append("UNCLEAR_REFERENT")
    for fact in candidate.sidecar.key_facts:
        label = fact.text.split(":", 1)[0]
        if _compact(label) not in _compact(candidate.question.question):
            reasons.append("SPECIFICATION_LABEL_REVIEW")
    if any(r.qualifier == "support" for r in source_records) and any(
        word in candidate.value for word in ("미지원", "지원 안", "불가")
    ):
        reasons.append("NEGATIVE_SUPPORT_SCOPE_REVIEW")
    suggestion = suggest_difficulty(candidate)
    if candidate.difficulty != suggestion:
        reasons.append("DIFFICULTY_REVIEW")
    # Unsupported NLP interpretations stay review-required; no semantic LLM is called.
    status = (
        ReviewStatus.REJECTED
        if not structure
        else (
            ReviewStatus.AUTO_VALIDATED
            if source_supported and not reasons
            else ReviewStatus.REVIEW_REQUIRED
        )
    )
    return CandidateValidation(
        candidate.question.qid,
        structure,
        source_supported,
        status,
        tuple(dict.fromkeys(reasons)),
        tuple(supported),
        suggestion,
        candidate.sidecar.status,
    )


def normalized_question(question: str) -> str:
    value = norm_question(question)
    return "".join(
        ch for ch in value if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    )


def factual_identity(candidate: Candidate) -> str:
    return digest(
        (
            candidate.sidecar.corpus_fingerprint,
            tuple(sorted(candidate.sidecar.applicable_models)),
            _compact(candidate.value),
            _compact(candidate.unit),
            _compact(candidate.condition),
            tuple(sorted(normalized_question(f.text) for f in candidate.sidecar.key_facts)),
        )
    )


def deduplicate(
    candidates: Iterable[Candidate],
) -> tuple[tuple[Candidate, ...], tuple[tuple[str, str], ...]]:
    questions: set[str] = set()
    facts: set[str] = set()
    unique = []
    duplicates = []
    for candidate in candidates:
        question = normalized_question(candidate.question.question)
        fact = factual_identity(candidate)
        reason = (
            "QUESTION_DUPLICATE"
            if question in questions
            else ("FACT_DUPLICATE" if fact in facts else "")
        )
        if reason:
            duplicates.append((candidate.question.qid, reason))
        else:
            questions.add(question)
            facts.add(fact)
            unique.append(candidate)
    return tuple(unique), tuple(duplicates)
