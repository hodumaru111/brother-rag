"""Rules over explicitly pinned curated facts, not automatic PDF interpretation."""

from __future__ import annotations

import itertools
import random
import re
from dataclasses import asdict, dataclass, replace

from .candidate_validation import (
    CandidateValidation,
    SourceVerification,
    deduplicate,
    validate_candidate,
)
from .corpus import SourceCorpus, digest, require_text
from .exam import question_hash
from .offline_questions import SpecificationFact, generate_single_spec
from .providers import Candidate, CandidateBundle, ResponseQuestion
from .review import GoldSidecar, ReviewStatus

STRUCTURED_CATEGORIES = ("model_compare", "table_footnote_exception", "multi_evidence")
SUPPORTED_CATEGORIES = ("single_spec", *STRUCTURED_CATEGORIES)
VERSION = "offline-structured-1"


def fact_text(spec: SpecificationFact) -> str:
    answer = spec.value + (" " + spec.unit if spec.unit else "")
    if spec.condition:
        answer += " (" + spec.condition + ")"
    return spec.label + ": " + answer


@dataclass(frozen=True)
class CuratedFact:
    specification: SpecificationFact
    verification: SourceVerification
    measurement_basis: str
    explicit_negative_scope: bool = False

    @property
    def fingerprint(self) -> str:
        obj = asdict(self)
        # Legacy source records omitted this optional field; omission means False.
        if obj["verification"]["explicit_negative_scope"] is False:
            obj["verification"].pop("explicit_negative_scope")
        return digest(obj)

    def validate(self, corpus: SourceCorpus) -> None:
        spec, record = self.specification, self.verification
        spec.validate(corpus)
        record.validate(corpus)
        require_text(self.measurement_basis)
        if record.measurement_basis != self.measurement_basis:
            raise ValueError("source_measurement_basis")
        numeric_units = {
            "kg",
            "MB",
            "mm",
            "매",
            "g/m²",
            "g/m2",
            "dpi",
            "페이지",
            "bps",
            "W",
            "인치",
        }
        if spec.unit in numeric_units:
            pattern = r"[0-9]+(?:\.[0-9]+)?(?:\s*[-~–×x]\s*[0-9]+(?:\.[0-9]+)?)*"
            if not re.fullmatch(pattern, spec.value):
                raise ValueError("invalid_numeric_value")
            if any(mark in spec.value for mark in ("-", "~", "–")):
                bounds = re.split(r"[-~–]", spec.value)
                if len(bounds) != 2 or float(bounds[0]) > float(bounds[1]):
                    raise ValueError("invalid_numeric_range")
        if type(self.explicit_negative_scope) is not bool:
            raise ValueError("invalid_negative_scope")
        if (spec.value, spec.unit, spec.condition) != (record.value, record.unit, record.condition):
            raise ValueError("source_value_unit_condition")
        if set(spec.models) - set(record.applicable_models):
            raise ValueError("source_model_scope")
        if record.fact_text_sha256 != digest(fact_text(spec)):
            raise ValueError("source_fact_text_changed")
        normalized = re.sub(r"\s+", "", spec.value).casefold()
        negative = any(
            w in normalized for w in ("미지원", "불가", "지원하지", "지원안", "없음")
        ) or normalized in {"no", "false", "n/a", "아니오"}
        if negative and not (self.explicit_negative_scope and record.explicit_negative_scope):
            raise ValueError("negative_support_scope_review")
        single = generate_single_spec(
            corpus,
            (spec,),
            requested=1,
            seed=0,
            verified_source_fact_hashes=frozenset({spec.fingerprint}),
        )
        if not single.candidates:
            raise ValueError("invalid_source_fact")
        result = validate_candidate(single.candidates[0], corpus, (record,))
        if not result.structure_ok or not result.source_supported:
            raise ValueError("missing_source_support")


def _question(category, facts):
    parts = []
    for f in facts:
        s = f.specification
        parts.append(
            s.models[0] + "의 " + s.label + (" (" + s.condition + ")" if s.condition else "")
        )
    suffix = {
        "model_compare": "각각의 값과 적용 조건을 비교해 주세요.",
        "table_footnote_exception": "값과 함께 적용되는 제한 조건을 설명해 주세요.",
        "multi_evidence": "각 항목의 값과 조건을 모두 알려 주세요.",
    }[category]
    return " / ".join(parts) + ": " + suffix


def _assemble(corpus, facts, category, seed):
    sides = []
    for f in facts:
        s = f.specification
        single = generate_single_spec(
            corpus,
            (s,),
            requested=1,
            seed=seed,
            verified_source_fact_hashes=frozenset({s.fingerprint}),
        ).candidates[0]
        sides.append(single.sidecar)
    models = tuple(sorted({m for f in facts for m in f.specification.models}))
    keyfacts = tuple(
        replace(s.key_facts[0], fact_id=f"fact-{i}", applicable_models=f.specification.models)
        for i, (s, f) in enumerate(zip(sides, facts, strict=True), 1)
    )
    answer = "; ".join(
        f.specification.models[0] + " " + fact.text for f, fact in zip(facts, keyfacts, strict=True)
    )
    q = _question(category, facts)
    qid = "GEN-" + digest((category, tuple(f.fingerprint for f in facts)))[:20]
    provenance = replace(
        sides[0].provenance,
        generation_method="offline_structured_rule",
        generator_version=VERSION,
        source_id=digest(tuple(f.fingerprint for f in facts)),
    )
    sidecar = GoldSidecar(
        qid, question_hash(q), answer, keyfacts, models, provenance, corpus.fingerprint
    )
    sidecar.validate(corpus)
    return Candidate(
        ResponseQuestion(qid, q),
        sidecar,
        answer,
        "",
        "",
        seed,
        category,
        "상" if len(facts) > 1 else "중",
    )


def _compatible(category, fs):
    if category == "table_footnote_exception":
        return len(fs) == 1 and bool(fs[0].specification.condition)
    a, b = (f.specification for f in fs)
    if category == "model_compare":
        return (
            a.models != b.models
            and a.label == b.label
            and a.unit == b.unit
            and fs[0].measurement_basis == fs[1].measurement_basis
        )
    # A compound question asks several distinct properties of the same model.
    return a.models == b.models and a.label != b.label


def generate_structured(
    corpus: SourceCorpus,
    facts: tuple[CuratedFact, ...],
    *,
    category: str,
    requested: int,
    seed: int,
    verified_source_fact_hashes: frozenset[str] = frozenset(),
    existing: tuple[Candidate, ...] = (),
) -> CandidateBundle:
    if category not in STRUCTURED_CATEGORIES:
        raise ValueError("generator_not_implemented")
    if type(requested) is not int or requested < 1 or type(seed) is not int:
        raise ValueError("invalid_request")
    accepted, issues = {}, []
    for fact in facts:
        try:
            fact.validate(corpus)
            if not corpus.synthetic and fact.fingerprint not in verified_source_fact_hashes:
                raise ValueError("source_fact_not_verified")
            s = fact.specification
            identity = digest(
                (s.models, s.label, s.value, s.unit, s.condition, fact.measurement_basis)
            )
            accepted.setdefault(identity, fact)
        except (ValueError, TypeError) as exc:
            issues.append(str(exc))
    # Conflicting values for the same property/conditions are ambiguous, not alternatives.
    groups = {}
    for identity, fact in accepted.items():
        s = fact.specification
        key = (s.models, s.label, s.condition, fact.measurement_basis)
        groups.setdefault(key, []).append(identity)
    for ids in groups.values():
        if len(ids) > 1:
            issues.append("conflicting_fact_values")
            for identity in ids:
                accepted.pop(identity, None)
    ordered = [accepted[k] for k in sorted(accepted)]
    combos = (
        ((f,) for f in ordered)
        if category == "table_footnote_exception"
        else itertools.combinations(ordered, 2)
    )
    built = []
    for fs in combos:
        if _compatible(category, fs):
            built.append(_assemble(corpus, fs, category, seed))
    unique, duplicates = deduplicate((*existing, *built))
    existing_ids = {c.question.qid for c in existing}
    eligible = [c for c in unique if c.question.qid not in existing_ids]
    random.Random(seed).shuffle(eligible)
    issues.extend(reason for _, reason in duplicates)
    return CandidateBundle(
        tuple(eligible[:requested]), corpus, seed, VERSION, requested, tuple(issues)
    )


def validate_structured_candidate(candidate, corpus, source_records):
    reasons = []
    supported = []
    try:
        candidate.sidecar.validate(corpus)
        if (
            candidate.question.qid != candidate.sidecar.question_id
            or question_hash(candidate.question.question) != candidate.sidecar.question_sha256
        ):
            raise ValueError("question_hash_mismatch")
        facts = []
        for key in candidate.sidecar.key_facts:
            matches = [
                r
                for r in source_records
                if r.fact_text_sha256 == digest(key.text)
                and set(key.applicable_models) <= set(r.applicable_models)
            ]
            if len(key.applicable_models) != 1 or not matches:
                raise ValueError("missing_fact_source_or_model_scope")
            record = next((r for r in matches if key.supported_by(frozenset(r.references))), None)
            if record is None:
                raise ValueError("missing_and_or_support")
            label = key.text.split(":", 1)[0]
            spec = SpecificationFact(
                label,
                record.value,
                record.unit,
                record.condition,
                key.applicable_models,
                key.support_options,
                candidate.sidecar.provenance,
            )
            f = CuratedFact(spec, record, record.measurement_basis, record.explicit_negative_scope)
            # Exact fact text, model/evidence checks and single-spec validation are reused.
            f.validate(corpus)
            facts.append(f)
            supported.append((key.fact_id, True))
        fact_models = {model for f in facts for model in f.specification.models}
        if set(candidate.sidecar.applicable_models) != fact_models:
            raise ValueError("unsubstantiated_global_model_scope")
        if candidate.difficulty not in {"하", "중", "상"}:
            raise ValueError("invalid_difficulty")
        expected = "; ".join(
            f.specification.models[0] + " " + k.text
            for f, k in zip(facts, candidate.sidecar.key_facts, strict=True)
        )
        if (
            candidate.value != expected
            or candidate.sidecar.expected_answer != expected
            or candidate.unit
            or candidate.condition
            or candidate.question.question != _question(candidate.category, facts)
        ):
            raise ValueError("structured_question_or_gold_changed")
        if candidate.category == "model_compare":
            a, b = facts
            if (
                a.measurement_basis != b.measurement_basis
                or a.specification.label != b.specification.label
                or a.specification.unit != b.specification.unit
                or a.specification.models == b.specification.models
            ):
                raise ValueError("incomparable_facts")
        elif not _compatible(candidate.category, facts):
            raise ValueError("incompatible_fact_group")
    except (ValueError, TypeError, AttributeError, IndexError) as exc:
        reasons.append(str(exc))
    ok = not reasons
    return CandidateValidation(
        candidate.question.qid,
        ok,
        ok,
        ReviewStatus.AUTO_VALIDATED if ok else ReviewStatus.REJECTED,
        tuple(reasons),
        tuple(supported),
        "상" if len(candidate.sidecar.key_facts) > 1 else "중",
        candidate.sidecar.status,
    )
