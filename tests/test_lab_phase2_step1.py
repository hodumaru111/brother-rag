"""Phase 2 boundary tests: synthetic facts are NOT Brother specifications."""

from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab.config import LabConfig
from brag.evaluate.lab.contracts import ExamItem
from brag.evaluate.lab.corpus import (
    DATASET_VERSION,
    DOCUMENT_IDS,
    DOCUMENT_TYPES,
    CorpusDocument,
    CorpusError,
    EvidenceReference,
    SourceCorpus,
    load_corpus,
)
from brag.evaluate.lab.exam import build_exam, exam_jsonl, gold_jsonl, sha256_text
from brag.evaluate.lab.offline_questions import SpecificationFact, generate_single_spec
from brag.evaluate.lab.providers import ResponseQuestion, SyntheticQuestionProvider
from brag.evaluate.lab.review import (
    KeyFact,
    Origin,
    Provenance,
    ReviewError,
    ReviewStatus,
)
from brag.models import TARGET_MODELS


@pytest.fixture
def corpus():
    docs = tuple(
        CorpusDocument(
            name,
            hashlib.sha256(name.encode()).hexdigest(),
            kind,
            tuple(m for m, k in TARGET_MODELS.items() if k == kind),
            3,
            "https://download.brother.com/fixture-not-a-real-pdf",
        )
        for name, kind in DOCUMENT_TYPES.items()
    )
    return SourceCorpus("synthetic-contract-fixture", DATASET_VERSION, "a" * 64, docs, True)


@pytest.fixture
def fact(corpus):
    doc = corpus.documents[0]
    return SpecificationFact(
        "가상 시험용 높이",
        "123.45",
        "가상mm",
        "가상 시험 조건",
        (doc.applicable_models[0],),
        ((EvidenceReference(doc.document_id, doc.document_sha256, 2),),),
        Provenance(Origin.SYNTHETIC, "local-fixture", "offline_rule", "fixture-1"),
    )


def test_fixture_identity_and_fingerprint(corpus):
    assert corpus.synthetic and len(corpus.documents) == 4
    assert len(corpus.fingerprint) == 64
    assert corpus.fingerprint == dataclasses.replace(corpus).fingerprint


@pytest.mark.parametrize(
    "changes",
    [
        {"dataset_version": "unknown"},
        {"manifest_sha256": ""},
        {"manifest_sha256": "not-sha"},
        {"documents": ()},
        {"synthetic": "yes"},
        {"chunks_sha256": "bad"},
        {"index_fingerprint": "bad"},
    ],
)
def test_bad_corpus(corpus, changes):
    with pytest.raises(CorpusError):
        dataclasses.replace(corpus, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"document_id": "forbidden"},
        {"pages": 0},
        {"pages": True},
        {"document_sha256": "bad"},
        {"source_url": ""},
        {"source_url": "https://evil.test/pdf"},
        {"source_url": "https://download.brother.com.evil.test/pdf"},
        {"source_url": "https://secret@download.brother.com/pdf"},
        {"applicable_models": ("OUTSIDE-123",)},
        {"applicable_models": ()},
        {"document_type": "invented"},
    ],
)
def test_bad_document(corpus, changes):
    bad = dataclasses.replace(corpus.documents[0], **changes)
    with pytest.raises(CorpusError):
        dataclasses.replace(corpus, documents=(bad, *corpus.documents[1:]))


def test_duplicate_and_cross_family(corpus):
    with pytest.raises(CorpusError):
        dataclasses.replace(corpus, documents=(corpus.documents[0],) * 4)
    doc = corpus.documents[0]
    other = next(d for d in corpus.documents if d.document_type != doc.document_type)
    with pytest.raises(CorpusError):
        dataclasses.replace(
            corpus,
            documents=(
                dataclasses.replace(doc, applicable_models=other.applicable_models),
                *corpus.documents[1:],
            ),
        )


@pytest.mark.parametrize("page", [0, -1, 4, True, 1.5])
def test_pdf_page_validation(corpus, fact, page):
    ref = dataclasses.replace(fact.support_options[0][0], page=page)
    with pytest.raises(CorpusError):
        ref.validate(corpus, fact.models)


def test_evidence_sha_and_scope(corpus, fact):
    ref = fact.support_options[0][0]
    with pytest.raises(CorpusError):
        dataclasses.replace(ref, document_sha256="b" * 64).validate(corpus, fact.models)
    with pytest.raises(CorpusError):
        ref.validate(corpus, ("OUTSIDE-123",))


def test_manifest_pinning_and_aliases(tmp_path, corpus):
    entries = []
    for internal, external in DOCUMENT_IDS.items():
        doc = corpus.document(external)
        entries.append(
            dict(
                document_id=internal,
                sha256=doc.document_sha256,
                document_type=doc.document_type,
                models=doc.applicable_models,
                pages=doc.pages,
                source_url=doc.source_url,
            )
        )
    path = tmp_path / "manifest.json"
    raw = json.dumps({"documents": entries}).encode()
    path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    real_metadata = load_corpus(path, trusted_manifest_sha256=sha, corpus_id="metadata-only")
    assert not real_metadata.synthetic  # metadata is not source-fact verification
    assert {d.document_id for d in real_metadata.documents} == set(DOCUMENT_TYPES)
    with pytest.raises(CorpusError):
        load_corpus(path, trusted_manifest_sha256="f" * 64, corpus_id="x")
    entries.append(entries[0])
    raw = json.dumps({"documents": entries}).encode()
    path.write_bytes(raw)
    with pytest.raises(CorpusError):
        load_corpus(path, trusted_manifest_sha256=hashlib.sha256(raw).hexdigest(), corpus_id="x")


@pytest.mark.parametrize("seed", [0, 7])
@pytest.mark.parametrize("reuse", [False, True])
def test_synthetic_provider_preserves_original(seed, reuse):
    cfg = LabConfig(run_id="provider-compat", seed=seed, reuse_exam=reuse)
    items, gold = build_exam(cfg, 1)
    bundle = SyntheticQuestionProvider().supply(cfg, 1)
    assert bundle.items == tuple(items) and bundle.gold == tuple(gold)
    assert bundle.exam_sha256 == sha256_text(exam_jsonl({1: items}))
    assert bundle.gold_sha256 == sha256_text(gold_jsonl({1: gold}))


def test_determinism_values_units_and_no_adapter_leak(corpus, fact):
    a = generate_single_spec(corpus, (fact,), requested=1, seed=10)
    b = generate_single_spec(corpus, (fact,), requested=1, seed=10)
    assert a == b and a.fingerprint == b.fingerprint
    item = a.candidates[0]
    assert item.value == "123.45" and item.unit == "가상mm"
    assert "가상 시험 조건" in item.sidecar.expected_answer
    assert item.sidecar.applicable_models == fact.models
    assert item.sidecar.key_facts[0].support_options == fact.support_options
    assert item.sidecar.status == ReviewStatus.DRAFT
    assert item.sidecar.provenance.generator_version == "offline-single-spec-1"
    assert "합성 fixture" in item.question.question
    assert set(dataclasses.asdict(item.question)) == {"qid", "question"}
    assert "123.45" not in item.question.question
    assert isinstance(item.question, ResponseQuestion)
    assert not isinstance(item.question, ExamItem)
    with pytest.raises(ReviewError, match="gold_not_approved"):
        a.response_inputs()


def test_dedup_shortfall_and_empty(corpus, fact):
    bundle = generate_single_spec(corpus, (fact, fact), requested=30, seed=1)
    assert len(bundle.candidates) == 1 and bundle.shortfall == 29
    empty = generate_single_spec(corpus, (), requested=3, seed=1)
    assert not empty.candidates and empty.shortfall == 3
    with pytest.raises(ReviewError):
        empty.response_inputs()


@pytest.mark.parametrize(
    "changes",
    [
        {"models": ("OUTSIDE-123",)},
        {"models": ()},
        {"value": ""},
        {"label": ""},
        {"support_options": ()},
    ],
)
def test_invalid_fact_is_not_invented(corpus, fact, changes):
    result = generate_single_spec(
        corpus, (dataclasses.replace(fact, **changes),), requested=1, seed=0
    )
    assert not result.candidates and result.issues


def test_actual_fact_requires_source_pin_and_question_stays_draft(corpus, fact):
    actual = dataclasses.replace(corpus, synthetic=False)
    real_fact = dataclasses.replace(
        fact,
        provenance=dataclasses.replace(
            fact.provenance,
            origin=Origin.PDF_SELF,
            source_id="reviewed-source-attestation",
        ),
    )
    blocked = generate_single_spec(actual, (real_fact,), requested=1, seed=0)
    assert not blocked.candidates and "source_fact_not_verified" in blocked.issues
    permitted = generate_single_spec(
        actual,
        (real_fact,),
        requested=1,
        seed=0,
        verified_source_fact_hashes=frozenset({real_fact.fingerprint}),
    )
    assert permitted.candidates[0].sidecar.status == ReviewStatus.DRAFT
    # This uses a simulated verification pin; it is NOT actual PDF verification.


@pytest.mark.parametrize("origin", ["official_hidden", "unknown", "pdf_self_generated"])
def test_unknown_or_untyped_provenance(corpus, fact, origin):
    bad = dataclasses.replace(fact, provenance=dataclasses.replace(fact.provenance, origin=origin))
    assert not generate_single_spec(corpus, (bad,), requested=1, seed=1).candidates


def test_typed_source_mismatch(corpus, fact):
    bad = dataclasses.replace(
        fact,
        provenance=dataclasses.replace(
            fact.provenance,
            origin=Origin.PDF_SELF,
        ),
    )
    assert not generate_single_spec(corpus, (bad,), requested=1, seed=1).candidates


def test_parent_and_holdout_rules():
    for origin in (Origin.PUBLIC_DEV, Origin.TEAM, Origin.REGRESSION, Origin.WEAKNESS):
        with pytest.raises(ReviewError):
            Provenance(origin, "known", "import", "1").validate(synthetic=False)
        with pytest.raises(ReviewError):
            Provenance(origin, "known", "import", "1", "parent", "held_out").validate(
                synthetic=False
            )


def test_and_or_evidence(corpus, fact):
    first = fact.support_options[0][0]
    second = dataclasses.replace(first, page=3)
    alternative = dataclasses.replace(first, page=1)
    key_fact = KeyFact("f", "condition", ((first, second), (alternative,)))
    key_fact.validate(corpus, fact.models)
    assert not key_fact.supported_by(frozenset({first}))
    assert key_fact.supported_by(frozenset({first, second}))
    assert key_fact.supported_by(frozenset({alternative}))
    for options in ((), ((),), ((first, first),)):
        with pytest.raises(ReviewError):
            KeyFact("f", "x", options).validate(corpus, fact.models)


def test_review_gate_history_and_content_tampering(corpus, fact):
    sidecar = generate_single_spec(corpus, (fact,), requested=1, seed=1).candidates[0].sidecar
    with pytest.raises(ReviewError):
        sidecar.transition(ReviewStatus.APPROVED, reason="skip")
    auto = sidecar.transition(ReviewStatus.AUTO_VALIDATED, reason="structure only")
    with pytest.raises(ReviewError):
        auto.require_approved(corpus)
    with pytest.raises(ReviewError):
        auto.transition(
            ReviewStatus.APPROVED,
            reason="no policy",
            reviewer="r",
            timestamp="2026-11-25T18:00:00+09:00",
        )
    with pytest.raises(ReviewError):
        auto.transition(
            ReviewStatus.APPROVED,
            reason="no timezone",
            reviewer="r",
            timestamp="2026-11-25T18:00:00",
            approved_reviewers=frozenset({"r"}),
        )
    approved = auto.transition(
        ReviewStatus.APPROVED,
        reason="test-only authority",
        reviewer="r",
        timestamp="2026-11-25T18:00:00+09:00",
        approved_reviewers=frozenset({"r"}),
    )
    approved.require_approved(corpus, frozenset({"r"}))
    assert len(approved.history) == 2 and sidecar.status == ReviewStatus.DRAFT
    with pytest.raises(ReviewError):
        approved.require_approved(corpus)  # no default approval authority
    with pytest.raises(ReviewError):
        dataclasses.replace(approved, expected_answer="tampered").require_approved(
            corpus,
            frozenset({"r"}),
        )
    with pytest.raises(ReviewError):
        dataclasses.replace(sidecar, status=ReviewStatus.APPROVED).require_approved(
            corpus,
            frozenset({"r"}),
        )


def test_rejected_terminal_and_question_binding(corpus, fact):
    bundle = generate_single_spec(corpus, (fact,), requested=1, seed=1)
    item = bundle.candidates[0]
    rejected = item.sidecar.transition(ReviewStatus.REJECTED, reason="rejected")
    with pytest.raises(ReviewError):
        rejected.transition(ReviewStatus.AUTO_VALIDATED, reason="resurrect")
    changed = dataclasses.replace(item, question=ResponseQuestion(item.question.qid, "changed"))
    with pytest.raises(ReviewError, match="question_changed"):
        dataclasses.replace(bundle, candidates=(changed,)).response_inputs()


@pytest.mark.parametrize("requested,seed", [(0, 0), (True, 1), (1, True)])
def test_invalid_request(corpus, requested, seed):
    with pytest.raises(ReviewError):
        generate_single_spec(corpus, (), requested=requested, seed=seed)


def test_candidate_order_independent_of_fact_input(corpus, fact):
    other = dataclasses.replace(fact, label="가상 두번째 항목", value="456")
    a = generate_single_spec(corpus, (fact, other), requested=2, seed=4)
    b = generate_single_spec(corpus, (other, fact), requested=2, seed=4)
    assert a == b
    assert {c.question.qid for c in a.candidates} == {"Q0001", "Q0002"}
    assert {c.sidecar.status for c in a.candidates} == {ReviewStatus.DRAFT}


def test_bad_sidecar_status_and_gold_missing(corpus, fact):
    sidecar = generate_single_spec(corpus, (fact,), requested=1, seed=1).candidates[0].sidecar
    for changes in ({"status": "APPROVED"}, {"key_facts": ()}, {"expected_answer": ""}):
        with pytest.raises(ValueError):
            dataclasses.replace(sidecar, **changes).validate(corpus)


def test_review_required_must_revalidate(corpus, fact):
    sidecar = generate_single_spec(corpus, (fact,), requested=1, seed=1).candidates[0].sidecar
    pending = sidecar.transition(ReviewStatus.REVIEW_REQUIRED, reason="manual evidence review")
    with pytest.raises(ReviewError):
        pending.transition(ReviewStatus.APPROVED, reason="skip structure")
    pending.transition(ReviewStatus.AUTO_VALIDATED, reason="revalidated").validate(corpus)


@pytest.mark.parametrize("payload", [{}, [], {"documents": [{}]}, {"documents": "bad"}])
def test_malformed_manifest_rejected(tmp_path, payload):
    p = tmp_path / "bad.json"
    raw = json.dumps(payload).encode()
    p.write_bytes(raw)
    with pytest.raises(CorpusError):
        load_corpus(p, trusted_manifest_sha256=hashlib.sha256(raw).hexdigest(), corpus_id="x")


def test_sidecar_rejects_mutable_fact_container(corpus, fact):
    item = generate_single_spec(corpus, (fact,), requested=1, seed=1).candidates[0]
    with pytest.raises(ReviewError):
        dataclasses.replace(item.sidecar, key_facts=list(item.sidecar.key_facts)).validate(corpus)
