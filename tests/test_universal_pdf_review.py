"""Page-local IDs must survive changes on an earlier page of the same document."""

import pytest
from test_universal_pdf import extract, make_pdf

from brag.ingest.universal.chunker import ChunkPolicy, chunk_document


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
