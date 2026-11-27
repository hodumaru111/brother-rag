"""교차 문서 연결(cross_doc)·운영 래퍼 동작 테스트 — 가짜 검색기만 쓴다 (PDF·API 불필요)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from brag.schemas import RetrievalHit, Stage

from .relation_retrieval import (
    NEGATED_MANUAL,
    PROCEDURE,
    RelationalRetriever,
    RelationIndex,
)

M = "MFC-L2805DW"
BRO = "bro_laser_l2805:p0005:0230"


def chunk(cid, doc, page, models, text, ctype="text"):
    return SimpleNamespace(
        chunk_id=cid,
        document_id=doc,
        page_start=page,
        page_end=page,
        applicable_models=models,
        text=text,
        chunk_type=ctype,
    )


def hit(c, rank=1, score=0.5):
    return RetrievalHit(
        chunk_id=c.chunk_id,
        rank=rank,
        score=score,
        document_id=c.document_id,
        page_start=c.page_start,
        page_end=c.page_end,
        applicable_models=c.applicable_models,
    )


CHUNKS = [
    chunk(BRO, "bro_laser_l2805", 5, [M], "소음 수준 49 dB(A)", "table_row"),
    chunk("laser_ko:p0624:0001", "laser_ko", 624, [M], "소음 레벨 인쇄 49dB(A)"),
    chunk("laser_ko:p0559:0001", "laser_ko", 559, [M], "저소음 모드 설정 방법 소음"),
    chunk("laser_ko:p0559:0002", "laser_ko", 559, [M], "저소음 모드 소음 이어지는 조각"),
    chunk("qsg_laser_ko:p0003:0001", "qsg_laser_ko", 3, [M], "소음 주의 안내"),
    chunk("laser_ko:p0700:0001", "laser_ko", 700, ["HL-L2460DW"], "소음 다른 모델 49dB"),
    chunk("laser_ko:p0710:0001", "laser_ko", 710, [M], "용지 급지 방법"),  # 항목어(소음) 없음
]
BY_ID = {c.chunk_id: c for c in CHUNKS}


class FakeHybrid:
    def search(self, query, models, top_k):
        self.last_query = query
        order = [c for c in CHUNKS if c.chunk_id != BRO]
        return [hit(c, i + 1) for i, c in enumerate(order)][:top_k]


class FakeBase:
    def __init__(self):
        self.hybrid = FakeHybrid()

    def search_stages(self, query, models, top_k):
        b = hit(BY_ID[BRO])
        return {Stage.HYBRID: [b], Stage.RERANK: [b]}


@pytest.fixture
def retr(tmp_path):
    fact = {
        "model": M,
        "document_id": "bro_laser_l2805",
        "table_id": "t1",
        "attribute_normalized": "소음수준",
        "section": None,
        "measurement_mode": [],
        "source_chunk_ids": [BRO],
    }
    p = tmp_path / "facts.jsonl"
    p.write_text(json.dumps(fact, ensure_ascii=False) + "\n", encoding="utf-8")
    return RelationalRetriever(FakeBase(), RelationIndex(p, BY_ID), 6, "prepend", cross_doc=True)


def pages(hits):
    return [(h.document_id, h.page_start) for h in hits]


def test_procedure_regex_ignores_generic_endings():
    assert not PROCEDURE.search("MFC-L2805DW의 소음은 어떻게 되나요?")
    assert PROCEDURE.search("저소음 모드는 어떻게 설정하나요?")
    assert PROCEDURE.search("토너 교체 방법은?")


def test_negated_manual_detected():
    assert NEGATED_MANUAL.search("사용자 설명서가 아니라 브로슈어 기준으로")
    assert not NEGATED_MANUAL.search("브로슈어와 사용자 설명서에서 각각")


def test_spec_only_question_adds_no_manual_evidence(retr):
    assert retr.manual_links("MFC-L2805DW의 소음 수준은 몇 dB인가요?", [M]) == []


def test_both_sources_links_same_model_manual_distinct_pages(retr):
    q = "MFC-L2805DW 소음을 브로슈어와 사용자 설명서에서 확인하면?"
    links = retr.manual_links(q, [M])
    assert pages(links) == [("laser_ko", 624), ("laser_ko", 559)]  # 같은 쪽 조각 중복 없음
    assert "브로슈어" not in retr.base.hybrid.last_query  # 출처 지시어를 뺀 질문으로 설명서를 검색


def test_user_manual_question_excludes_qsg_and_other_models_and_other_topics(retr):
    q = "MFC-L2805DW 소음을 브로슈어와 사용자 설명서에서 확인하면?"
    docs = {h.document_id for h in retr.manual_links(q, [M])}
    assert "qsg_laser_ko" not in docs
    ids = {h.chunk_id for h in retr.manual_links(q, [M])}
    assert "laser_ko:p0700:0001" not in ids  # 다른 모델
    assert "laser_ko:p0710:0001" not in ids  # 항목어(소음) 없음


def test_procedure_cue_with_spec_cell_links(retr):
    links = retr.manual_links("MFC-L2805DW 소음 저감 모드는 어떻게 설정하나요?", [M])
    assert links and all(h.document_id == "laser_ko" for h in links)


def test_negated_manual_question_adds_nothing(retr):
    assert retr.manual_links("사용자 설명서가 아니라 브로슈어 기준 MFC-L2805DW 소음은?", [M]) == []


def test_no_brochure_cell_means_no_link(retr):
    # 사양 항목을 인식하지 못하는 질문 → 브로슈어 사양 칸이 없으므로 연결하지 않는다
    assert retr.manual_links("MFC-L2805DW 용지 걸림은 어떻게 해결하나요?", [M]) == []


def test_search_stages_keeps_pipeline_stage_set_and_base_hits(retr):
    q = "MFC-L2805DW 소음을 브로슈어와 사용자 설명서에서 확인하면?"
    stages = retr.search_stages(q, [M], 8)
    assert set(stages) == {Stage.HYBRID, Stage.RERANK}  # 파이프라인이 요구하는 단계 구성 유지
    final = stages[Stage.RERANK]
    assert final[0].chunk_id == BRO  # 주입 사실(prepend) 또는 기존 후보가 앞
    assert [h.rank for h in final] == list(range(1, len(final) + 1))
    assert {"laser_ko:p0624:0001", "laser_ko:p0559:0001"} <= {h.chunk_id for h in final}
    assert [h.chunk_id for h in stages[Stage.HYBRID]] == [BRO]  # 중간 단계는 그대로


def test_find_vector_index_walks_through_wrapper(retr):
    from brag.pipeline import find_vector_index

    retr.base.hybrid.chunks, retr.base.hybrid.vectors = {}, {}
    assert find_vector_index(retr) is retr.base.hybrid
