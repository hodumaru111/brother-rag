"""Capacity/feasibility report only. Does not freeze, approve or run exams."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass

from .candidate_validation import SourceVerification, deduplicate, validate_candidate
from .config import (
    MAX_QUESTIONS,
    MIN_QUESTIONS,
    allocation_targets,
)
from .contracts import CATEGORIES, Difficulty
from .corpus import SourceCorpus
from .providers import Candidate
from .review import ReviewStatus


@dataclass(frozen=True)
class AllocationReport:
    requested: int
    category_targets: dict[str, int]
    difficulty_targets: dict[str, int]
    acquired: int
    unique: int
    validated: int
    approved: int
    available_categories: dict[str, int]
    available_difficulties: dict[str, int]
    category_shortfall: dict[str, int]
    difficulty_shortfall: dict[str, int]
    approved_category_shortfall: dict[str, int]
    approved_difficulty_shortfall: dict[str, int]
    duplicates: tuple[tuple[str, str], ...]
    reasons: tuple[str, ...]
    jointly_assignable_approved: int
    can_construct: bool

    def require_complete(self) -> None:
        if not self.can_construct:
            raise ValueError("incomplete_or_unapproved_exam")


def joint_capacity(
    category_targets: dict[str, int],
    difficulty_targets: dict[str, int],
    cells: Counter[tuple[str, str]],
) -> int:
    """Integral bipartite max-flow: marginal counts alone do not prove feasibility."""
    graph: dict[str, dict[str, int]] = {}

    def edge(a: str, b: str, capacity: int) -> None:
        graph.setdefault(a, {})[b] = capacity
        graph.setdefault(b, {})[a] = 0

    for category, count in category_targets.items():
        edge("source", "c:" + category, count)
        for difficulty in difficulty_targets:
            edge("c:" + category, "d:" + difficulty, cells[category, difficulty])
    for difficulty, count in difficulty_targets.items():
        edge("d:" + difficulty, "sink", count)
    total = 0
    while True:
        parent = {"source": ""}
        queue = deque(["source"])
        while queue and "sink" not in parent:
            node = queue.popleft()
            for other, capacity in graph[node].items():
                if capacity > 0 and other not in parent:
                    parent[other] = node
                    queue.append(other)
        if "sink" not in parent:
            return total
        capacity = sum(category_targets.values())
        node = "sink"
        while parent[node]:
            capacity = min(capacity, graph[parent[node]][node])
            node = parent[node]
        node = "sink"
        while parent[node]:
            before = parent[node]
            graph[before][node] -= capacity
            graph[node][before] += capacity
            node = before
        total += capacity


def plan_allocation(
    requested: int,
    difficulty: Difficulty,
    candidates: tuple[Candidate, ...],
    corpus: SourceCorpus | None,
    *,
    source_records: tuple[SourceVerification, ...] = (),
    approved_reviewers: frozenset[str] = frozenset(),
    category_targets: dict[str, int] | None = None,
    difficulty_targets: dict[str, int] | None = None,
) -> AllocationReport:
    if type(requested) is not int or not MIN_QUESTIONS <= requested <= MAX_QUESTIONS:
        raise ValueError("questions_must_be_30_to_100")
    if not isinstance(difficulty, Difficulty):
        raise ValueError("invalid_difficulty")
    if candidates and corpus is None:
        raise ValueError("candidate_corpus_required")
    targets, diff_targets = allocation_targets(
        requested, difficulty, category_targets, difficulty_targets
    )
    unique, duplicates = deduplicate(candidates)
    available = Counter(c.category for c in unique)
    available_diff = Counter(c.difficulty for c in unique)
    valid = []
    approved = []
    for candidate in unique:
        result = validate_candidate(candidate, corpus, source_records)
        if result.automatic_status != ReviewStatus.AUTO_VALIDATED:
            continue
        valid.append(candidate)
        try:
            candidate.sidecar.require_approved(corpus, approved_reviewers)
        except ValueError:
            continue
        approved.append(candidate)
    approved_cat = Counter(c.category for c in approved)
    approved_diff = Counter(c.difficulty for c in approved)
    cells = Counter((c.category, c.difficulty) for c in approved)
    flow = joint_capacity(targets, diff_targets, cells)
    from .bank_filters import SUPPORTED_CATEGORIES

    reasons = []
    for category in CATEGORIES:
        if available[category] < targets[category]:
            reasons.append("CATEGORY_SHORTFALL:" + category)
        if (
            category not in SUPPORTED_CATEGORIES
            and available[category] == 0
            and targets[category] > 0
        ):
            reasons.append("GENERATOR_NOT_IMPLEMENTED:" + category)
    if len(approved) < requested:
        reasons.append("APPROVED_GOLD_SHORTFALL")
    if flow < requested:
        reasons.append("JOINT_CATEGORY_DIFFICULTY_SHORTFALL")
    return AllocationReport(
        requested,
        targets,
        diff_targets,
        len(candidates),
        len(unique),
        len(valid),
        len(approved),
        {k: available[k] for k in targets},
        {k: available_diff[k] for k in diff_targets},
        {k: max(0, v - available[k]) for k, v in targets.items()},
        {k: max(0, v - available_diff[k]) for k, v in diff_targets.items()},
        {k: max(0, v - approved_cat[k]) for k, v in targets.items()},
        {k: max(0, v - approved_diff[k]) for k, v in diff_targets.items()},
        duplicates,
        tuple(reasons),
        flow,
        flow == requested,
    )
