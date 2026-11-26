"""STEP6 synthetic regression: no real Gold approvals or provider calls."""

from __future__ import annotations

import json
from dataclasses import asdict, replace

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_exam_profiles import CONFIG
from test_lab_phase2_step1 import corpus as make_corpus

from brag.evaluate.lab.answer_candidates import compare_drafts, import_answers
from brag.evaluate.lab.bank_filters import filter_bank, preview_bank
from brag.evaluate.lab.candidate_validation import SourceVerification, validate_candidate
from brag.evaluate.lab.capability_questions import (
    Condition,
    Predicate,
    diagnose_variant_format,
    format_variant,
    generate_hierarchy,
    generate_selection,
)
from brag.evaluate.lab.corpus import EvidenceReference, digest
from brag.evaluate.lab.document_structure import DocumentStructure, StructureNode
from brag.evaluate.lab.exam_profiles import load_profile_registry
from brag.evaluate.lab.format_checks import FormatSpec
from brag.evaluate.lab.providers import CandidateBundle
from brag.evaluate.lab.review import KeyFact, ReviewStatus
from brag.evaluate.lab.rule_questions import (
    CONTENT_DOMAINS,
    RuleTask,
    VerifiedAtom,
    build_rule,
    generate_rules,
)


@pytest.fixture
def corpus():
    return make_corpus.__wrapped__()


def atom(
    corpus,
    text="가상 작업",
    *,
    role="step",
    model=None,
    page=1,
    key="capacity",
    value=None,
    unit="",
    basis="fixture",
    condition="",
):
    d = corpus.documents[0]
    model = model or d.applicable_models[0]
    ref = EvidenceReference(d.document_id, d.document_sha256, page)
    fact = KeyFact(digest((text, model))[:8], text, ((ref,),), (model,))
    record = SourceVerification(
        key,
        digest(text),
        corpus.fingerprint,
        (ref,),
        (model,),
        value or text,
        unit,
        condition,
        "value",
        corpus.synthetic,
        "synthetic_fixture",
        "not real PDF",
        basis,
    )
    return VerifiedAtom(fact, record, role)


def task(corpus, category="usage_setup"):
    a = atom(corpus)
    if category == "qsg":
        d = next(d for d in corpus.documents if d.document_id.startswith("QSG-"))
        ref = EvidenceReference(d.document_id, d.document_sha256, 1)
        a = replace(
            a,
            fact=replace(
                a.fact, support_options=((ref,),), applicable_models=(d.applicable_models[0],)
            ),
            record=replace(
                a.record, references=(ref,), applicable_models=(d.applicable_models[0],)
            ),
        )
    atoms = (
        (replace(a, relation="action"), atom(corpus, "가상 원인", role="cause"))
        if category == "troubleshooting"
        else (a,)
    )
    if category == "no_evidence":
        atoms = ()
    return RuleTask(
        category,
        "가상 시험 작업을 설명하세요.",
        a.record.applicable_models,
        atoms,
        "product_settings",
        ("procedural_order",),
        scope_basis="real_time" if category == "no_evidence" else "",
        scope_reason="정적 공식 자료에는 현재 시각의 개별 장치 상태가 없음"
        if category == "no_evidence"
        else "",
    )


@pytest.mark.parametrize("category", ["usage_setup", "troubleshooting", "qsg", "no_evidence"])
def test_new_rules(corpus, category):
    t = task(corpus, category)
    b = generate_rules(corpus, (t, t), category, 2, 1)
    assert len(b.candidates) == 1 and b.shortfall == 1
    c = b.candidates[0]
    assert validate_candidate(c, corpus, tuple(a.record for a in t.atoms)).structure_ok
    assert c.sidecar.answerable is (category != "no_evidence")
    assert set(asdict(c.question)) == {"qid", "question"}
    with pytest.raises(ValueError):
        b.response_inputs()
    assert c.sidecar.status == ReviewStatus.DRAFT


@pytest.mark.parametrize(
    "field,value",
    [
        ("scope_basis", "search_miss"),
        ("scope_reason", ""),
        ("models", ()),
    ],
)
def test_refusal_requires_scope_not_missing_search(corpus, field, value):
    with pytest.raises(ValueError):
        build_rule(corpus, replace(task(corpus, "no_evidence"), **{field: value}), 1)


def test_explicit_nonsupport_not_scope_refusal(corpus):
    a = replace(atom(corpus), relation="negative_support")
    with pytest.raises(ValueError, match="negative_scope"):
        a.validate(corpus, a.record.applicable_models)
    a = replace(
        a, explicit_negative_scope=True, record=replace(a.record, explicit_negative_scope=True)
    )
    a.validate(corpus, a.record.applicable_models)


def test_real_facts_need_attestation(corpus):
    real = replace(corpus, synthetic=False)
    t = task(real)
    with pytest.raises(ValueError, match="attestation"):
        build_rule(real, t, 1)
    c = build_rule(real, t, 1, pins=frozenset(a.fingerprint for a in t.atoms))
    assert c.sidecar.status == ReviewStatus.DRAFT


def test_tamper_and_missing_record(corpus):
    t = task(corpus)
    c = build_rule(corpus, t, 1)
    records = tuple(a.record for a in t.atoms)
    assert not validate_candidate(c, corpus).structure_ok
    assert not validate_candidate(
        replace(c, sidecar=replace(c.sidecar, expected_answer="捏造")), corpus, records
    ).structure_ok
    assert not validate_candidate(
        replace(c, question=replace(c.question, question="変造")), corpus, records
    ).structure_ok


def selection(corpus, expr, *, values=("10", "20", "20")):
    models = corpus.documents[0].applicable_models[: len(values)]
    atoms = tuple(
        atom(corpus, f"가상 용량 {v} 매", model=m, value=v, unit="매")
        for m, v in zip(models, values, strict=True)
    )
    return generate_selection(corpus, atoms, models, expr, 1)


@pytest.mark.parametrize(
    "op,value,count",
    [
        ("eq", "20", 2),
        ("gt", "20", 0),
        ("ge", "20", 2),
        ("lt", "20", 1),
        ("le", "20", 3),
        ("min", "", 1),
        ("max", "", 2),
    ],
)
def test_numeric_bounds_and_ties(corpus, op, value, count):
    c = selection(corpus, Predicate("capacity", op, value, "매", "fixture"))
    first = c.sidecar.expected_answer.splitlines()[0]
    assert sum(m in first for m in c.sidecar.applicable_models) == count


@pytest.mark.parametrize("operator,count", [("AND", 1), ("OR", 3), ("NOT", 1)])
def test_boolean_conditions(corpus, operator, count):
    a = Predicate("capacity", "ge", "20", "매", "fixture")
    b = Predicate("capacity", "le", "10", "매", "fixture")
    expr = Condition(operator, (a,) if operator == "NOT" else (a, b))
    if operator == "AND":
        expr = Condition("AND", (a, Condition("NOT", (b,))))
        count = 2
    c = selection(corpus, expr)
    assert (
        sum(m in c.sidecar.expected_answer.splitlines()[0] for m in c.sidecar.applicable_models)
        == count
    )


@pytest.mark.parametrize(
    "expr",
    [
        Predicate("missing", "eq", "20", "매", "fixture"),
        Predicate("capacity", "eq", "20", "kg", "fixture"),
        Predicate("capacity", "eq", "20", "매", "wrong"),
        Predicate("capacity", "eq", "NaN", "매", "fixture"),
        Condition("NOT", ()),
        Condition("XOR", ()),
    ],
)
def test_incomplete_not_none(corpus, expr):
    with pytest.raises(ValueError):
        selection(corpus, expr)


def tree(corpus):
    d = corpus.documents[0]
    r = EvidenceReference(d.document_id, d.document_sha256, 1)
    m = d.applicable_models
    return DocumentStructure(
        corpus,
        (
            StructureNode("root", "부록", None, 0, r, m, True),
            StructureNode("spec", "사양", "root", 0, r, m, True),
            StructureNode("paper", "용지", "spec", 0, r, m, True),
            StructureNode("scan", "스캔", "spec", 1, r, m, True),
        ),
        printed_offsets={d.document_id: 0},
    )


@pytest.mark.parametrize(
    "mode,node",
    [
        ("path", "paper"),
        ("parent", "paper"),
        ("children", "spec"),
        ("order", "spec"),
        ("neighbors", "spec"),
        ("models", "paper"),
    ],
)
def test_hierarchy(corpus, mode, node):
    t = tree(corpus)
    c = generate_hierarchy(t, node, corpus.documents[0].applicable_models, 1, mode=mode)
    assert validate_candidate(c, corpus, tuple(a.record for a in c.task.atoms)).structure_ok
    assert "설명서" in c.question.question


def test_unverified_tree_blocks(corpus):
    t = tree(corpus)
    t.nodes["paper"] = replace(t.nodes["paper"], source_verified=False)
    with pytest.raises(ValueError):
        generate_hierarchy(t, "paper", corpus.documents[0].applicable_models, 1)


@pytest.mark.parametrize(
    "kind,answer",
    [
        ("free_text", "가상 작업"),
        ("path", "부록 > 사양"),
        ("numbered", "1. 가상 작업"),
        ("bullets", "- 가상 작업"),
        ("table", "|항목|값|\n|---|---|\n|작업|설정|"),
        ("json", '{"답":"가상 작업"}'),
        ("one_line", "값: 가상 작업"),
    ],
)
def test_formats_linked_and_no_difficulty_inflation(corpus, kind, answer):
    c = build_rule(corpus, task(corpus), 1)
    v = format_variant(c, FormatSpec(kind))
    records = tuple(a.record for a in c.task.atoms)
    assert v.difficulty == c.difficulty
    assert v.independent_fact_id == c.independent_fact_id
    assert v.parent_candidate_id == c.question.qid
    assert diagnose_variant_format(v, answer).ok is True
    assert validate_candidate(v, corpus, records).structure_ok
    assert len(filter_bank((c, v))) == 1
    assert len(filter_bank((c, v), exclude_variants=False)) == 2


def test_variant_changed(corpus):
    c = build_rule(corpus, task(corpus), 1)
    v = format_variant(c, FormatSpec("json"))
    bad = replace(v, sidecar=replace(v.sidecar, expected_answer="altered"))
    assert not validate_candidate(bad, corpus, tuple(a.record for a in c.task.atoms)).structure_ok


def input_pool(corpus):
    d = corpus.documents[0]
    return {
        "format": "unverified_question_candidate_pool_v1",
        "pool_id": "test-v2",
        "provenance": "self-authored; not official hidden evaluation questions",
        "questions": [
            {
                "candidate_id": "TEST-1",
                "question": f"{d.applicable_models[0]}의 가상 값은?",
                "proposed_category": "single_spec",
                "review_status": "DRAFT",
                "answerable": True,
                "expected_answer": "가상 답",
                "evidence_references": [{"document_id": d.document_id, "page": 1}],
            }
        ],
    }


def test_v2_preserves_original(corpus, tmp_path):
    obj = input_pool(corpus)
    p = tmp_path / "v2.json"
    raw = json.dumps(obj).encode()
    p.write_bytes(raw)
    row = import_answers(p, corpus)[0]
    assert json.loads(row.original_json) == obj["questions"][0]
    assert row.expected_answer == "가상 답" and row.answerable is True
    assert p.read_bytes() == raw and row.gold_status == "DRAFT"
    assert row.source_status == "NOT_INDEPENDENTLY_VERIFIED"
    with pytest.raises(ValueError):
        row.response_input()
    assert (
        compare_drafts((row,), {"V1": [("old", row.question.question)]})[0]["relation"]
        == "EXACT_QUESTION"
    )


@pytest.mark.parametrize("page,ok", [(0, False), (1, True), (True, False), (99999, False)])
def test_v2_page_scope(corpus, tmp_path, page, ok):
    obj = input_pool(corpus)
    obj["questions"][0]["evidence_references"][0]["page"] = page
    p = tmp_path / "v2.json"
    p.write_text(json.dumps(obj), "utf-8")
    issues = import_answers(p, corpus)[0].issues
    assert ("INVALID_MODEL_DOCUMENT_OR_PHYSICAL_PAGE" not in issues) == ok


def test_v2_negative_and_duplicate(corpus, tmp_path):
    obj = input_pool(corpus)
    obj["questions"][0].update(answerable=False, evidence_references=[])
    p = tmp_path / "v2.json"
    p.write_text(json.dumps(obj), "utf-8")
    assert "SCOPE_REFUSAL_POLICY_REVIEW" in import_answers(p, corpus)[0].issues
    obj["questions"] *= 2
    p.write_text(json.dumps(obj), "utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        import_answers(p, corpus)


def test_domains_profile_shortage(corpus, tmp_path):
    config = tmp_path / "profiles.yaml"
    config.write_text(json.dumps(CONFIG), "utf-8")
    registry = load_profile_registry(config)
    profile = registry.select("balanced")
    c = build_rule(corpus, task(corpus), 1)
    assert len(CONTENT_DOMAINS) == 17
    assert filter_bank((c,), domains=("security",)) == ()
    result = preview_bank(
        registry,
        profile,
        corpus=corpus,
        candidates=(c,),
        source_records=tuple(a.record for a in c.task.atoms),
        domains=("product_settings",),
        models=c.sidecar.applicable_models,
    )
    assert result["allocation"]["approved"] == 0 and not result["profile_can_construct"]
    assert all(v == "IMPLEMENTED" for v in result["generator_status"].values())
    assert sum(result["allocation"]["approved_category_shortfall"].values()) == 30
    with pytest.raises(ValueError):
        CandidateBundle((c,), corpus, 1, "rule", 30, ()).response_inputs()


@pytest.mark.parametrize("category", ["usage_setup", "troubleshooting", "qsg", "no_evidence"])
def test_rule_pool_roundtrip(corpus, category, tmp_path):
    from brag.evaluate.lab.profile_pool import load_profile_pool

    t = task(corpus, category)
    c = build_rule(corpus, t, 1)
    p = tmp_path / "pool.json"
    obj = {
        "corpus": asdict(corpus),
        "candidates": [asdict(c)],
        "source_records": [asdict(a.record) for a in t.atoms],
    }
    p.write_text(json.dumps(obj), "utf-8")
    _, items, records = load_profile_pool(p)
    assert items == (c,) and records == tuple(a.record for a in t.atoms)
    obj["candidates"][0]["sidecar"]["status"] = "APPROVED"
    p.write_text(json.dumps(obj), "utf-8")
    with pytest.raises(ValueError):
        load_profile_pool(p)


def test_variant_pool_roundtrip(corpus, tmp_path):
    from brag.evaluate.lab.profile_pool import load_profile_pool

    c = build_rule(corpus, task(corpus), 1)
    v = format_variant(c, FormatSpec("json", required_keys=("answer",)))
    p = tmp_path / "pool.json"
    p.write_text(
        json.dumps(
            {
                "corpus": asdict(corpus),
                "candidates": [asdict(v)],
                "source_records": [asdict(a.record) for a in c.task.atoms],
            }
        ),
        "utf-8",
    )
    assert load_profile_pool(p)[1] == (v,)


def test_fact_and_or_proofs(corpus):
    a = atom(corpus)
    ref = a.record.references[0]
    r2 = replace(ref, page=2)
    r3 = replace(ref, page=3)
    # Option 1 requires pages1 AND2, option2 permits page3 alone.
    a = replace(a, fact=replace(a.fact, support_options=((ref, r2), (r3,))))
    with pytest.raises(ValueError, match="binding"):
        a.validate(corpus, a.record.applicable_models)
    replace(a, record=replace(a.record, references=(r3,))).validate(
        corpus, a.record.applicable_models
    )
    replace(a, record=replace(a.record, references=(ref, r2))).validate(
        corpus, a.record.applicable_models
    )


def test_format_variant_changed_keys_is_not_same_candidate(corpus):
    c = build_rule(corpus, task(corpus), 1)
    v = format_variant(c, FormatSpec("json"))
    mutated = replace(v, format_spec=FormatSpec("json", required_keys=("different",)))
    assert not validate_candidate(
        mutated, corpus, tuple(a.record for a in c.task.atoms)
    ).structure_ok


def test_qsg_cannot_borrow_manual_source(corpus):
    with pytest.raises(ValueError, match="qsg_source"):
        build_rule(corpus, replace(task(corpus), category="qsg"), 1)


def test_wrong_page_and_model(corpus):
    a = atom(corpus)
    a = replace(
        a, record=replace(a.record, references=(replace(a.record.references[0], page=99999),))
    )
    with pytest.raises(ValueError):
        a.validate(corpus, a.fact.applicable_models)
    a = atom(corpus)
    with pytest.raises(ValueError):
        a.validate(corpus, corpus.documents[1].applicable_models)


def test_boolean_incomplete_either_branch_is_blocked(corpus):
    expr = Condition(
        "OR",
        (
            Predicate("capacity", "ge", "1", "매", "fixture"),
            Predicate("missing", "gt", "1", "매", "fixture"),
        ),
    )
    with pytest.raises(ValueError, match="MISSING"):
        selection(corpus, expr)


def test_conflicting_rows_are_blocked(corpus):
    a = atom(corpus, "가상10매", value="10", unit="매")
    with pytest.raises(ValueError, match="CONFLICTING"):
        generate_selection(
            corpus,
            (a, replace(a, fact=replace(a.fact, fact_id="other"))),
            a.record.applicable_models,
            Predicate("capacity", "eq", "10", "매", "fixture"),
            1,
        )


def test_same_fact_paraphrases_not_independent(corpus):
    t = task(corpus)
    c = build_rule(corpus, t, 1)
    other = build_rule(corpus, replace(t, request="가상 작업의 절차를 알려 주세요."), 2)
    assert c.independent_fact_id == other.independent_fact_id
    assert len(filter_bank((c, other))) == 1


def test_unverified_ancestor_blocks_order_generation(corpus):
    t = tree(corpus)
    t.nodes["root"] = replace(t.nodes["root"], source_verified=False)
    with pytest.raises(ValueError, match="unverified_structure"):
        generate_hierarchy(t, "spec", corpus.documents[0].applicable_models, 1, mode="order")


def test_same_heading_different_paths_are_disambiguated(corpus):
    t = tree(corpus)
    base = t.nodes["paper"]
    extra = StructureNode(
        "paper2", base.title, "root", 1, base.reference, base.applicable_models, True
    )
    t2 = DocumentStructure(corpus, (*t.nodes.values(), extra), printed_offsets=t.printed_offsets)
    c1 = generate_hierarchy(t2, "paper", base.applicable_models, 1)
    c2 = generate_hierarchy(t2, "paper2", base.applicable_models, 1)
    assert c1.question.question != c2.question.question
    assert c1.sidecar.expected_answer != c2.sidecar.expected_answer
    assert c1.difficulty == "중"
