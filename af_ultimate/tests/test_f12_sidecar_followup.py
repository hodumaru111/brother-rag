"""Offline regression tests: F12 diagnostics and missing D0 target pages."""

from types import SimpleNamespace
from unittest.mock import patch

from af_ultimate.assembler import Assembler
from af_ultimate.safeio import publish_jsonl
from af_ultimate.sidecar_remap import remap


def _units(n):
    return [SimpleNamespace(id=f"synthetic:{i:04d}", is_atom=True) for i in range(n)]


def _f12(units, protected, category="howto"):
    asm = Assembler(None, {"F12"}, "lite")
    log = {}
    with patch.object(asm, "_protected", return_value=protected):
        result = asm._f12(units, [], "설정 방법 알려주세요", {"type": category, "models": []}, log)
    return result, log["dyn"]


def test_protected_overflow_is_reported_without_dropping_units():
    units = _units(10)
    result, dyn = _f12(units, units[1:])
    assert result == units
    assert dyn["selected"] == 10
    assert dyn["kmax"] == 8
    assert dyn["overflow"] == 2
    assert dyn["overflow_reason"] == "protected_evidence"


def test_low_confidence_overflow_is_reported_without_truncation():
    units = _units(11)
    result, dyn = _f12(units, [], category="general")
    assert result == units
    assert dyn["overflow"] == 3
    assert dyn["overflow_reason"] == "low_confidence_keep_all"


def test_no_overflow_when_at_target():
    units = _units(8)
    result, dyn = _f12(units, [], category="general")
    assert result == units
    assert dyn["overflow"] == 0
    assert dyn["overflow_reason"] is None


def test_confident_normal_selection_unchanged():
    units = _units(10)
    result, dyn = _f12(units, [units[2]])
    assert result == units[:5]
    assert dyn["overflow"] == 0
    assert dyn["overflow_reason"] is None


def _link(link_id, page):
    return {
        "link_id": link_id,
        "document_id": "synthetic",
        "source_page": 1,
        "target_page": page,
        "source_anchor": "source anchor",
        "target_anchor": "target body text",
        "target_span_chars": 16,
        "source_chunk_id": "synthetic:p0001:0001",
        "target_chunk_id": f"synthetic:p{page:04d}:0001",
    }


def test_missing_d0_target_is_reported_and_next_link_is_checked(tmp_path):
    missing, valid = _link("missing", 2), _link("valid", 3)
    d0 = {("synthetic", 3): {"text": "target body text"}}
    sub = {
        ("synthetic", 1): [{"chunk_id": "synthetic:p0001:0002", "text": "source anchor"}],
        ("synthetic", 3): [{"chunk_id": "synthetic:p0003:0002", "text": "target body text"}],
    }
    rows, errs = remap([missing, valid], d0, sub)
    assert len(rows) == 2
    assert any("missing: D0 target page missing" in error for error in errs)
    assert all("valid:" not in error for error in errs)
    assert rows[0]["target_chunk_ids"] == []
    assert rows[0]["target_chunk_id"] is None
    assert rows[1]["target_chunk_ids"] == ["synthetic:p0003:0002"]
    dst = tmp_path / "derived.jsonl"
    assert publish_jsonl(dst, rows, [lambda _: errs]) == errs
    assert not dst.exists()
    good_rows, good_errs = remap([valid], d0, sub)
    assert not good_errs
    assert publish_jsonl(dst, good_rows, [lambda _: good_errs]) == []
    assert dst.exists()
