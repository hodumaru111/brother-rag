"""Minimal provider boundary; the existing engine is deliberately not rewired."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .config import LabConfig, validate_config
from .contracts import ExamItem, GoldItem
from .corpus import SourceCorpus, digest
from .exam import build_exam, exam_jsonl, gold_jsonl, sha256_text
from .review import GoldSidecar, ReviewError


@dataclass(frozen=True)
class ResponseQuestion:
    """New candidate response boundary: no category, Gold, passage or round."""

    qid: str
    question: str


@dataclass(frozen=True)
class SyntheticBundle:
    items: tuple[ExamItem, ...]
    gold: tuple[GoldItem, ...]
    exam_sha256: str
    gold_sha256: str


class ExamProvider(Protocol):
    name: str
    version: str

    def supply(self, cfg: LabConfig, round_index: int) -> SyntheticBundle: ...


class SyntheticQuestionProvider:
    name = "synthetic"
    version = "synthetic-wrapper-1"

    def supply(self, cfg: LabConfig, round_index: int) -> SyntheticBundle:
        validate_config(cfg)
        items, gold = build_exam(cfg, round_index)
        return SyntheticBundle(
            tuple(items),
            tuple(gold),
            sha256_text(exam_jsonl({round_index: items})),
            sha256_text(gold_jsonl({round_index: gold})),
        )


@dataclass(frozen=True)
class Candidate:
    question: ResponseQuestion
    sidecar: GoldSidecar
    value: str
    unit: str
    condition: str
    seed: int
    category: str = "single_spec"
    difficulty: str = "하"


@dataclass(frozen=True)
class CandidateBundle:
    candidates: tuple[Candidate, ...]
    corpus: SourceCorpus
    seed: int
    generator_version: str
    requested: int
    issues: tuple[str, ...]

    @property
    def shortfall(self) -> int:
        return self.requested - len(self.candidates)

    @property
    def fingerprint(self) -> str:
        from dataclasses import asdict

        return digest(asdict(self))

    def response_inputs(
        self, *, reviewers: frozenset[str] = frozenset()
    ) -> tuple[ResponseQuestion, ...]:
        """Explicit gate only; does not execute or add anything to the Phase 1 engine."""
        from .exam import question_hash

        if type(self.requested) is not int or self.requested < 1 or not self.candidates:
            raise ReviewError("invalid_candidate_bundle")
        if len({c.question.qid for c in self.candidates}) != len(self.candidates):
            raise ReviewError("duplicate_candidate_ids")
        for item in self.candidates:
            if item.question.qid != item.sidecar.question_id:
                raise ReviewError("qid_mismatch")
            if question_hash(item.question.question) != item.sidecar.question_sha256:
                raise ReviewError("question_changed")
            item.sidecar.require_approved(self.corpus, reviewers)
        if self.shortfall:
            raise ReviewError("candidate_shortfall")
        return tuple(item.question for item in self.candidates)
