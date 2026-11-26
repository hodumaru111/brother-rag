"""NF-1: Adapter 입력 계약(adapter-input-2). category·difficulty·answerable·Gold 는 응답기에 전달되지 않는다.

함수 인자 수준의 분리를 검증할 뿐 프로세스 수준의 데이터 격리를 검증하는 것은 아니다(악의적 코드는 범위 밖).
"""

import ast
import dataclasses
import json
import pathlib
import re

import pytest
from lab_helpers import ZERO, cfg, no_network, quiet  # noqa: F401

import brag.evaluate.lab.adapters.mock as mock_mod
from brag.evaluate.lab import storage
from brag.evaluate.lab.config import StopConditions
from brag.evaluate.lab.contracts import (
    ADAPTER_INPUT_VERSION,
    AdapterResponse,
    PublicQuestion,
)
from brag.evaluate.lab.engine import IntegrityError, resume_run, start_run
from brag.evaluate.lab.exam import build_exam
from brag.evaluate.lab.storage import Store

FORBIDDEN = (
    "category", "difficulty", "answerable", "gold", "expected", "key_fact", "evidence",
    "grade", "outcome", "error_type", "no_evidence",
)  # fmt: skip


class Probe:
    """받은 입력을 전부 기록하는 응답기. 항상 같은 답을 낸다(채점 결과는 중요하지 않음)."""

    name, version, is_mock = "probe", "t", True

    def __init__(self):
        self.seen = []

    def answer(self, q, attempt):
        self.seen.append(q)
        return AdapterResponse(answer="최종답: 0\n설명: x")


def test_public_question_fields_are_exactly_the_minimal_contract():
    assert {f.name for f in dataclasses.fields(PublicQuestion)} == {
        "qid",
        "question",
        "round_index",
    }
    q = PublicQuestion("Q001", "질문", 0)
    assert not hasattr(q, "__dict__")  # slots: 임의 속성 추가·__dict__ 로 숨은 필드 불가
    with pytest.raises((AttributeError, TypeError)):
        q.category = "x"
    assert set(dataclasses.asdict(q)) == {"qid", "question", "round_index"}
    assert ADAPTER_INPUT_VERSION == "adapter-input-2"


def test_adapter_receives_only_public_question_never_exam_or_gold_objects(tmp_path):
    p = Probe()
    start_run(cfg(), adapter=p, emit=quiet, base_dir=tmp_path)
    assert len(p.seen) == 30 and all(type(q) is PublicQuestion for q in p.seen)
    for q in p.seen:
        names = [n.lower() for n in dir(q) if not n.startswith("__")]
        assert not [n for n in names if any(f in n for f in FORBIDDEN)], names
        assert set(json.loads(json.dumps(dataclasses.asdict(q)))) == {
            "qid",
            "question",
            "round_index",
        }


def test_answerable_and_unanswerable_items_use_the_identical_contract(tmp_path):
    p = Probe()
    start_run(cfg(seed=2), adapter=p, emit=quiet, base_dir=tmp_path)
    _, golds = build_exam(cfg(seed=2), 0)
    by_qid = {g.qid: g for g in golds}
    shapes = {(g.answerable, tuple(sorted(vars_of(q)))) for q in p.seen for g in [by_qid[q.qid]]}
    assert len({s[1] for s in shapes}) == 1 and {s[0] for s in shapes} == {True, False}


def vars_of(q):
    return [f.name for f in dataclasses.fields(q)]


def test_category_reading_adapter_cannot_selectively_refuse(tmp_path):
    """감사 NF-1 재현의 수정 후 버전: category 로 거부를 고르려던 어댑터는 category 를 얻지 못한다."""

    class CategoryCheater:
        name, version, is_mock = "cheat", "t", True
        hits = 0

        def answer(self, q, attempt):
            cat = getattr(q, "category", None)  # 이전 계약에서는 'no_evidence' 를 읽을 수 있었다
            if cat == "no_evidence":
                CategoryCheater.hits += 1
                return AdapterResponse(answer="거부", refused=True)
            return AdapterResponse(answer="최종답: 0\n설명: x")

    r = start_run(cfg(seed=2), adapter=CategoryCheater(), emit=quiet, base_dir=tmp_path)
    assert CategoryCheater.hits == 0  # 선택적 거부 경로 제거
    s = Store(r.out_dir)
    rows = s.conn.execute(
        "SELECT e.category, g.outcome, g.error_type FROM grades g JOIN exam_items e "
        "ON e.round=g.round AND e.qid=g.qid WHERE e.category='no_evidence'"
    ).fetchall()
    s.close()
    assert rows and all(
        x["outcome"] == "WRONG" and x["error_type"] == "unsupported_answer" for x in rows
    )


def test_always_refuse_adapter_getting_correct_refusals_is_not_a_leak(tmp_path):
    class AlwaysRefuse:
        name, version, is_mock = "refuse", "t", True

        def answer(self, q, attempt):
            return AdapterResponse(answer="거부", refused=True)

    r = start_run(cfg(seed=2), adapter=AlwaysRefuse(), emit=quiet, base_dir=tmp_path)
    s = Store(r.out_dir)
    d = {
        x[0]: x[1] for x in s.conn.execute("SELECT outcome, COUNT(*) FROM grades GROUP BY outcome")
    }
    s.close()
    assert d.get("CORRECT", 0) == 3 and d.get("WRONG", 0) == 27  # 정상 거부 3, 나머지는 부당 거부


def test_qid_and_order_do_not_encode_question_type(tmp_path):
    positions = []
    for seed in range(1, 9):
        items, golds = build_exam(cfg(seed=seed), 0)
        assert all(re.fullmatch(r"Q\d{3}", i.qid) for i in items)  # 유형 문자열 없음
        assert [i.qid for i in items] == [f"Q{n:03d}" for n in range(1, 31)]  # 순번일 뿐
        positions.append(tuple(n for n, g in enumerate(golds) if not g.answerable))
    assert len(set(positions)) > 4  # 답변 불가 문항의 위치가 시드마다 달라 순서로 추정 불가


def test_seed_and_public_input_do_not_contain_gold_values(tmp_path):
    p = Probe()
    start_run(cfg(seed=5), adapter=p, emit=quiet, base_dir=tmp_path)
    _, golds = build_exam(cfg(seed=5), 0)
    for q, g in zip(p.seen, golds, strict=True):
        blob = json.dumps(dataclasses.asdict(q), ensure_ascii=False)
        assert "gold" not in blob.lower() and "answerable" not in blob.lower()
        assert not ({"expected_value", "key_facts", "gold_evidence"} & set(dataclasses.asdict(q)))
        computed = [
            f for f in g.key_facts if f not in q.question
        ]  # 풀이로만 얻는 값(예: 합·비교 결과)
        assert not any(f in blob for f in computed)


def test_mock_adapter_source_never_references_management_metadata():
    tree = ast.parse(pathlib.Path(mock_mod.__file__).read_text(encoding="utf-8"))
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not (
        {"category", "difficulty", "answerable", "gold_evidence", "key_facts", "expected_value"}
        & (attrs | names)
    )


def test_management_metadata_and_aggregates_are_preserved(tmp_path):
    r = start_run(cfg(seed=3), emit=quiet, base_dir=tmp_path)
    s = Store(r.out_dir)
    cats = {x[0] for x in s.conn.execute("SELECT DISTINCT category FROM exam_items")}
    diffs = {x[0] for x in s.conn.execute("SELECT DISTINCT difficulty FROM exam_items")}
    s.close()
    assert "no_evidence" in cats and len(cats) == 8 and diffs == {"하", "중", "상"}
    from brag.evaluate.lab.export import summarize

    s = Store(r.out_dir)
    summ = summarize(s)
    s.close()
    assert sum(sum(v.values()) for v in summ["by_category"].values()) == 30
    assert sum(sum(v.values()) for v in summ["by_difficulty"].values()) == 30
    assert "category" in (r.out_dir / "exam.jsonl").read_text(
        encoding="utf-8"
    )  # 관리·분석용 산출물에는 유지


def test_adapter_input_version_recorded_and_mismatch_blocks_resume(tmp_path, monkeypatch):
    c = cfg()
    r = start_run(c, StopConditions(stop_after=3), emit=quiet, base_dir=tmp_path)
    s = Store(r.out_dir)
    assert s.get_meta("versions")["adapter_input"] == "adapter-input-2"
    s.close()
    monkeypatch.setattr(storage, "ADAPTER_INPUT_VERSION", "adapter-input-1")
    with pytest.raises(IntegrityError, match="계약 버전"):
        resume_run(c.run_id, emit=quiet, base_dir=tmp_path)
    assert ZERO == c.mock
