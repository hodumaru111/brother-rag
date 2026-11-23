"""검색 전용 비교 도구(brag.retrieve.tune) 집계 회귀 테스트 (#58 C 리뷰 재현 사례)."""

import json
from datetime import datetime

import pytest

from brag.config import load_config
from brag.evaluate.metrics import is_hit
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.tune import interleave, load_items, service_variant
from brag.schemas import Chunk, EvalItem, RetrievalHit


def hit(chunk_id: str, rank: int, score: float = 1.0, page: int = 1) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=chunk_id,
        rank=rank,
        score=score,
        document_id="laser_ko",
        page_start=page,
        page_end=page,
        applicable_models=["HL-L2464DW"],
    )


def test_interleave_keeps_remaining_candidates_when_one_side_is_empty():
    vector = [hit("v1", 1), hit("v2", 2)]

    assert [h.chunk_id for h in interleave([], vector, 5)] == ["v1", "v2"]
    assert [h.chunk_id for h in interleave(vector, [], 5)] == ["v1", "v2"]


def test_interleave_continues_after_shorter_side_and_dedups():
    vector = [hit("a", 1), hit("b", 2), hit("c", 3)]
    bm25 = [hit("b", 1)]

    out = interleave(bm25, vector, 5)

    assert [h.chunk_id for h in out] == ["b", "a", "c"]
    assert [h.rank for h in out] == [1, 2, 3]
    assert len(interleave(bm25, vector, 2)) == 2


def _item(qid: str) -> dict:
    return {
        "qid": qid,
        "question": "HL-L2464DW 질문",
        "category": "spec",
        "target_models": ["HL-L2464DW"],
        "answerable": True,
        "gold_answer": "답",
        "key_facts": ["답"],
        "gold_evidence": [{"document_id": "laser_ko", "page": 1}],
        "source": "team",
        "author": "B",
    }


def _write(path, rows):
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return path


def test_load_items_rejects_duplicate_qid_across_files(tmp_path):
    first = _write(tmp_path / "a.jsonl", [_item("Q-1")])
    second = _write(tmp_path / "b.jsonl", [_item("Q-1"), _item("Q-2")])

    with pytest.raises(SystemExit, match="Q-1") as exc:
        load_items([first, second])
    assert "a.jsonl" in str(exc.value) and "b.jsonl" in str(exc.value)
    assert "질문" not in str(exc.value)  # 질문 원문은 출력하지 않는다


def test_load_items_keeps_distinct_qids(tmp_path):
    first = _write(tmp_path / "a.jsonl", [_item("Q-1")])
    second = _write(tmp_path / "b.jsonl", [_item("Q-2")])

    assert [it.qid for it in load_items([first, second])] == ["Q-1", "Q-2"]


def _rcfg(path: str, **sizes: int) -> dict:
    rcfg = load_config(path)["retrieval"]
    for stage, k in sizes.items():
        rcfg[stage]["top_k"] = k
    return rcfg


def test_service_variant_uses_configured_candidate_counts():
    # v1+b1 설정: 정답(gold)이 각 검색기 2위라 실제 서비스는 후보로 받지 못한다
    item = EvalItem.model_validate(_item("Q-1"))
    vector = [hit("v-other", 1, 0.9, page=9), hit("gold", 2, 0.8, page=1)]
    bm25 = [hit("b-other", 1, 9.0, page=8), hit("gold", 2, 8.0, page=1)]

    _, fn, need = service_variant(_rcfg("configs/experiments/B_hybrid.yaml", vector=1, bm25=1))
    fused = fn("", vector, bm25)

    assert need == 1
    assert "gold" not in [h.chunk_id for h in fused]
    assert not is_hit(fused, item, 5)


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("configs/experiments/B_hybrid.yaml", "rrf"),
        ("configs/experiments/B_hybrid_minmax.yaml", "minmax"),
    ],
)
def test_service_variant_matches_hybrid_retriever_fuse(path, method):
    from brag.retrieve.hybrid import HybridRetriever, hybrid_settings

    rcfg = load_config(path)["retrieval"]
    name, fn, _ = service_variant(rcfg)
    vector = [hit(f"v{i}", i, 1.0 - i / 100, page=i) for i in range(1, 31)]
    bm25 = [hit(f"b{i}", i, 30.0 - i, page=100 + i) for i in range(1, 31)]
    expected = HybridRetriever(None, None, **hybrid_settings(rcfg)).fuse(
        vector[:20], bm25[:20], int(rcfg["hybrid"]["top_k"])
    )

    assert name.startswith(method)
    assert [h.chunk_id for h in fn("", vector, bm25)] == [h.chunk_id for h in expected]


def test_service_variant_rerank_uses_same_candidates_and_order_as_service():
    from brag.retrieve.hybrid import HybridRetriever, hybrid_settings
    from brag.retrieve.rerank import RuleReranker

    rcfg = load_config("configs/experiments/B_hybrid_minmax_rerank.yaml")["retrieval"]

    def chunk(page: int, text: str) -> Chunk:
        return Chunk(
            chunk_id=f"laser_ko:p{page:04d}:0001",
            document_id="laser_ko",
            document_type="laser_manual",
            applicable_models=["HL-L2464DW"],
            model_tag_source="document",
            title="사양",
            section="사양",
            page_start=page,
            page_end=page,
            source_url="https://example.invalid/manual.pdf",
            version="test",
            collected_at=datetime(2026, 11, 23),
            text=text,
        )

    chunks = [chunk(1, "보관 온도계 부품"), chunk(2, "보관 온도는 0도부터")]
    bm25 = BM25Retriever(chunks, kiwi_multi_dict=False)
    name, fn, need = service_variant(rcfg, bm25=bm25)
    vector = [hit(chunks[0].chunk_id, 1, 0.7), hit(chunks[1].chunk_id, 2, 0.5)]
    lexical = [hit(chunks[0].chunk_id, 1, 10.0), hit(chunks[1].chunk_id, 2, 8.0)]
    settings = rcfg["rerank"]
    hybrid = HybridRetriever(None, bm25, **hybrid_settings(rcfg))
    expected = RuleReranker(
        hybrid,
        chunks,
        candidate_k=settings["candidate_k"],
        phrase_bonus=settings["phrase_bonus"],
        section_bonus=settings["section_bonus"],
        quantity_bonus=settings["quantity_bonus"],
    ).rerank(
        "보관 온도는 얼마입니까?",
        hybrid.fuse(vector, lexical, settings["candidate_k"]),
        settings["top_n"],
    )

    assert "rule rerank" in name
    assert need == max(rcfg["vector"]["top_k"], rcfg["bm25"]["top_k"])
    assert fn("보관 온도는 얼마입니까?", vector, lexical) == expected
