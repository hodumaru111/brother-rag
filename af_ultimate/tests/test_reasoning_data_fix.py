"""Offline regression: source-scoped relations and sibling header inheritance."""

import copy
from types import SimpleNamespace

import pytest

from af_ultimate.relidx import complete_footnote_relations
from af_ultimate.tablefacts_af import repair_inherited_header


def fixtures():
    atom = {
        "level": "atomic",
        "source_refs": {"parent_chunk_id": "parent"},
        "fact_metadata": {"footnotes": [{"ref": "7"}]},
    }
    base = SimpleNamespace(
        chunk_id="atom",
        document_id="doc",
        page_start=12,
        text="Capacity 7 max 80 sheets",
        applicable_models=["MODEL-A"],
    )
    target = SimpleNamespace(
        chunk_id="body", document_id="doc", page_start=13, text="7 One sheet for large paper"
    )
    link = dict(
        status="VERIFIED",
        link_id="link",
        footnote_marker="7",
        source_chunk_id="parent",
        source_page=12,
        document_id="doc",
        source_anchor="Capacity 7 max 80 sheets",
        target_chunk_id="body",
        target_page=13,
        target_anchor="7 One sheet",
        footnote_models=["MODEL-A"],
    )
    return atom, {"atom": base, "body": target}, link


def test_relation_completed_and_existing_edges_preserved_idempotently():
    atom, ev, link = fixtures()
    old = [{"type": "derived_from", "from": "atom", "to": "parent"}]
    rows = complete_footnote_relations(old, {"atom": atom}, ev, {"link": link})
    assert old == rows[:1] and len(rows) == 2
    assert rows[1]["to"] == "body" and rows[1]["marker"] == "7"
    assert complete_footnote_relations(rows, {"atom": atom}, ev, {"link": link}) == rows


@pytest.mark.parametrize(
    "change",
    [
        "unverified",
        "missing_target",
        "wrong_page",
        "wrong_scope",
        "wrong_anchor",
        "wrong_marker",
        "wrong_parent",
        "missing_sidecar",
    ],
)
def test_relation_fail_closed(change):
    atom, ev, link = fixtures()
    if change == "unverified":
        link["status"] = "REVIEW_REQUIRED"
    if change == "missing_target":
        ev.pop("body")
    if change == "wrong_page":
        link["source_page"] = 99
    if change == "wrong_scope":
        link["footnote_models"] = ["MODEL-B"]
    if change == "wrong_anchor":
        link["source_anchor"] = "Other tray capacity"
    if change == "wrong_marker":
        link["footnote_marker"] = "9"
    if change == "wrong_parent":
        link["source_chunk_id"] = "other-parent"
    links = {} if change == "missing_sidecar" else {"link": link}
    assert complete_footnote_relations([], {"atom": atom}, ev, links) == []


def payload(child="Glass width"):
    text = "Dimensions\nSizeADF width\n" + child + "\n215.9mm"
    return {
        "level": "atomic",
        "evidence_text": text,
        "search_text": "model prefix\n" + text,
        "fact_metadata": {
            "table": "Dimensions",
            "item": "Size",
            "sub_labels": [{"text": child}],
            "value": "215.9mm",
            "models_effective": ["MODEL-A"],
        },
    }


def test_sibling_header_repair_changes_search_and_evidence_only():
    atom = payload()
    old = copy.deepcopy(atom)
    fixed = repair_inherited_header(atom)
    assert atom == old
    assert "SizeADF width" not in fixed["evidence_text"]
    assert "SizeADF width" not in fixed["search_text"]
    assert fixed["fact_metadata"] == old["fact_metadata"]
    assert "Glass width" in fixed["evidence_text"] and "215.9mm" in fixed["evidence_text"]
    assert repair_inherited_header(fixed) == fixed


def test_valid_merged_current_child_is_preserved():
    atom = payload("ADF width")
    assert repair_inherited_header(atom) == atom


def test_unwitnessed_or_unsynchronized_metadata_is_not_guessed():
    atom = payload()
    atom["fact_metadata"]["sub_labels"] = ["Other sibling"]
    assert repair_inherited_header(atom) == atom
    atom = payload()
    atom["search_text"] = "different payload"
    assert repair_inherited_header(atom) == atom


def test_evidence_digest_updates_and_stale_digest_fails_closed():
    import hashlib

    atom = payload()
    atom["text_sha256"] = hashlib.sha256(atom["evidence_text"].encode()).hexdigest()
    fixed = repair_inherited_header(atom)
    assert fixed["text_sha256"] == hashlib.sha256(fixed["evidence_text"].encode()).hexdigest()
    atom["text_sha256"] = "stale"
    assert repair_inherited_header(atom) == atom


def test_relation_rejects_mismatched_pdf_fingerprint():
    atom, ev, link = fixtures()
    link["evidence"] = {"pdf_sha256": "verified-pdf"}
    atom["source_refs"]["pdf_sha256"] = "different-pdf"
    assert complete_footnote_relations([], {"atom": atom}, ev, {"link": link}) == []


@pytest.mark.parametrize(
    "header,child", [("SizeADF width 1", "ADF width"), ("Size 1 2 Simplex 3 ?", "Simplex")]
)
def test_valid_child_footnote_markers_are_not_a_defect(header, child):
    atom = payload(child)
    old = atom["evidence_text"]
    atom["evidence_text"] = old.replace("SizeADF width", header)
    atom["search_text"] = "prefix\n" + atom["evidence_text"]
    assert repair_inherited_header(atom) == atom


def test_wrong_sibling_repair_preserves_parent_item_footnote_markers():
    atom = payload("Duplex")
    atom["evidence_text"] = atom["evidence_text"].replace("SizeADF width", "Size 1 2 Simplex 3 ?")
    atom["search_text"] = "prefix\n" + atom["evidence_text"]
    fixed = repair_inherited_header(atom)
    assert fixed["evidence_text"].splitlines()[1] == "Size 1 2"
    assert fixed["fact_metadata"] == atom["fact_metadata"]
