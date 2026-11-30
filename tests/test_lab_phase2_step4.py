"""Synthetic contracts only; real document Gold is never approved here."""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter
from dataclasses import asdict, replace

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_phase2_step1 import corpus as make_corpus

from brag.evaluate.lab.candidate_import import import_drafts
from brag.evaluate.lab.candidate_validation import SourceVerification, validate_candidate
from brag.evaluate.lab.corpus import EvidenceReference, digest
from brag.evaluate.lab.offline_questions import SpecificationFact
from brag.evaluate.lab.review import Origin, Provenance, ReviewStatus
from brag.evaluate.lab.structured_questions import CuratedFact, fact_text, generate_structured


@pytest.fixture
def corpus():
    return make_corpus.__wrapped__()


def curated(
    corpus,
    *,
    model=None,
    label="가상 용량",
    value="150",
    unit="매",
    condition="80gsm 일반 용지",
    page=1,
    doc_index=0,
    basis="가상 동일 시험",
):
    d = corpus.documents[doc_index]
    model = model or d.applicable_models[0]
    refs = ((EvidenceReference(d.document_id, d.document_sha256, page),),)
    spec = SpecificationFact(
        label,
        value,
        unit,
        condition,
        (model,),
        refs,
        Provenance(Origin.SYNTHETIC, "test-public-fixture", "fixture", "1"),
    )
    r = SourceVerification(
        label,
        digest(fact_text(spec)),
        corpus.fingerprint,
        refs[0],
        (model,),
        value,
        unit,
        condition,
        "value",
        True,
        "synthetic_fixture",
        "not actual PDF",
        basis,
    )
    return CuratedFact(spec, r, basis)


def run(corpus, facts, category, requested=10, seed=1, **kw):
    return generate_structured(
        corpus, tuple(facts), category=category, requested=requested, seed=seed, **kw
    )


@pytest.fixture
def envelope():
    return {
        "schema_version": 1,
        "origin": "team_fixed",
        "items": [
            {
                "id": "own-1",
                "question": "DCP-T530DW의 메모리는?",
                "proposed_category": "single_spec",
                "models": ["DCP-T530DW"],
                "status": "DRAFT",
                "answerable": None,
                "gold": None,
            }
        ],
    }


def intake(tmp_path, v, **kw):
    p = tmp_path / "draft.json"
    p.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    return import_drafts(
        p,
        expected_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
        source_id="user-authored-test",
        **kw,
    )


def test_intake_preserves_id_order_and_blocks_execution(tmp_path, envelope):
    got = intake(tmp_path, envelope, expected_count=1)
    assert got[0].question.qid == "own-1" and got[0].gold is None
    assert got[0].status == "DRAFT"
    with pytest.raises(ValueError, match="not_executable"):
        got[0].response_input()


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "APPROVED"),
        ("gold", "invented"),
        ("answerable", False),
        ("proposed_category", "bad"),
        ("models", ["HP-X999"]),
        ("models", ["DCP-T530DW"] * 2),
        ("question", "DCP-T9999DW의 사양은?"),
    ],
)
def test_intake_rejects_invalid_fields(tmp_path, envelope, field, value):
    envelope["items"][0][field] = value
    with pytest.raises(ValueError):
        intake(tmp_path, envelope)


@pytest.mark.parametrize("change", ["duplicate_id", "duplicate_text", "count", "origin", "missing"])
def test_intake_rejects_envelope(tmp_path, envelope, change):
    if change.startswith("duplicate"):
        new = copy.deepcopy(envelope["items"][0])
        if change == "duplicate_id":
            new["question"] += " 별도 질문"
        else:
            new["id"] = "own-2"
        envelope["items"].append(new)
    elif change == "origin":
        envelope["origin"] = "official_hidden"
    elif change == "missing":
        del envelope["items"][0]["question"]
    with pytest.raises(ValueError):
        intake(tmp_path, envelope, expected_count=2 if change == "count" else None)


def test_sha_changed(tmp_path, envelope):
    p = tmp_path / "d.json"
    p.write_text(json.dumps(envelope))
    old = hashlib.sha256(p.read_bytes()).hexdigest()
    p.write_text("{}")
    with pytest.raises(ValueError, match="changed"):
        import_drafts(p, expected_sha256=old, source_id="self")


def test_supplied_format_mapping_100_is_synthetic_test_data(tmp_path):
    # Artificial questions, not a reconstruction or substitute for the user's file.
    cats = [
        "single_spec",
        "model_comparison",
        "howto",
        "table_footnote",
        "troubleshooting",
        "compound",
        "qsg",
        "no_evidence",
    ]
    counts = [10, 15, 5, 30, 5, 20, 5, 10]
    questions = []
    for c, n in zip(cats, counts, strict=True):
        for i in range(n):
            questions.append(
                dict(
                    candidate_id=f"{c}-{i}",
                    question=f"DCP-T530DW 합성 유형 {c} 항목 {i}",
                    proposed_category=c,
                    review_status="DRAFT",
                    answerable=None,
                    expected_answer=None,
                    evidence_references=[],
                    review_note="test only",
                )
            )
    obj = dict(
        format="unverified_question_candidate_pool_v1",
        pool_id="test-only",
        created_date="2026-11-25",
        profile_hint="structure",
        lesson_range=[7, 8, 9],
        provenance="self-authored fixture; not official hidden",
        notes_ko=[],
        questions=questions,
    )
    got = intake(tmp_path, obj, expected_count=100)
    assert Counter(x.proposed_category for x in got)["table_footnote_exception"] == 30
    assert Counter(x.proposed_category for x in got)["model_compare"] == 15
    assert len(got) == 100 and all(x.answerable is None for x in got)


@pytest.mark.parametrize(
    "category", ["model_compare", "table_footnote_exception", "multi_evidence"]
)
def test_generators_validate_draft_and_block_adapter(corpus, category):
    a = curated(corpus)
    b = (
        curated(corpus, model=corpus.documents[0].applicable_models[1], value="200")
        if category == "model_compare"
        else curated(corpus, label="가상 무게", unit="kg", value="8")
    )
    facts = (a,) if category == "table_footnote_exception" else (a, b)
    bundle = run(corpus, facts, category)
    assert len(bundle.candidates) == 1 and bundle.shortfall == 9
    c = bundle.candidates[0]
    assert c.sidecar.status == ReviewStatus.DRAFT
    result = validate_candidate(c, corpus, tuple(f.verification for f in facts))
    assert result.source_supported and result.structure_ok
    with pytest.raises(ValueError, match="not_approved"):
        bundle.response_inputs()


@pytest.mark.parametrize(
    "field,value",
    [("unit", "kg"), ("measurement_basis", "incomparable-test"), ("label", "other-property")],
)
def test_incomparable_units_basis_or_property_not_generated(corpus, field, value):
    a = curated(corpus)
    b = curated(corpus, model=corpus.documents[0].applicable_models[1])
    if field == "measurement_basis":
        b = replace(
            b,
            measurement_basis=value,
            verification=replace(b.verification, measurement_basis=value),
        )
    else:
        s = replace(b.specification, **{field: value})
        r = replace(
            b.verification,
            fact_text_sha256=digest(fact_text(s)),
            **({field: value} if field == "unit" else {}),
        )
        b = replace(b, specification=s, verification=r)
    assert not run(corpus, (a, b), "model_compare").candidates


def test_missing_and_support_or_wrong_scope_blocks(corpus):
    a = curated(corpus)
    ref = replace(a.specification.support_options[0][0], page=2)
    s = replace(a.specification, support_options=((*a.specification.support_options[0], ref),))
    assert not run(corpus, (replace(a, specification=s),), "table_footnote_exception").candidates
    bad = replace(
        a,
        verification=replace(
            a.verification, applicable_models=(corpus.documents[0].applicable_models[1],)
        ),
    )
    assert not run(corpus, (bad,), "table_footnote_exception").candidates


def test_condition_not_connected_and_wrong_value_block(corpus):
    a = curated(corpus)
    bad = replace(a, specification=replace(a.specification, condition="unverified condition"))
    assert not run(corpus, (bad,), "table_footnote_exception").candidates
    bad = replace(a, specification=replace(a.specification, value="999"))
    assert not run(corpus, (bad,), "table_footnote_exception").candidates


def test_no_condition_no_footnote_question(corpus):
    assert not run(corpus, (curated(corpus, condition=""),), "table_footnote_exception").candidates


def test_conflicting_facts_block(corpus):
    a = curated(corpus)
    b = curated(corpus, value="999")
    out = run(corpus, (a, b), "table_footnote_exception")
    assert not out.candidates and "conflicting_fact_values" in out.issues


def test_dedup_and_seed(corpus):
    facts = (curated(corpus), curated(corpus, label="다른 사양", value="2"))
    a = run(corpus, (*facts, facts[0]), "table_footnote_exception")
    b = run(corpus, facts, "table_footnote_exception")
    assert a.fingerprint == b.fingerprint and len(a.candidates) == 2
    assert not run(corpus, facts, "table_footnote_exception", existing=a.candidates).candidates


def test_cross_document_and_cross_page_fact_scope(corpus):
    a = curated(corpus)
    b = curated(corpus, label="다른 사양", page=2, doc_index=2, model=a.specification.models[0])
    out = run(corpus, (a, b), "multi_evidence")
    assert len(out.candidates) == 1
    assert validate_candidate(
        out.candidates[0], corpus, (a.verification, b.verification)
    ).source_supported


def test_cross_model_document_references_are_not_globalized(corpus):
    a = curated(corpus)
    b = curated(corpus, doc_index=1)
    out = run(corpus, (a, b), "model_compare")
    assert len(out.candidates) == 1
    assert validate_candidate(
        out.candidates[0], corpus, (a.verification, b.verification)
    ).source_supported


def test_tampered_generated_answer_and_missing_one_fact(corpus):
    a = curated(corpus)
    b = curated(corpus, label="다른 사양")
    c = run(corpus, (a, b), "multi_evidence").candidates[0]
    assert not validate_candidate(c, corpus, (a.verification,)).source_supported
    c = replace(c, value="invented")
    assert not validate_candidate(c, corpus, (a.verification, b.verification)).structure_ok


def test_actual_source_requires_explicit_fact_pin(corpus):
    official = replace(corpus, synthetic=False)
    f = curated(corpus)
    s = replace(
        f.specification, provenance=Provenance(Origin.PDF_SELF, "test-not-real-pdf", "rule", "1")
    )
    f = replace(
        f,
        specification=s,
        verification=replace(
            f.verification, synthetic=False, corpus_fingerprint=official.fingerprint
        ),
    )
    assert not run(official, (f,), "table_footnote_exception").candidates
    assert (
        len(
            run(
                official,
                (f,),
                "table_footnote_exception",
                verified_source_fact_hashes=frozenset({f.fingerprint}),
            ).candidates
        )
        == 1
    )


def test_negative_without_explicit_scope_not_generated(corpus):
    a = curated(corpus, value="미지원", unit="")
    assert not run(corpus, (a,), "table_footnote_exception").candidates


def test_or_alternative_can_supply_fact(corpus):
    a = curated(corpus)
    old = a.specification.support_options[0]
    alternative = (replace(old[0], page=2),)
    a = replace(a, specification=replace(a.specification, support_options=(old, alternative)))
    assert run(corpus, (a,), "table_footnote_exception").candidates


@pytest.mark.parametrize("value", ["NaN", "163–60", "-1", "1e999"])
def test_invalid_numeric_record_is_not_a_verified_fact(corpus, value):
    f = curated(corpus, value=value)
    assert not run(corpus, (f,), "table_footnote_exception").candidates


def test_preview_reports_supported_generators_without_claiming_approval(corpus, tmp_path):
    from test_lab_exam_profiles import CONFIG

    from brag.evaluate.lab.exam_profiles import load_profile_registry, preview_profile

    p = tmp_path / "profiles.yaml"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    reg = load_profile_registry(p)
    from brag.evaluate.lab.contracts import Difficulty

    for profile in ("balanced", "structure"):
        result = preview_profile(
            reg,
            reg.select(profile),
            difficulty=Difficulty.MIXED,
            corpus=corpus,
            candidates=(),
            source_records=(),
        )
        assert result["generator_status"]["model_compare"] == "IMPLEMENTED"
        assert result["generator_status"]["table_footnote_exception"] == "IMPLEMENTED"
        assert result["generator_status"]["multi_evidence"] == "IMPLEMENTED"
        assert result["generator_status"]["qsg"] == "IMPLEMENTED"
        assert result["gold_approved"] == 0 and not result["profile_can_construct"]


@pytest.mark.parametrize("word", ["미지원", "No", "아니오"])
def test_negative_support_comparison_requires_explicit_source_scope(corpus, word):
    a = curated(corpus, label="가상 지원 기능", value="지원", unit="", condition="")
    b = curated(
        corpus,
        model=corpus.documents[0].applicable_models[1],
        label="가상 지원 기능",
        value=word,
        unit="",
        condition="",
    )
    assert not run(corpus, (a, b), "model_compare").candidates
    b = replace(
        b,
        explicit_negative_scope=True,
        verification=replace(b.verification, explicit_negative_scope=True),
    )
    out = run(corpus, (a, b), "model_compare")
    assert len(out.candidates) == 1
    assert validate_candidate(
        out.candidates[0], corpus, (a.verification, b.verification)
    ).source_supported


def test_legacy_source_scope_default_preserves_pinned_fact_identity(corpus):
    f = curated(corpus)
    old = asdict(f)
    old["verification"].pop("explicit_negative_scope")
    assert f.fingerprint == digest(old)
    changed = replace(
        f,
        explicit_negative_scope=True,
        verification=replace(f.verification, explicit_negative_scope=True),
    )
    assert changed.fingerprint != f.fingerprint


def test_fact_scopes_do_not_allow_unsubstantiated_global_model(corpus):
    a = curated(corpus)
    b = curated(corpus, label="다른 가상 사양")
    c = run(corpus, (a, b), "multi_evidence").candidates[0]
    unrelated = corpus.documents[1].applicable_models[0]
    forged = replace(
        c, sidecar=replace(c.sidecar, applicable_models=(*c.sidecar.applicable_models, unrelated))
    )
    assert not validate_candidate(forged, corpus, (a.verification, b.verification)).structure_ok
