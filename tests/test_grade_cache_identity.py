"""P0-1 회귀 시험: 채점 캐시 정체성(D-01·D-02)과 판정 출력 검증(D-03). Mock Judge 만 쓴다 — 실제 API 호출 0.

Codex 재현 시험(integrity-verification-20261129/test_integrity.py)의 결함 동작("옛 점수 재사용", "비정상 점수 저장",
"PARSE_FAIL 0점 영구 캐시")을 각각 '결함 동작 없음' 단언으로 뒤집었다.
"""

from __future__ import annotations

import copy
import json
import math
import re
from unittest.mock import patch

import pytest

from exp_day5 import llm_grade
from exp_day5.llm_grade import Grader, grade_identity, validate_scores

MODEL = "judge-model-a"


class MockJudge:
    """호출 횟수를 세고, 프롬프트의 필수 사실 개수에 맞춰 정상 점수를 돌려준다(기본). text 를 주면 고정 응답."""

    def __init__(self, text=None, scores=1.0, seq=None):
        self.text, self.scores, self.seq = text, scores, list(seq or [])
        self.calls = 0
        self.prompts: list[str] = []

    def complete(self, prompt, *args, **kwargs):
        self.calls += 1
        self.prompts.append(prompt)
        if self.seq:
            return self.seq.pop(0), []
        if self.text is not None:
            return self.text, []
        facts = prompt.split("\n[필수 사실]\n")[1].split("\n[정답 문장(참고)]")[0]
        n = len(re.findall(r"^\d+\. ", facts, re.M))
        return json.dumps({"scores": [self.scores] * n, "note": "synthetic"}), []


def make_grader(path, judge, *, model=MODEL, legacy_ok=False):
    cfg = {"generation": {"model": model}}
    with (
        patch("brag.generate.llm.LLMClient", return_value=judge),
        patch("brag.config.load_config", return_value=cfg),
    ):
        return Grader("synthetic-config-not-read", path, workers=1, legacy_ok=legacy_ok)


def item(**over):
    base = {
        "qid": "q1",
        "question": "Synthetic question",
        "answerable": True,
        "gold_answer": "alpha",
        "key_facts": ["alpha"],
        "gold_evidence": [{"document_id": "laser_ko", "page": 1}],
    }
    return {**base, **over}


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


# ───────────── D-01·D-02: 캐시 정체성 ─────────────
def test_same_contract_hits_cache_and_answer_change_misses(tmp_path):
    j = MockJudge()
    g = make_grader(tmp_path / "c.jsonl", j)
    g._grade_one(item(), "alpha")
    g._grade_one(item(), "alpha")
    assert j.calls == 1
    g._grade_one(item(), "a different answer")
    assert j.calls == 2


def test_cache_persists_across_instances_for_same_contract(tmp_path):
    p = tmp_path / "c.jsonl"
    make_grader(p, MockJudge())._grade_one(item(), "alpha")
    j2 = MockJudge()
    rec = make_grader(p, j2)._grade_one(item(), "alpha")
    assert j2.calls == 0 and rec["schema"] == llm_grade.SCHEMA_VERSION


@pytest.mark.parametrize(
    "change",
    [
        "gold",
        "facts",
        "facts_count",
        "fact_order",
        "prompt",
        "model",
        "effort",
        "policy",
        "schema",
        "max_tokens",
    ],
)
def test_contract_change_is_cache_miss(tmp_path, change):
    p = tmp_path / "c.jsonl"
    it = item(key_facts=["alpha", "beta"])
    make_grader(p, MockJudge())._grade_one(it, "alpha beta")
    new_item, model, judge = copy.deepcopy(it), MODEL, MockJudge(scores=0.0)
    if change == "gold":
        new_item["gold_answer"] = "gamma"
    if change == "facts":
        new_item["key_facts"] = ["alpha", "delta"]
    if change == "facts_count":
        new_item["key_facts"] = ["alpha", "beta", "epsilon"]
    if change == "fact_order":
        new_item["key_facts"] = ["beta", "alpha"]  # 순서에 의미가 있으므로 다른 계약
    if change == "model":
        model = "judge-model-b"
    ctx = {
        "prompt": patch.object(llm_grade, "PROMPT", llm_grade.PROMPT + "\n추가 규칙"),
        "effort": patch.object(llm_grade, "JUDGE_EFFORT", "high"),
        "policy": patch.object(llm_grade, "GRADING_POLICY", "fact-mean-v2"),
        "schema": patch.object(llm_grade, "SCHEMA_VERSION", 3),
        "max_tokens": patch.object(llm_grade, "JUDGE_MAX_TOKENS", 900),
    }
    from contextlib import nullcontext

    with ctx.get(change, nullcontext()):
        new = make_grader(p, judge, model=model)
        rec = new._grade_one(new_item, "alpha beta")
    assert judge.calls == 1, f"{change}: 옛 점수를 재사용했다"
    assert rec["scores"] == [0.0] * len(new_item["key_facts"])


def test_gold_evidence_only_change_is_intentional_cache_hit(tmp_path):
    # Grader 는 gold_evidence 를 채점 입력으로 쓰지 않는다(Evidence 는 별도 집계) → 같은 계약
    p = tmp_path / "c.jsonl"
    j = MockJudge()
    g = make_grader(p, j)
    g._grade_one(item(), "alpha")
    g._grade_one(item(gold_evidence=[{"document_id": "laser_ko", "page": 9}]), "alpha")
    assert j.calls == 1


def test_identity_is_deterministic_and_covers_contract_fields():
    base = dict(prompt="P", model="m", effort="low", max_tokens=700)
    a = grade_identity(item(), "ans", **base)
    assert a == grade_identity(copy.deepcopy(item()), "ans", **base)
    for variant in (
        grade_identity(item(), "ans2", **base),
        grade_identity(item(question="Q2"), "ans", **base),
        grade_identity(item(), "ans", **{**base, "prompt": "P2"}),
        grade_identity(item(), "ans", **{**base, "model": "m2"}),
        grade_identity(item(), "ans", **{**base, "effort": "high"}),
        grade_identity(item(), "ans", **{**base, "max_tokens": 701}),
    ):
        assert variant != a


# ───────────── D-03: 판정 출력 검증 ─────────────
@pytest.mark.parametrize(
    "scores,n,ok",
    [
        ([1.0], 1, True),
        ([0, 0.5, 1], 3, True),
        ([2], 1, False),
        ([-1], 1, False),
        ([0.3], 1, False),
        ([float("nan")], 1, False),
        ([float("inf")], 1, False),
        (["1"], 1, False),
        ([True], 1, False),
        ([None], 1, False),
        ([1, 1], 1, False),
        ([], 1, False),
        ([1], 0, False),
        ("1", 1, False),
        (None, 1, False),
    ],
)
def test_validate_scores(scores, n, ok):
    assert (validate_scores(scores, n) is None) is ok


BAD_RESPONSES = {
    "out_of_range_2": '{"scores":[2]}',
    "negative": '{"scores":[-1]}',
    "nan": '{"scores":[NaN]}',
    "infinity": '{"scores":[Infinity]}',
    "length_mismatch": '{"scores":[1,1]}',
    "wrong_type_str": '{"scores":["x"]}',
    "wrong_type_bool": '{"scores":[true]}',
    "missing_scores": '{"note":"only note"}',
    "bad_json": '{"scores":[1,}',
    "not_json": "not-json",
    "scores_not_list": '{"scores":1}',
}


@pytest.mark.parametrize("name", sorted(BAD_RESPONSES))
def test_invalid_judgement_retries_once_then_unscored_and_not_cached(tmp_path, name):
    p = tmp_path / "c.jsonl"
    j = MockJudge(BAD_RESPONSES[name])
    g = make_grader(p, j)
    rec = g._grade_one(item(), "alpha")
    assert j.calls == 2  # 첫 호출 + 재시도 1회
    assert rec["answer_score"] is None and rec["status"] == "invalid" and rec["scores"] is None
    assert not p.exists() or rows(p) == []  # 캐시에 쓰지 않는다
    assert len(g.invalid) == 1 and g.invalid[0]["attempts"] == 2
    # 이후 정상 Judge 로 같은 캐시를 열면 재판정한다(Codex: PARSE_FAIL 0점 영구 캐시 반전)
    good = MockJudge()
    fresh = make_grader(p, good)
    assert fresh._grade_one(item(), "alpha")["answer_score"] == 1.0 and good.calls == 1


def test_retry_success_after_one_bad_response(tmp_path):
    p = tmp_path / "c.jsonl"
    j = MockJudge(seq=['{"scores":[2]}', '{"scores":[0.5],"note":"ok"}'])
    rec = make_grader(p, j)._grade_one(item(), "alpha")
    assert j.calls == 2 and rec["answer_score"] == 0.5
    assert len(rows(p)) == 1 and rows(p)[0]["answer_score"] == 0.5


def test_valid_first_response_does_not_retry(tmp_path):
    j = MockJudge()
    make_grader(tmp_path / "c.jsonl", j)._grade_one(item(), "alpha")
    assert j.calls == 1


def test_invalid_is_none_in_grade_run_and_reason_is_reported(tmp_path):
    g = make_grader(tmp_path / "c.jsonl", MockJudge("not-json"))
    items = {"q1": item()}
    recs = {"q1": {"status": "answered", "answer": "alpha"}}
    out = g.grade_run(items, recs)
    assert out == {"q1": None}  # 0점이 아니다
    assert g.last_run_invalid == {"q1": "no_json"}


def test_no_key_facts_is_unscored_without_judge_call(tmp_path):
    j = MockJudge()
    g = make_grader(tmp_path / "c.jsonl", j)
    rec = g._grade_one(item(key_facts=[]), "alpha")
    assert rec["answer_score"] is None and j.calls == 0


def test_numeric_score_values_never_stored_when_nan(tmp_path):
    p = tmp_path / "c.jsonl"
    make_grader(p, MockJudge(json.dumps({"scores": [float("nan")]})))._grade_one(item(), "alpha")
    assert not p.exists() or all(
        not math.isnan(s) for r in rows(p) for s in r.get("scores") or [0.0]
    )


# ───────────── 옛 캐시(legacy) 보존·격리 ─────────────
def write_legacy(path, it, answer, scores, note="synthetic"):
    key = llm_grade._key(it["question"], answer)
    rec = {
        "key": key,
        "scores": scores,
        "answer_score": sum(scores) / len(scores) if scores else None,
        "note": note,
    }
    path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    return key


def test_legacy_rows_ignored_by_default_and_file_untouched(tmp_path):
    p = tmp_path / "c.jsonl"
    write_legacy(p, item(), "alpha", [1.0])
    before = p.read_bytes()
    j = MockJudge(scores=0.0)
    g = make_grader(p, j)  # legacy_ok 기본 False
    assert g._grade_one(item(), "alpha")["answer_score"] == 0.0 and j.calls == 1
    assert p.read_bytes().startswith(before)  # 옛 행 삭제·수정 없음(새 행은 뒤에 추가)
    assert g.legacy_hits == 0


def test_legacy_ok_reuses_valid_legacy_row_marks_it_and_does_not_launder(tmp_path):
    p = tmp_path / "c.jsonl"
    write_legacy(p, item(), "alpha", [1.0])
    before = p.read_bytes()
    j = MockJudge(scores=0.0)
    g = make_grader(p, j, legacy_ok=True)
    rec = g._grade_one(item(), "alpha")
    assert rec["answer_score"] == 1.0 and rec["legacy"] is True and j.calls == 0
    assert g.legacy_hits == 1
    assert p.read_bytes() == before  # 새 캐시 행으로 승격(세탁)하지 않는다


def test_legacy_ok_rejects_length_mismatch_and_invalid_rows(tmp_path):
    p = tmp_path / "c.jsonl"
    it = item(key_facts=["alpha", "beta"])
    write_legacy(p, it, "alpha", [1.0])  # 길이 불일치(옛 facts_count 변경 사례)
    j = MockJudge()
    rec = make_grader(p, j, legacy_ok=True)._grade_one(it, "alpha")
    assert j.calls == 1 and "legacy" not in rec


@pytest.mark.parametrize("scores", [[2.0], [-1.0], [0.3]])
def test_legacy_ok_rejects_out_of_range_rows(tmp_path, scores):
    p = tmp_path / "c.jsonl"
    write_legacy(p, item(), "alpha", scores)
    j = MockJudge()
    make_grader(p, j, legacy_ok=True)._grade_one(item(), "alpha")
    assert j.calls == 1


def test_parse_fail_legacy_row_never_reused_even_with_legacy_ok(tmp_path):
    p = tmp_path / "c.jsonl"
    write_legacy(p, item(), "alpha", [0.0], note="PARSE_FAIL not-json")
    j = MockJudge()
    g = make_grader(p, j, legacy_ok=True)
    rec = g._grade_one(item(), "alpha")
    assert rec["answer_score"] == 1.0 and j.calls == 1 and g.legacy_hits == 0


def test_rows_with_other_schema_are_neither_new_nor_legacy(tmp_path):
    p = tmp_path / "c.jsonl"
    key = llm_grade._key(item()["question"], "alpha")
    p.write_text(
        json.dumps({"schema": 1, "key": key, "scores": [1.0], "answer_score": 1.0}) + "\n",
        encoding="utf-8",
    )
    new, legacy = llm_grade.load_grade_cache(p)
    assert new == {} and legacy == {}


def test_new_rows_record_contract_metadata(tmp_path):
    p = tmp_path / "c.jsonl"
    make_grader(p, MockJudge())._grade_one(item(), "alpha")
    (row,) = rows(p)
    assert row["schema"] == 2 and row["model"] == MODEL and row["n_facts"] == 1
    assert (
        row["prompt_sha256"] == llm_grade.prompt_sha256()
        and row["policy"] == llm_grade.GRADING_POLICY
    )
    assert row["key"] == grade_identity(
        item(), "alpha", prompt=llm_grade.PROMPT, model=MODEL, effort="low", max_tokens=700
    )


# ───────────── regrade_gold / suff_funnel 가 같은 정체성을 쓴다 ─────────────
def test_regrade_gold_key_is_the_grading_contract_identity():
    from exp_day5.regrade_gold import _rkey

    it = item()
    assert _rkey(it, "x") == grade_identity(it, "x")
    # 옛 구현은 프롬프트를 보지 않았다 — 지금은 프롬프트가 바뀌면 키도 바뀐다
    with patch.object(llm_grade, "PROMPT", llm_grade.PROMPT + "\n변경"):
        assert _rkey(it, "x") != grade_identity(it, "x", prompt=llm_grade.PROMPT[:-3])
    assert _rkey(it, "x") != _rkey(item(gold_answer="other"), "x")


def test_split_grader_regrades_changed_gold_through_grader_identity(tmp_path):
    from exp_day5.regrade_gold import SplitGrader

    class Base:
        def grade_run(self, items, recs):
            return {q: 0.5 for q in items if q in recs}

    p = tmp_path / "reg.jsonl"
    j = MockJudge()
    reg = make_grader(p, j)
    g = SplitGrader(Base(), reg, {"q1"})
    recs = {"q1": {"status": "answered", "answer": "alpha"}}
    assert g.grade_run({"q1": item()}, recs) == {"q1": 1.0} and j.calls == 1
    g.grade_run({"q1": item()}, recs)
    assert j.calls == 1  # 같은 계약은 재사용
    g.grade_run({"q1": item(gold_answer="새 Gold")}, recs)
    assert j.calls == 2  # Gold 변경 → 재채점(별도 몽키패치 없이 Grader 지문으로)


def test_funnel_lookup_uses_identity_and_legacy_is_opt_in(tmp_path):
    from exp_day5 import suff_funnel

    p = tmp_path / "c.jsonl"
    g = make_grader(p, MockJudge())
    g._grade_one(item(), "alpha")
    new, legacy = llm_grade.load_grade_cache(p)
    key = grade_identity(item(), "alpha", model=MODEL)
    assert key in new and suff_funnel.grade_identity is llm_grade.grade_identity
    assert legacy == {}
