"""scripts/build_subchunks.py: 쪽 청크 -> 조각 청크 (#118 저토큰 구성 C)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from brag.schemas import Chunk

_spec = importlib.util.spec_from_file_location(
    "build_subchunks", Path(__file__).parents[1] / "scripts" / "build_subchunks.py"
)
bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bs)


def _page(text: str, path: str = "Home > 부록 > 사양") -> dict:
    return {
        "chunk_id": "laser_ko:p0622:0001",
        "document_id": "laser_ko",
        "document_type": "laser_manual",
        "applicable_models": ["HL-L2464DW"],
        "title": "온라인 사용자 설명서 (레이저)",
        "section": "사양",
        "section_path": path,
        "page_start": 622,
        "page_end": 622,
        "model_tag_source": "document",
        "source_url": "https://example.invalid/manual.pdf",
        "version": "test",
        "collected_at": "2026-11-25T00:00:00+09:00",
        "text": text,
    }


def test_short_page_is_kept_whole():
    p = _page("짧은 쪽\n두 줄")
    assert bs.subchunk(p, 400, 3) == [p]


def test_split_overlaps_and_full_path_header():
    lines = ["일반 사양"] + [f"항목 {i} 값 {i}" * 3 for i in range(60)]
    out = bs.subchunk(_page("\n".join(lines)), 400, 3)
    assert len(out) > 2
    assert [c["chunk_id"] for c in out][:2] == ["laser_ko:p0622:0001", "laser_ko:p0622:0002"]
    for c in out:
        Chunk(**c)  # 스키마 유효
        assert c["text"].startswith("§ 부록 > 사양 > 일반 사양")  # 절 경로 전체 + 사양표 제목
        assert c["page_start"] == 622 and c["applicable_models"] == ["HL-L2464DW"]
    a = out[0]["text"].split("\n")[1:]
    b = out[1]["text"].split("\n")[1:]
    assert a[-3:] == b[:3]  # 3줄 겹침
    body = [ln for c in out for ln in c["text"].split("\n")[1:]]
    assert set(body) == set(lines)  # 잃는 줄 없음


def test_tiny_tail_is_merged_into_previous():
    segs = bs.split(["가" * 200, "나" * 200, "다" * 10], 400, 1)
    assert len(segs) == 1 and segs[0][1][-1] == "다" * 10
