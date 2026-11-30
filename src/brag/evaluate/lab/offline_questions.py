"""Free, offline single_spec candidates. Never automatically approves Gold."""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, replace

from brag.models import extract_models, in_scope_codes

from .corpus import EvidenceReference, SourceCorpus, digest, require_text
from .exam import question_hash
from .providers import Candidate, CandidateBundle, ResponseQuestion
from .review import GoldSidecar, KeyFact, Origin, Provenance, ReviewError

GENERATOR_VERSION = "offline-single-spec-1"


@dataclass(frozen=True)
class SpecificationFact:
    label: str
    value: str
    unit: str
    condition: str
    models: tuple[str, ...]
    support_options: tuple[tuple[EvidenceReference, ...], ...]
    provenance: Provenance

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    def validate(self, corpus: SourceCorpus) -> None:
        for value in (self.label, self.value):
            require_text(value)
        if not isinstance(self.unit, str) or not isinstance(self.condition, str):
            raise ReviewError("invalid_unit_or_condition")
        if not isinstance(self.models, tuple) or len(self.models) != 1:
            raise ReviewError("single_model_fact_required")
        mentions = extract_models(self.models[0])
        if len(mentions) != 1 or in_scope_codes(self.models[0]) != list(self.models):
            raise ReviewError("model_not_allowed")
        self.provenance.validate(synthetic=corpus.synthetic)
        if self.provenance.origin not in {Origin.SYNTHETIC, Origin.PDF_SELF}:
            raise ReviewError("not_a_new_document_fact")
        KeyFact("fact", self.label, self.support_options).validate(corpus, self.models)


def generate_single_spec(
    corpus: SourceCorpus,
    facts: tuple[SpecificationFact, ...],
    *,
    requested: int,
    seed: int,
    verified_source_fact_hashes: frozenset[str] = frozenset(),
) -> CandidateBundle:
    """Official facts require externally verified, explicitly pinned fact digests.

    The pins attest source-fact verification, not approval of the generated question.
    Default empty pins prevent treating manifest metadata as verified PDF content.
    """
    if type(requested) is not int or requested < 1 or type(seed) is not int:
        raise ReviewError("invalid_request")
    accepted: dict[str, SpecificationFact] = {}
    issues: list[str] = []
    for fact in facts:
        try:
            fact.validate(corpus)
            if not corpus.synthetic and fact.fingerprint not in verified_source_fact_hashes:
                raise ReviewError("source_fact_not_verified")
            # Ignore wording/provenance differences for duplicate factual content.
            identity = digest(
                (
                    fact.models,
                    fact.label.strip().casefold(),
                    fact.value.strip(),
                    fact.unit.strip(),
                    fact.condition.strip(),
                )
            )
            accepted.setdefault(identity, fact)
        except ValueError as exc:
            issues.append(str(exc))
    ordered = [accepted[key] for key in sorted(accepted)]
    random.Random(seed).shuffle(ordered)
    candidates = []
    for index, fact in enumerate(ordered[:requested], 1):
        qid = f"Q{index:04d}"
        warning = "[합성 fixture · 실제 Brother 사양 아님] " if corpus.synthetic else ""
        condition = f" ({fact.condition})" if fact.condition else ""
        question = ResponseQuestion(
            qid, f"{warning}{fact.models[0]}의 {fact.label}{condition}은 무엇인가요?"
        )
        answer = f"{fact.value}{(' ' + fact.unit) if fact.unit else ''}"
        if fact.condition:
            answer += f" ({fact.condition})"
        key_fact = KeyFact("fact-1", f"{fact.label}: {answer}", fact.support_options)
        sidecar = GoldSidecar(
            qid,
            question_hash(question.question),
            answer,
            (key_fact,),
            fact.models,
            replace(
                fact.provenance,
                generation_method="offline_rule",
                generator_version=GENERATOR_VERSION,
            ),
            corpus.fingerprint,
        )
        sidecar.validate(corpus)
        candidates.append(
            Candidate(
                question,
                sidecar,
                fact.value,
                fact.unit,
                fact.condition,
                seed,
            )
        )
    return CandidateBundle(
        tuple(candidates), corpus, seed, GENERATOR_VERSION, requested, tuple(issues)
    )
