"""STEP2 tests use synthetic source attestations, never actual Gold approval."""

from __future__ import annotations

import dataclasses
from collections import Counter

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_phase2_step1 import corpus as step1_corpus_fixture
from test_lab_phase2_step1 import fact as step1_fact_fixture

from brag.evaluate.lab.allocation import joint_capacity, plan_allocation
from brag.evaluate.lab.candidate_validation import (
    SourceVerification,
    deduplicate,
    suggest_difficulty,
    validate_candidate,
)
from brag.evaluate.lab.config import category_counts, difficulty_counts
from brag.evaluate.lab.contracts import Difficulty
from brag.evaluate.lab.corpus import digest
from brag.evaluate.lab.exam import question_hash
from brag.evaluate.lab.offline_questions import generate_single_spec
from brag.evaluate.lab.providers import ResponseQuestion
from brag.evaluate.lab.review import ReviewStatus


@pytest.fixture
def corpus():
    return step1_corpus_fixture.__wrapped__()


@pytest.fixture
def fact(corpus):
    return step1_fact_fixture.__wrapped__(corpus)


@pytest.fixture
def candidate(corpus, fact):
    item = generate_single_spec(corpus, (fact,), requested=1, seed=0).candidates[0]
    return dataclasses.replace(item, difficulty=suggest_difficulty(item))


@pytest.fixture
def record(corpus, candidate):
    key = candidate.sidecar.key_facts[0]
    return SourceVerification(
        "test-height",
        digest(key.text),
        corpus.fingerprint,
        key.support_options[0],
        candidate.sidecar.applicable_models,
        candidate.value,
        candidate.unit,
        candidate.condition,
        "value",
        True,
        "synthetic_test_fixture",
        "not actual PDF evidence",
    )


def changed_question(candidate, text):
    return dataclasses.replace(
        candidate,
        question=ResponseQuestion(candidate.question.qid, text),
        sidecar=dataclasses.replace(candidate.sidecar, question_sha256=question_hash(text)),
    )


def test_structure_is_not_semantic_verification(corpus, candidate, record):
    unknown = validate_candidate(candidate, corpus)
    assert unknown.structure_ok and not unknown.source_supported
    assert unknown.automatic_status == ReviewStatus.REVIEW_REQUIRED
    verified = validate_candidate(candidate, corpus, (record,))
    assert verified.structure_ok and verified.source_supported
    assert verified.automatic_status == ReviewStatus.AUTO_VALIDATED
    assert verified.gold_status == ReviewStatus.DRAFT
    assert candidate.sidecar.status == ReviewStatus.DRAFT


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"value": "999"}, "ANSWER_VALUE_UNIT_CONDITION"),
        ({"unit": "kg"}, "ANSWER_VALUE_UNIT_CONDITION"),
        ({"condition": "other"}, "QUESTION_CONDITION_MISSING"),
    ],
)
def test_value_unit_condition_mismatch(corpus, candidate, record, changes, reason):
    result = validate_candidate(dataclasses.replace(candidate, **changes), corpus, (record,))
    assert result.automatic_status == ReviewStatus.REJECTED
    assert reason in result.reasons


@pytest.mark.parametrize("page", [0, 4])
def test_bad_page_rejected(corpus, candidate, record, page):
    key = candidate.sidecar.key_facts[0]
    ref = dataclasses.replace(key.support_options[0][0], page=page)
    key = dataclasses.replace(key, support_options=((ref,),))
    bad = dataclasses.replace(
        candidate,
        sidecar=dataclasses.replace(
            candidate.sidecar,
            key_facts=(key,),
        ),
    )
    assert validate_candidate(bad, corpus, (record,)).automatic_status == ReviewStatus.REJECTED


def test_unknown_document_rejected(corpus, candidate):
    key = candidate.sidecar.key_facts[0]
    ref = dataclasses.replace(key.support_options[0][0], document_id="not-allowed")
    bad = dataclasses.replace(
        candidate,
        sidecar=dataclasses.replace(
            candidate.sidecar,
            key_facts=(dataclasses.replace(key, support_options=((ref,),)),),
        ),
    )
    assert not validate_candidate(bad, corpus).structure_ok


def test_and_or_support(corpus, candidate, record):
    key = candidate.sidecar.key_facts[0]
    first = key.support_options[0][0]
    second = dataclasses.replace(first, page=3)
    alt = dataclasses.replace(first, page=1)
    options = ((first, second), (alt,))
    updated = dataclasses.replace(key, support_options=options)
    item = dataclasses.replace(
        candidate,
        sidecar=dataclasses.replace(candidate.sidecar, key_facts=(updated,)),
        difficulty="상",
    )
    only_first = dataclasses.replace(record, references=(first,))
    assert not validate_candidate(item, corpus, (only_first,)).source_supported
    complete = dataclasses.replace(record, references=(first, second))
    alternative = dataclasses.replace(record, references=(alt,))
    assert validate_candidate(item, corpus, (complete,)).source_supported
    assert validate_candidate(item, corpus, (alternative,)).source_supported


def test_each_key_fact_needs_own_support(corpus, candidate, record):
    key = dataclasses.replace(
        candidate.sidecar.key_facts[0],
        fact_id="second",
        text="different fact " + candidate.sidecar.expected_answer,
    )
    item = dataclasses.replace(
        candidate,
        sidecar=dataclasses.replace(
            candidate.sidecar, key_facts=(*candidate.sidecar.key_facts, key)
        ),
        difficulty="상",
    )
    result = validate_candidate(item, corpus, (record,))
    assert result.fact_support == (("fact-1", True), ("second", False))
    assert not result.source_supported


@pytest.mark.parametrize(
    "question_transform",
    [
        lambda q: q.replace("DCP-T530DW", ""),
        lambda q: q.replace("DCP-T530DW", "DCP-T535DW"),
    ],
)
def test_missing_or_outside_model(corpus, candidate, record, question_transform):
    result = validate_candidate(
        changed_question(candidate, question_transform(candidate.question.question)),
        corpus,
        (record,),
    )
    assert not result.structure_ok
    assert "QUESTION_MODEL_SCOPE" in result.reasons


def test_document_model_scope_is_not_fact_scope(corpus, candidate, record):
    other = next(
        m
        for m in corpus.documents[0].applicable_models
        if m not in candidate.sidecar.applicable_models
    )
    q = candidate.question.question.replace(candidate.sidecar.applicable_models[0], other)
    item = changed_question(candidate, q)
    item = dataclasses.replace(
        item, sidecar=dataclasses.replace(item.sidecar, applicable_models=(other,))
    )
    result = validate_candidate(item, corpus, (record,))
    assert "FACT_MODEL_SCOPE" in result.reasons
    assert not result.structure_ok


def test_source_record_does_not_cross_corpus(corpus, candidate, record):
    bad = dataclasses.replace(record, corpus_fingerprint="b" * 64)
    result = validate_candidate(candidate, corpus, (bad,))
    assert not result.source_supported and "INVALID_SOURCE_RECORD" in result.reasons


@pytest.mark.parametrize("qualifier", ["maximum", "minimum", "typical"])
def test_qualifier_not_silently_inferred(corpus, candidate, record, qualifier):
    result = validate_candidate(
        candidate, corpus, (dataclasses.replace(record, qualifier=qualifier),)
    )
    assert not result.source_supported


def test_missing_condition_ambiguity(corpus, candidate, record):
    text = candidate.question.question.replace(f" ({candidate.condition})", "")
    result = validate_candidate(changed_question(candidate, text), corpus, (record,))
    assert "QUESTION_CONDITION_MISSING" in result.reasons
    unclear = changed_question(
        candidate, candidate.question.question.replace("가상 시험용 높이", "그것")
    )
    result = validate_candidate(unclear, corpus, (record,))
    assert "UNCLEAR_REFERENT" in result.reasons


def test_difficulty_is_content_based_not_length(candidate):
    assert suggest_difficulty(candidate) == "중"
    easy = dataclasses.replace(candidate, unit="", condition="")
    assert suggest_difficulty(easy) == "하"
    assert (
        suggest_difficulty(
            changed_question(easy, easy.question.question + " 길이만 늘린 질문" * 10)
        )
        == "하"
    )


def test_duplicate_punctuation_and_fact_rephrasing(candidate):
    punctuation = changed_question(
        candidate, "  " + candidate.question.question.replace("?", "！") + " "
    )
    different_wording = changed_question(
        candidate, candidate.question.question.replace("무엇인가요", "알려주세요")
    )
    unique, dups = deduplicate((candidate, punctuation, different_wording))
    assert len(unique) == 1
    assert [r for _, r in dups] == ["QUESTION_DUPLICATE", "FACT_DUPLICATE"]


def test_other_model_or_condition_preserved(corpus, candidate):
    other = next(
        m
        for m in corpus.documents[0].applicable_models
        if m not in candidate.sidecar.applicable_models
    )
    second = changed_question(
        candidate,
        candidate.question.question.replace(candidate.sidecar.applicable_models[0], other),
    )
    second = dataclasses.replace(
        second, sidecar=dataclasses.replace(second.sidecar, applicable_models=(other,))
    )
    unique, _ = deduplicate((candidate, second))
    assert len(unique) == 2
    third = dataclasses.replace(
        candidate,
        condition="different valid condition",
        question=ResponseQuestion("other", "different valid question"),
    )
    assert len(deduplicate((candidate, third))[0]) == 2


@pytest.mark.parametrize("n", [30, 31, 45, 50, 75, 99, 100])
def test_targets_reuse_phase1_and_do_not_invent(corpus, candidate, record, n):
    plan = plan_allocation(n, Difficulty.MIXED, (candidate,), corpus, source_records=(record,))
    assert plan.category_targets == category_counts(n)
    assert plan.difficulty_targets == difficulty_counts(n, Difficulty.MIXED)
    assert plan.acquired == 1 and plan.unique == 1 and plan.validated == 1 and plan.approved == 0
    assert not plan.can_construct
    assert plan.category_shortfall["single_spec"] == max(0, category_counts(n)["single_spec"] - 1)
    assert plan.approved_category_shortfall == plan.category_targets
    with pytest.raises(ValueError):
        plan.require_complete()


@pytest.mark.parametrize("n", [29, 101, True, 30.0])
def test_invalid_exam_size(corpus, n):
    with pytest.raises(ValueError):
        plan_allocation(n, Difficulty.MIXED, (), corpus)


def test_no_relabel_or_duplicate_inflation(corpus, candidate, record):
    plan = plan_allocation(
        30, Difficulty.MIXED, (candidate, candidate), corpus, source_records=(record,)
    )
    assert plan.unique == 1 and len(plan.duplicates) == 1
    assert plan.available_categories["single_spec"] == 1
    assert plan.available_categories["qsg"] == 0
    assert plan.category_shortfall["single_spec"] == 3
    assert plan.difficulty_shortfall["상"] == 9
    assert candidate.difficulty == "중"


def test_test_only_approval_fixture_counted_separately(corpus, candidate, record):
    sidecar = candidate.sidecar.transition(ReviewStatus.AUTO_VALIDATED, reason="test structure")
    sidecar = sidecar.transition(
        ReviewStatus.APPROVED,
        reason="test-only authority",
        reviewer="test",
        timestamp="2026-11-25T17:00:00+09:00",
        approved_reviewers=frozenset({"test"}),
    )
    item = dataclasses.replace(candidate, sidecar=sidecar)
    assert (
        plan_allocation(30, Difficulty.MIXED, (item,), corpus, source_records=(record,)).approved
        == 0
    )
    plan = plan_allocation(
        30,
        Difficulty.MIXED,
        (item,),
        corpus,
        source_records=(record,),
        approved_reviewers=frozenset({"test"}),
    )
    assert plan.approved == 1 and not plan.can_construct


def test_joint_constraints_not_just_marginal_totals():
    targets = {"a": 2, "b": 1}
    difficulty = {"하": 1, "중": 2}
    assert joint_capacity(targets, difficulty, Counter({("a", "하"): 2, ("b", "중"): 2})) == 2
    assert (
        joint_capacity(
            targets, difficulty, Counter({("a", "하"): 1, ("a", "중"): 1, ("b", "중"): 1})
        )
        == 3
    )


def test_conflicting_unit_in_question(corpus, candidate, record):
    item = changed_question(candidate, candidate.question.question + " kg 단위로 알려주세요")
    result = validate_candidate(item, corpus, (record,))
    assert not result.structure_ok and "QUESTION_UNIT_MISMATCH" in result.reasons


@pytest.mark.parametrize("field", ["value", "unit", "condition"])
def test_nontext_fields_rejected(corpus, candidate, field):
    result = validate_candidate(dataclasses.replace(candidate, **{field: None}), corpus)
    assert result.automatic_status == ReviewStatus.REJECTED


def test_condition_does_not_match_brother_substring(corpus, candidate):
    item = dataclasses.replace(candidate, condition="other")
    assert "QUESTION_CONDITION_MISSING" in validate_candidate(item, corpus).reasons


def test_range_is_not_a_maximum(corpus, candidate, record):
    item = changed_question(candidate, candidate.question.question + " 최대값으로 알려주세요")
    result = validate_candidate(item, corpus, (dataclasses.replace(record, qualifier="range"),))
    assert "RANGE_BOUND_CONFUSION" in result.reasons


def test_unclear_specification_not_auto_verified(corpus, candidate, record):
    text = candidate.question.question.replace("가상 시험용 높이", "사양")
    result = validate_candidate(changed_question(candidate, text), corpus, (record,))
    assert result.structure_ok and "SPECIFICATION_LABEL_REVIEW" in result.reasons
    assert result.automatic_status == ReviewStatus.REVIEW_REQUIRED


def test_negative_support_requires_complete_scope_review(corpus, candidate, record):
    key = dataclasses.replace(candidate.sidecar.key_facts[0], text="기능 지원: 미지원")
    text = candidate.question.question.split("의 ")[0] + "의 기능 지원은 무엇인가요?"
    item = dataclasses.replace(
        changed_question(candidate, text),
        value="미지원",
        unit="",
        condition="",
        difficulty="하",
        sidecar=dataclasses.replace(
            changed_question(candidate, text).sidecar, expected_answer="미지원", key_facts=(key,)
        ),
    )
    source = dataclasses.replace(
        record,
        fact_text_sha256=digest(key.text),
        value="미지원",
        unit="",
        condition="",
        qualifier="support",
    )
    result = validate_candidate(item, corpus, (source,))
    assert result.structure_ok and result.source_supported
    assert result.automatic_status == ReviewStatus.REVIEW_REQUIRED
    assert "NEGATIVE_SUPPORT_SCOPE_REVIEW" in result.reasons
