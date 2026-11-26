"""Answer-bearing user drafts: immutable intake, never an approved Gold bank."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from brag.models import extract_models, in_scope_codes

from .candidate_import import CATEGORY_MAP
from .candidate_validation import normalized_question
from .corpus import EvidenceReference, SourceCorpus, digest
from .materials import _secret
from .providers import ResponseQuestion


@dataclass(frozen=True)
class AnswerDraft:
    question: ResponseQuestion
    source_id: str
    source_sha256: str
    original_json: str
    proposed_category: str
    models: tuple[str, ...]
    expected_answer: str | None
    answerable: bool | None
    references: tuple[EvidenceReference, ...]
    issues: tuple[str, ...]
    source_status: str = "NOT_INDEPENDENTLY_VERIFIED"
    gold_status: str = "DRAFT"

    def response_input(self):
        raise ValueError("unapproved_import_not_executable")


def import_answers(path: Path, corpus: SourceCorpus) -> tuple[AnswerDraft, ...]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    if _secret(text):
        raise ValueError("secret_material")
    obj = json.loads(text)
    if obj.get("format") != "unverified_question_candidate_pool_v1":
        raise ValueError("unsupported_answer_pool")
    # Provenance must explicitly identify practice material, not a hidden source.
    provenance = obj.get("provenance", "")
    if "not official hidden evaluation questions" not in provenance:
        raise ValueError("nonhidden_origin_required")
    items = obj.get("questions")
    if not isinstance(items, list) or not items:
        raise ValueError("missing_items")
    sha = hashlib.sha256(raw).hexdigest()
    ids = set()
    result = []
    for item in items:
        qid, question = item.get("candidate_id"), item.get("question")
        if not isinstance(qid, str) or not qid or qid in ids:
            raise ValueError("missing_or_duplicate_id")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("missing_question")
        ids.add(qid)
        issues, refs = [], []
        models = tuple(in_scope_codes(question))
        category = CATEGORY_MAP.get(item.get("proposed_category"), "")
        if not category:
            issues.append("UNKNOWN_CATEGORY")
        if any(not m.in_scope for m in extract_models(question)):
            issues.append("OUT_OF_SCOPE_MODEL")
        answerable = item.get("answerable")
        answer = item.get("expected_answer")
        if type(answerable) is not bool:
            issues.append("ANSWERABILITY_REVIEW")
        if not isinstance(answer, str) or not answer.strip():
            issues.append("ANSWER_REVIEW")
        if item.get("review_status") != "DRAFT":
            issues.append("AUTHOR_STATUS_NOT_AUTHORIZATION")
        for ref in item.get("evidence_references", []):
            try:
                doc = corpus.document(ref["document_id"])
                evidence = EvidenceReference(doc.document_id, doc.document_sha256, ref["page"])
                evidence.validate(corpus, models or doc.applicable_models)
                refs.append(evidence)
            except (KeyError, TypeError, ValueError):
                issues.append("INVALID_MODEL_DOCUMENT_OR_PHYSICAL_PAGE")
        if answerable is True and not refs:
            issues.append("MISSING_POSITIVE_EVIDENCE")
        if answerable is False:
            issues.append("SCOPE_REFUSAL_POLICY_REVIEW")
        if not models:
            issues.append("MODEL_SCOPE_REVIEW")
        result.append(
            AnswerDraft(
                ResponseQuestion(qid, question),
                obj["pool_id"],
                sha,
                json.dumps(item, ensure_ascii=False, sort_keys=True),
                category,
                models,
                answer,
                answerable,
                tuple(refs),
                tuple(issues),
            )
        )
    return tuple(result)


def compare_drafts(items, other_sets):
    """Conservative lexical triage. Similarity does not prove factual equivalence."""
    from difflib import SequenceMatcher

    rows = []
    for item in items:
        q = normalized_question(item.question.question)
        for source, others in other_sets.items():
            best = None
            for qid, question in others:
                other = normalized_question(question)
                ratio = SequenceMatcher(None, q, other).ratio()
                if best is None or ratio > best[0]:
                    best = (ratio, qid)
            if best:
                rows.append(
                    {
                        "qid": item.question.qid,
                        "other_set": source,
                        "other_id": best[1],
                        "similarity": best[0],
                        "relation": "EXACT_QUESTION"
                        if best[0] == 1
                        else "SEMANTIC_OR_PARTIAL_REVIEW_REQUIRED",
                        "held_out": False,
                    }
                )
    return rows


def draft_fingerprint(items):
    return digest([item.original_json for item in items])
