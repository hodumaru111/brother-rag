import pytest
from pydantic import ValidationError

from brag.schemas import Chunk, EvalItem

BASE = dict(
    chunk_id="laser_ko:p0012:0001",
    document_id="laser_ko",
    document_type="laser_manual",
    applicable_models=["MFC-L2805DW"],
    model_tag_source="section",
    title="t",
    page_start=12,
    page_end=12,
    source_url="https://example",
    version="v1",
    collected_at="2026-11-19T10:00:00+09:00",
    text="본문",
)


def test_chunk_ok():
    Chunk.model_validate(BASE)


def test_chunk_unknown_model():
    with pytest.raises(ValidationError):
        Chunk.model_validate({**BASE, "applicable_models": ["MFC-L9999DW"]})


def test_chunk_cross_family_model():
    # 레이저 문서에 잉크젯 모델이 태깅되면 실패해야 한다
    with pytest.raises(ValidationError):
        Chunk.model_validate({**BASE, "applicable_models": ["DCP-T830DW"]})


def test_eval_answerable_needs_evidence():
    with pytest.raises(ValidationError):
        EvalItem.model_validate(
            dict(
                qid="x",
                question="q",
                category="spec",
                target_models=["HL-L2464DW"],
                answerable=True,
                key_facts=["a"],
                source="team",
            )
        )


def test_eval_no_evidence_must_be_unanswerable():
    with pytest.raises(ValidationError):
        EvalItem.model_validate(
            dict(
                qid="x",
                question="q",
                category="no_evidence",
                answerable=True,
                source="team",
            )
        )
