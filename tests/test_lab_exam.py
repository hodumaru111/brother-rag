import dataclasses

from lab_helpers import cfg, no_network  # noqa: F401

from brag.evaluate.lab.config import category_counts
from brag.evaluate.lab.contracts import CATEGORIES, Difficulty, Mode
from brag.evaluate.lab.exam import (
    build_exam,
    duplicate_questions,
    exam_jsonl,
    gold_jsonl,
    question_hash,
    sha256_text,
)


def test_same_seed_same_exam(tmp_path):
    a = build_exam(cfg(seed=5), 0)
    b = build_exam(cfg(seed=5), 0)
    assert a == b
    assert sha256_text(exam_jsonl({0: a[0]})) == sha256_text(exam_jsonl({0: b[0]}))


def test_different_seed_and_round_differ(tmp_path):
    base = build_exam(cfg(seed=5), 0)[0]
    assert build_exam(cfg(seed=6), 0)[0] != base
    assert build_exam(cfg(seed=5), 1)[0] != base


def test_reuse_exam_same_across_rounds(tmp_path):
    c = cfg(seed=5, reuse_exam=True)
    assert build_exam(c, 0) == build_exam(c, 2)


def test_ids_questions_unique_and_distribution(tmp_path):
    for n in (30, 45, 100):
        items, golds = build_exam(cfg(questions=n, mode=Mode.CUSTOM), 0)
        assert len({i.qid for i in items}) == n
        assert duplicate_questions(items) == []
        counts = {c_: sum(1 for i in items if i.category == c_) for c_ in CATEGORIES}
        assert counts == category_counts(n)
        assert all(i.norm_hash == question_hash(i.question) for i in items)
        assert sum(1 for g in golds if not g.answerable) == category_counts(n)["no_evidence"]


def test_difficulty_only(tmp_path):
    items, _ = build_exam(cfg(difficulty=Difficulty.HIGH), 0)
    assert {i.difficulty for i in items} == {"상"}


def test_gold_fields_not_in_public_exam(tmp_path):
    items, _ = build_exam(cfg(), 0)
    fields = {f.name for f in dataclasses.fields(items[0])}
    assert not fields & {"expected_value", "key_facts", "gold_evidence", "answerable"}
    text = exam_jsonl({0: items})
    assert "expected_value" not in text and "key_facts" not in text


def test_gold_hash_changes_on_edit(tmp_path):
    _, golds = build_exam(cfg(), 0)
    g2 = list(golds)
    g2[0] = dataclasses.replace(g2[0], expected_value="변조")
    assert sha256_text(gold_jsonl({0: golds})) != sha256_text(gold_jsonl({0: g2}))


def _passage_ids(question):
    import re

    return re.findall(r"\[(SYN-DOC-\d\d#p\d+(?:-fn)?)\]", question)


def test_evidence_not_marked_in_public_question():
    items, golds = build_exam(cfg(seed=3, difficulty=Difficulty.HIGH), 0)
    for it, g in zip(items, golds, strict=True):
        ids = _passage_ids(it.question)
        assert len(ids) == len(set(ids))  # passage 식별자는 질문 안에서 유일
        assert not ({"출처", "근거"} & set(it.question.replace(":", " ").split()))
        assert set(g.gold_evidence) <= set(ids)  # 정답 근거는 공개 passage 중 일부일 뿐
        if g.answerable and it.category in (
            "single_spec",
            "qsg",
            "model_compare",
            "multi_evidence",
        ):
            assert len(ids) > len(g.gold_evidence)  # 방해 passage 가 있어 근거 선택이 필요
        if not g.answerable:
            assert g.gold_evidence == ()


def test_public_passages_do_not_reveal_which_one_is_evidence():
    # 근거 passage 의 위치(첫 번째 여부)가 단서가 되지 않는다: 여러 문항에서 위치가 섞여 있음
    items, golds = build_exam(
        cfg(seed=11, difficulty=Difficulty.HIGH, questions=100, mode=Mode.FULL), 0
    )
    pos = {
        _passage_ids(i.question).index(g.gold_evidence[0])
        for i, g in zip(items, golds, strict=True)
        if g.gold_evidence and i.category == "single_spec"
    }
    assert len(pos) > 1


def test_gold_facts_are_built_by_generator_not_parsed_from_question():
    import inspect

    import brag.evaluate.lab.exam as exam_mod

    src = inspect.getsource(exam_mod)
    assert "adapters" not in src and "mock" not in src.lower().replace("mock 응답기", "")


def test_generator_versions_recorded(tmp_path):
    from brag.evaluate.lab.contracts import EXAM_GENERATOR_VERSION, GRADER_VERSION

    assert EXAM_GENERATOR_VERSION == "synthetic-2" and GRADER_VERSION == "grader-2"
