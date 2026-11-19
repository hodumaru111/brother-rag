from brag.retrieve.base import rrf
from brag.schemas import RetrievalHit


def h(cid, rank):
    return RetrievalHit(
        chunk_id=cid,
        rank=rank,
        score=0,
        document_id="d",
        page_start=1,
        page_end=1,
        applicable_models=["HL-L2464DW"],
    )


def test_rrf_dedup_and_order():
    out = rrf([[h("a", 1), h("b", 2)], [h("b", 1), h("c", 2)]])
    assert [x.chunk_id for x in out] == ["b", "a", "c"]
    assert [x.rank for x in out] == [1, 2, 3]
