"""ChunkStore 테스트 (가짜 청크, PDF·실데이터 없음)."""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from brag.generate.store import ChunkStore
from brag.schemas import Chunk

SECRET_TEXT = "본문은-오류-메시지에-나오면-안-됨"


def _chunk(cid: str, text: str = "피크 약 920 W") -> Chunk:
    doc, page, _ = cid.split(":")
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="laser_manual",
        applicable_models=["MFC-L2805DW"],
        model_tag_source="document",
        title="소비 전력",
        page_start=int(page[1:]),
        page_end=int(page[1:]),
        source_url="",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text=text,
    )


A = _chunk("laser_ko:p0622:0001")
B = _chunk("laser_ko:p0621:0003", "전원 코드를 연결한다.")


def _write_jsonl(path, rows) -> None:
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def test_get_len_contains():
    store = ChunkStore([A, B])
    assert len(store) == 2
    assert store.get(A.chunk_id) == A
    assert store.get("laser_ko:p9999:0001") is None
    assert B.chunk_id in store and "nope" not in store


def test_empty_store():
    assert len(ChunkStore([])) == 0


def test_duplicate_chunk_id_fails():
    with pytest.raises(ValueError, match="중복 chunk_id: laser_ko:p0622:0001"):
        ChunkStore([A, _chunk(A.chunk_id, "다른 본문")])


def test_from_jsonl_round_trip(tmp_path):
    p = tmp_path / "chunks.jsonl"
    _write_jsonl(p, [A.model_dump_json(), "", B.model_dump_json()])  # 빈 줄은 건너뜀
    store = ChunkStore.from_jsonl(p)
    assert len(store) == 2 and store.get(B.chunk_id) == B


def test_from_jsonl_invalid_record_names_position_without_text(tmp_path):
    bad = json.loads(A.model_dump_json())
    bad["chunk_id"] = "laser_ko:p0001:0001"
    bad["applicable_models"] = []  # 스키마 위반 (min_length=1)
    bad["text"] = SECRET_TEXT
    p = tmp_path / "chunks.jsonl"
    _write_jsonl(p, [A.model_dump_json(), json.dumps(bad, ensure_ascii=False)])
    with pytest.raises(ValueError) as ei:
        ChunkStore.from_jsonl(p)
    msg = str(ei.value)
    assert "2번째" in msg and "applicable_models" in msg
    assert SECRET_TEXT not in msg
    # 본문(input_value)이 담긴 원래 예외를 cause·context 어디에도 연결하지 않음
    assert ei.value.__cause__ is None and ei.value.__context__ is None


@pytest.mark.parametrize(
    ("cid", "doc", "page", "match"),
    [
        ("laser_ko-622-1", "laser_ko", 622, "형식 오류"),
        ("laser_ko:p622:0001", "laser_ko", 622, "형식 오류"),  # 페이지 4자리 아님
        ("laser_ko:p0622:0001", "inkjet_ko", 622, "불일치"),
        ("laser_ko:p0622:0001", "laser_ko", 621, "불일치"),
    ],
)
def test_chunk_id_must_match_document_and_page(cid, doc, page, match):
    c = A.model_copy(update={"chunk_id": cid, "document_id": doc, "page_start": page})
    with pytest.raises(ValueError, match=match):
        ChunkStore([c])


def test_from_jsonl_duplicate_fails(tmp_path):
    p = tmp_path / "chunks.jsonl"
    _write_jsonl(p, [A.model_dump_json(), A.model_dump_json()])
    with pytest.raises(ValueError, match="중복"):
        ChunkStore.from_jsonl(p)


def test_missing_file_fails(tmp_path):
    with pytest.raises(FileNotFoundError):
        ChunkStore.from_jsonl(tmp_path / "none.jsonl")


def test_get_is_server_chunk_lookup():
    """서버(app/convert.py)의 ChunkLookup 자리에 store.get 을 그대로 넘길 수 있다."""
    from brag.app.convert import ChunkLookup

    lookup: ChunkLookup = ChunkStore([A]).get
    assert lookup(A.chunk_id) == A
