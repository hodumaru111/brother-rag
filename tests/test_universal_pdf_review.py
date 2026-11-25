"""Page-local IDs must survive changes on an earlier page of the same document."""

import pytest
from test_universal_pdf import Flaky, extract, factories, make_pdf

from brag.ingest.universal.chunker import ChunkPolicy, chunk_document
from brag.ingest.universal.parsers.pdf import TableData
from brag.ingest.universal.pdf_pipeline import _table_block
from brag.ingest.universal.pipeline import PipelineConfig, process_paths


@pytest.mark.parametrize("strategy", ["page", "section", "table_row", "parent_child"])
def test_later_page_ids_are_independent_of_earlier_splits(strategy):
    outputs = []
    for first in ["short", "\n".join(["word " * 7] * 10)]:
        parsed, _ = extract(make_pdf([first, "Unchanged second page."]))
        chunks = chunk_document(
            "fixed-document",
            parsed.parsed,
            ChunkPolicy(pdf_strategy=strategy, target_chars=80, max_chars=100, overlap_chars=10),
        )
        assert len(chunks) == len({c.chunk_uid for c in chunks})
        outputs.append(
            [(c.chunk_uid, c.text, c.parent_uid) for c in chunks if c.locators[0].page_start == 2]
        )
    assert outputs[0] == outputs[1]
    assert outputs[0][0][0].endswith(":0001")


@pytest.mark.parametrize("value", ["231 mm", "12 kg", "80매", "30 ppm", "1200 × 2400 dpi"])
def test_pdf_header_evidence_accepts_numeric_units_without_changing_rows(value):
    rows = [["Model", "Value"], ["Alpha", value], ["Beta", value]]
    block = _table_block(TableData((0, 0, 100, 100), rows, "test"), 1, 0, (), "OK", None)
    assert block.attrs["header"] == "Model | Value"
    assert value in block.text and block.text.startswith("Model | Value")


def test_model_paper_codes_are_not_numeric_evidence():
    rows = [["Model", "Paper"], ["Alpha", "A4"], ["Beta", "A4"]]
    block = _table_block(TableData((0, 0, 100, 100), rows, "test"), 1, 0, (), "OK", None)
    assert block.attrs["header"] is None


def test_default_pipeline_is_page_with_table_detection_off(tmp_path):
    cfg = PipelineConfig()
    assert cfg.policy.pdf_strategy == "page" and cfg.pdf.detect_tables is False
    path = tmp_path / "test.pdf"
    path.write_bytes(make_pdf(["First page.", "Second page."]))
    result = process_paths([path], cfg, tmp_path / "out")
    doc = result.results[0]
    assert doc.document.pdf["tables_enabled"] is False
    assert [c.chunk_uid.rsplit(":", 1)[1] for c in doc.chunks] == ["0001", "0001"]


def test_parent_child_keeps_heading_and_body_on_their_actual_pages():
    parsed, _ = extract(
        make_pdf(
            [{"blocks": [("p", "First body."), ("h", "Next section")]}, "Second body."],
            [[1, "Next section", 1]],
        )
    )
    chunks = chunk_document("fixed", parsed.parsed, ChunkPolicy(pdf_strategy="parent_child"))
    parents = {c.chunk_uid: c for c in chunks if c.role == "parent"}
    for child in (c for c in chunks if c.role == "child"):
        loc, parent = child.locators[0], parents[child.parent_uid].locators[0]
        assert loc.page_start == loc.page_end == parent.page_start == parent.page_end
    assert any("Next section" in c.text and c.locators[0].page_start == 1 for c in chunks)


def test_table_fallback_does_not_replace_a_good_primary_body():
    class DifferentPrimary(Flaky):
        def extract_page(self, index):
            page = super().extract_page(index)
            page.text += "\nPRIMARY ONLY"
            page.table_error = True
            return page

    data = make_pdf(["Readable primary body."])
    original = DifferentPrimary(data)
    expected = original.extract_page(0).text
    original.close()
    ex, _ = extract(data, factories=(DifferentPrimary, factories()[1]))
    assert ex.pages[0].extract.text == expected
    assert ex.pages[0].status == "DEGRADED"


def test_pdfplumber_releases_page_cache_on_exception():
    from types import SimpleNamespace

    from brag.ingest.universal.parsers.pdf import PdfPlumberExtractor

    class Page:
        closed = False

        def close(self):
            self.closed = True

        def extract_text(self):
            raise RuntimeError("synthetic extraction failure")

    page = Page()
    extractor = object.__new__(PdfPlumberExtractor)
    extractor._pdf = SimpleNamespace(pages=[page])
    with pytest.raises(RuntimeError):
        extractor.extract_page(0)
    assert page.closed


def test_bench_cli_table_override_selected_strategy_lf_and_proxy_limits(tmp_path, capsys):
    import json

    from brag.ingest.universal import bench

    output = tmp_path / "benchmark.json"
    assert (
        bench.main(["--synthetic", "--no-pdf-tables", "--strategy", "page", "--json", str(output)])
        == 0
    )
    raw = output.read_bytes()
    assert b"\r" not in raw
    row = json.loads(raw)["synthetic"]["page"]
    assert row["table_detection"] is False
    assert row["proxy_effective_k"] <= row["proxy_candidate_count"]
    assert row["proxy_is_actual_retrieval"] is False
    assert row["est_tokens_total"]["measured"] is False
    assert row["extraction_seconds"] >= 0 and row["validation_seconds"] >= 0


def test_changed_pdf_bytes_change_content_document_identity():
    import hashlib

    from brag.ingest.universal.metadata import make_doc_id

    first = make_pdf(["First content."])
    second = make_pdf(["Changed content."])
    assert make_doc_id(hashlib.sha256(first).hexdigest(), "same.pdf") != make_doc_id(
        hashlib.sha256(second).hexdigest(), "same.pdf"
    )


def test_bench_does_not_combine_values_from_different_table_rows():
    from brag.ingest.universal import bench

    ex, _ = extract(make_pdf(["M500 45\n175 other row"]))
    chunk = chunk_document("d", ex.parsed, ChunkPolicy(pdf_strategy="page"))[0]
    assert not bench._contains_fact(
        chunk, "M500 | 45 | 175", [(1, "M500 | 45"), (1, "175 | other row")]
    )
    assert not bench._contains_fact(chunk, "M500 | 45 | 175", [])
    assert bench._contains_fact(chunk, "M500 | 45 | 175", [(1, "M500 | 45 | 175")])
