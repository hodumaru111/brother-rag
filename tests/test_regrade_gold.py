"""정정 Gold 재채점(exp_day5.regrade_gold): 바뀐 문항만 새 Gold 로, 나머지는 기존 채점 재사용 — API 호출 없는 fixture 시험."""

from exp_day5.regrade_gold import SplitGrader, _rkey, changed_qids


class FakeBase:
    def __init__(self):
        self.seen = []

    def grade_run(self, items, recs):
        self.seen += list(items)
        return {q: 0.5 for q in items if q in recs}


class FakeRegrade:
    def __init__(self):
        self.cache = {}
        self.cost = 0.0
        self.calls = 0

    def _grade_one(self, item, answer):
        import exp_day5.llm_grade as lg

        self.calls += 1
        rec = {"key": lg._key("", ""), "scores": [1.0, 0.5], "answer_score": 0.75}
        self.cache[lg._key("", "")] = rec
        return rec


OLD = {
    "A": {"qid": "A", "question": "q1", "answerable": True, "key_facts": ["x"], "gold_answer": "g"},
    "B": {"qid": "B", "question": "q2", "answerable": False, "key_facts": [], "gold_answer": None},
}
NEW = {
    "A": dict(OLD["A"]),
    "B": {
        "qid": "B",
        "question": "q2",
        "answerable": True,
        "key_facts": ["a", "b"],
        "gold_answer": "ga",
        "gold_evidence": [{"document_id": "d", "page": 3}],
    },
}
RECS = {
    "A": {"status": "answered", "answer": "ans a"},
    "B": {"status": "answered", "answer": "ans b"},
}


def test_changed_qids_only_scoring_fields():
    assert changed_qids(OLD, NEW) == ["B"]
    same = {**OLD, "A": {**OLD["A"], "note": "메모만 변경"}}
    assert changed_qids(OLD, same) == []


def test_unchanged_reuse_base_and_changed_use_regrade():
    base, reg = FakeBase(), FakeRegrade()
    g = SplitGrader(base, reg, {"B"})
    out = g.grade_run(NEW, RECS)
    assert base.seen == ["A"] and out["A"] == 0.5  # 기존 채점 재사용
    assert out["B"] == 0.75 and reg.calls == 1  # 바뀐 문항만 새로 채점
    g.grade_run(NEW, RECS)
    assert reg.calls == 1  # 같은 답변은 정정 캐시 재사용(키에 key_facts·gold 포함)


def test_cache_key_includes_gold_fields():
    assert _rkey(NEW["B"], "x") != _rkey({**NEW["B"], "key_facts": ["a"]}, "x")
    assert _rkey(NEW["B"], "x") != _rkey(NEW["B"], "y")


def test_dry_run_makes_no_calls_and_refusal_rules():
    reg = FakeRegrade()
    g = SplitGrader(FakeBase(), reg, {"B"}, dry_run=True)
    assert g.grade_run(NEW, RECS)["B"] is None and reg.calls == 0 and len(g.pending) == 1
    refused = {"B": {"status": "insufficient_evidence", "answer": ""}}
    assert SplitGrader(FakeBase(), reg, {"B"}).grade_run(NEW, refused) == {
        "B": 0.0
    }  # 새 Gold: 전체 거부 = 부당 거부
    assert SplitGrader(FakeBase(), reg, {"B"}).grade_run(OLD, refused) == {
        "B": 1.0
    }  # 옛 Gold: 정상 거부
