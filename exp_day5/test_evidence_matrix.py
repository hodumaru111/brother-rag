"""근거 매트릭스(AND/OR/NOT·최대/최소·커버리지)와 관계 검색 질의 해석 단위 테스트 (PDF 불필요)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from exp_day5.evidence_matrix import S, combine, coverage, extreme
from exp_day5.relation_retrieval import RelationalRetriever, RelationIndex

U, T, F, C = S.UNKNOWN, S.SUPPORTED, S.CONTRADICTED, S.CONFLICT


def test_and_rules():
    assert combine("AND", [T, T]) == T
    assert combine("AND", [T, F]) == F  # 확인된 미충족이 하나라도 있으면 미충족
    assert combine("AND", [T, U]) == U  # 미기재는 충족도 미충족도 아니다
    assert combine("AND", [U, F]) == F
    assert combine("AND", [T, C]) == C


def test_or_rules():
    assert combine("OR", [F, T]) == T
    assert combine("OR", [F, F]) == F
    assert combine("OR", [F, U]) == U  # 모두 미충족이 확인된 경우에만 미충족
    assert combine("OR", [U, C]) == C


def test_not_keeps_unknown():
    assert combine("NOT", [T]) == F and combine("NOT", [F]) == T
    assert combine("NOT", [U]) == U and combine("NOT", [C]) == C
    with pytest.raises(ValueError):
        combine("NOT", [T, F])
    assert combine("AND", []) == U


def test_extreme_keeps_ties_and_refuses_incomplete():
    best, complete = extreme({"A": 17.0, "B": 17.0, "C": 16.0}, "max")
    assert sorted(best) == ["A", "B"] and complete  # 동률 보존
    best, complete = extreme({"A": 17.0, "B": None}, "max")
    assert best == ["A"] and not complete  # 일부 미확인이면 전체 최댓값을 확정하지 않는다
    assert extreme({}, "min") == ([], False)


def test_coverage_reports_missing_cells():
    cells = {("A", "x"): ["c1", "c2"], ("B", "x"): ["c3"]}
    assert coverage(cells, ["c1", "zz"]) == (1, 2, [("B", "x")])
    assert coverage({}, ["c1"]) == (0, 0, [])


# ───────── 질의 해석 (합성 사실) ─────────
def _fact(model, label, mode=(), section=None, ids=("d:p0006:0201",)):
    return {"model": model, "table_id": "t", "attribute_normalized": label, "measurement_mode": list(mode),
            "section": section, "source_chunk_ids": list(ids)}  # fmt: skip


@pytest.fixture()
def index(tmp_path: Path):
    facts = [
        _fact(
            "DCP-T830DW", "인쇄속도", ["ESAT"], "컬러 인쇄 기능", ["d:p0007:0205", "d:p0006:0305"]
        ),
        _fact("DCP-T830DW", "인쇄속도", ["에코 모드"], "컬러 인쇄 기능", ["d:p0007:0206"]),
        _fact("DCP-T830DW", "메모리", [], "일반", ["d:p0007:0202"]),
        _fact("DCP-T830DW", "메모리전송/용지부족수신", [], "팩스 기능", ["d:p0007:0230"]),
    ]
    p = tmp_path / "facts.jsonl"
    p.write_text("\n".join(json.dumps(f, ensure_ascii=False) for f in facts), encoding="utf-8")
    return RelationIndex(p, {})


def test_parse_is_generic_and_mode_aware(index):
    attrs, modes = index.parse("DCP-T830DW의 ESAT 인쇄 속도는?")
    assert "print_speed" in attrs and modes == ["ESAT"]


def test_lookup_respects_mode_and_exact_label(index):
    ids = index.lookup("DCP-T830DW ESAT 인쇄 속도", ["DCP-T830DW"])
    assert (
        "d:p0007:0205" in ids and "d:p0007:0206" not in ids
    )  # 에코 모드 사실은 ESAT 질문에 주입하지 않는다
    ids = index.lookup("DCP-T830DW 메모리 용량", ["DCP-T830DW"])
    assert ids == ["d:p0007:0202"]  # '메모리' 가 '메모리 전송' 으로 번지지 않는다


def test_no_model_or_unknown_attribute_keeps_base(index):
    assert index.lookup("인쇄 속도가 가장 빠른 모델", []) == []  # 모델을 임의로 좁히지 않는다
    assert (
        index.lookup("DCP-T830DW 는 얼마인가요?", ["DCP-T830DW"]) == []
    )  # 항목 미인식 → 기존 경로


def test_retriever_passthrough_when_nothing_to_inject(index):
    class Base:
        def search(self, q, models, k):
            return ["base"]

    r = RelationalRetriever(Base(), index)
    assert r.search("아무 질문", [], 5) == ["base"]
