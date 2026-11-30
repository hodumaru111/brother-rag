"""P0-2 회귀 시험: 집계 무결성(D-04) — 누락·중복·미채점·독립 반복·Evidence 정책·hit_all@k. 합성 fixture 만, API 호출 0.

Codex 재현 시험의 결함 동작(누락 문항이 분모에서 사라짐, 한 회차 누락 무감점, 같은 폴더 2회=독립 2회, 중복 qid 마지막 값 승,
빈 회차 우연한 오류)을 '결함 동작 없음' 단언으로 뒤집었다.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from brag.evaluate.metrics import compute_metrics
from brag.schemas import (
    EvalItem,
    Grade,
    RetrievalHit,
    RunRecord,
    Stage,
    Status,
)
from exp_day5.final_table import (
    IncompleteRunError,
    InvalidGradeError,
    LegacyGradeError,
    RunContractError,
    summarize,
)
from exp_day5.suff_audit import (
    DuplicateRecordError,
    EvalIntegrityError,
    RecordSchemaError,
    load_records,
)

SHA = "0" * 40
MODEL = "MFC-L2805DW"


def item(qid="q1", answerable=True, gold=((("laser_ko", 1)),)):
    return EvalItem(
        qid=qid,
        question="Synthetic question " + qid,
        category="spec" if answerable else "no_evidence",
        target_models=[MODEL] if answerable else [],
        answerable=answerable,
        gold_answer="alpha" if answerable else None,
        key_facts=["alpha"] if answerable else [],
        gold_evidence=[{"document_id": d, "page": p} for d, p in gold] if answerable else [],
        source="team",
    )


def record(
    qid="q1", status=Status.ANSWERED, answer="alpha", run_id="synthetic", citations=None, hits=None
):
    return RunRecord(
        run_id=run_id,
        qid=qid,
        config_name="synthetic",
        git_sha=SHA,
        started_at=datetime(2026, 11, 29),
        latency_ms=1,
        answer=answer,
        status=status,
        citations=["laser_ko:p0001:0001"] if citations is None else citations,
        detected_models=[MODEL],
        retrieval={Stage.VECTOR: hits or []},
    )


def directory(tmp, rows, name="r1", config=None):
    d = tmp / name
    d.mkdir()
    (d / "records.jsonl").write_text(
        "\n".join(
            r.model_dump_json() if hasattr(r, "model_dump_json") else json.dumps(r) for r in rows
        ),
        encoding="utf-8",
    )
    if config is not None:
        (d / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return d


class FixedGrader:
    """정상 채점 Mock: 답변은 1(partial 은 0.5), 거부·오류 0. 미채점/레거시 시나리오는 인자로 시뮬레이션."""

    def __init__(self, none_for=(), legacy_hits=0, why="parse"):
        self.none_for, self.legacy_hits, self.last_run_invalid, self._why = (
            set(none_for),
            legacy_hits,
            {},
            why,
        )

    def grade_run(self, items, recs):
        self.last_run_invalid = {}
        out = {}
        for q, r in recs.items():
            if r["status"] != "answered":
                out[q] = 0.0
            elif q in self.none_for:
                out[q] = None
                self.last_run_invalid[q] = self._why
            else:
                out[q] = 0.5 if r["answer"] == "partial" else 1.0
        return out


def items_of(*its):
    return {i.qid: i.model_dump() for i in its}


# ───────────── 정상 전체 평가 ─────────────
def test_complete_run_is_strict_and_unchanged_metrics(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d1 = directory(tmp_path, [record("q1", run_id="a-1"), record("q2", run_id="a-1")], "r1")
    d2 = directory(
        tmp_path,
        [record("q1", run_id="a-2"), record("q2", status=Status.TIMEOUT, run_id="a-2")],
        "r2",
    )
    s = summarize(its, FixedGrader(), [d1, d2])
    assert s["score_status"] == "COMPLETE_STRICT" and s["complete"] is True
    assert s["n"] == 2 and s["n_expected"] == 2 and s["n_missing"] == 0 and s["runs"] == 2
    assert s["status_counts"]["timeout"] == 1  # 명시적 타임아웃은 0점으로 집계(차단 아님)
    assert s["evidence_policy"] == "answerable_all"
    # 기존 키·값 불변: 회차 1 = 100, 회차 2 = (1+0)/2 → Answer 0.5·Evidence 0.5
    assert s["draws"][0]["composite"] == pytest.approx(100.0)
    assert s["draws"][1]["composite"] == pytest.approx(100 * (0.7 * 0.5 + 0.3 * 0.5))
    assert s["composite"] == pytest.approx((100 + 50) / 2)
    assert s["composite_run_mean"] == s["composite"]
    assert s["composite_worst_run"] == pytest.approx(50.0)
    assert s["composite_item_min"] == s["composite_min_of_runs"]


# ───────────── 누락 ─────────────
def test_missing_item_is_incomplete_in_strict_mode(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(tmp_path, [record("q1")])
    with pytest.raises(IncompleteRunError, match="누락 1건"):
        summarize(its, FixedGrader(), [d])


def test_allow_missing_counts_failure_not_dropped_denominator(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(tmp_path, [record("q1")])
    s = summarize(its, FixedGrader(), [d], allow_missing=True)
    # Codex 재현: 이전에는 n=1·composite=100 으로 부풀었다. 이제 분모 = 기대 2문항
    assert s["n"] == 2 and s["n_missing"] == 1 and s["n_expected"] == 2
    assert s["draws"][0]["answer_sem"] == 0.5 and s["draws"][0]["evidence"] == 0.5
    assert s["composite"] == pytest.approx(50.0)
    assert s["score_status"] == "DIAGNOSTIC_INCOMPLETE" and s["complete"] is False


def test_missing_no_evidence_item_is_failure_not_normal_refusal(tmp_path):
    its = items_of(item("q1"), item("n1", answerable=False))
    d = directory(tmp_path, [record("q1")])
    s = summarize(its, FixedGrader(), [d], allow_missing=True)
    assert s["draws"][0]["answer_sem"] == 0.5
    assert s["normal_refusal_per_run"] == 0 and s["false_answer_per_run"] == 0


def test_missing_in_only_one_run_is_zero_in_item_min(tmp_path):
    its = items_of(item("q1"), item("q2"))
    good = directory(tmp_path, [record("q1", run_id="a-1"), record("q2", run_id="a-1")], "good")
    part = directory(tmp_path, [record("q1", run_id="a-2")], "part")
    with pytest.raises(IncompleteRunError):
        summarize(its, FixedGrader(), [good, part])
    s = summarize(its, FixedGrader(), [good, part], allow_missing=True)
    # Codex 재현: 한 회차 누락이 최저 집계에서 감점 0 이었다. 이제 q2 의 최저 = 0
    assert s["composite_min_of_runs"] == pytest.approx(50.0)
    assert s["draws"][1]["n_missing"] == 1


def test_empty_run_is_explicit_error_not_statistics_error(tmp_path):
    its = items_of(item("q1"))
    good = directory(tmp_path, [record("q1", run_id="a-1")], "good")
    empty = directory(tmp_path, [], "empty")
    with pytest.raises(IncompleteRunError):
        summarize(its, FixedGrader(), [good, empty])
    s = summarize(its, FixedGrader(), [good, empty], allow_missing=True)
    assert s["draws"][1]["n"] == 0 and s["composite_min_of_runs"] == 0


def test_missing_records_file_is_incomplete(tmp_path):
    d = tmp_path / "nofile"
    d.mkdir()
    with pytest.raises(IncompleteRunError, match="records.jsonl"):
        summarize(items_of(item("q1")), FixedGrader(), [d])


def test_invalid_eval_set_is_rejected_before_scoring(tmp_path):
    d = directory(tmp_path, [record()])
    with pytest.raises(EvalIntegrityError, match="비어"):
        summarize({}, FixedGrader(), [d])
    with pytest.raises(EvalIntegrityError, match="question·answerable"):
        summarize({"q1": {"qid": "q1"}}, FixedGrader(), [d])
    with pytest.raises(EvalIntegrityError):
        summarize({"q1": "not-a-dict"}, FixedGrader(), [d])


def test_no_dirs_is_error():
    with pytest.raises(IncompleteRunError):
        summarize(items_of(item("q1")), FixedGrader(), [])


# ───────────── 중복·예상 밖·스키마 ─────────────
def test_duplicate_qid_rejected_unless_last_wins(tmp_path):
    its = items_of(item("q1"))
    d = directory(tmp_path, [record(answer="first"), record(answer="partial")])
    with pytest.raises(DuplicateRecordError):
        summarize(its, FixedGrader(), [d])
    with pytest.raises(DuplicateRecordError):
        load_records(d, strict=True)
    assert load_records(d)["q1"]["answer"] == "partial"  # 기본(비 strict)은 기존 동작: 마지막 값
    s = summarize(its, FixedGrader(), [d], last_wins=True)
    assert s["n_duplicate"] == 1 and s["score_status"] == "DIAGNOSTIC_INCOMPLETE"
    assert s["draws"][0]["answer_sem"] == 0.5


def test_unexpected_qid_rejected_unless_explicit_subset(tmp_path):
    its = items_of(item("q1"))
    d = directory(tmp_path, [record("q1"), record("zz")])
    with pytest.raises(EvalIntegrityError, match="기대 밖"):
        summarize(its, FixedGrader(), [d])
    s = summarize(its, FixedGrader(), [d], ignore_unexpected=True)
    assert s["n_unexpected"] == 1 and s["n"] == 1


def test_bad_record_schema_rejected(tmp_path):
    d = directory(tmp_path, [{"status": "answered"}])
    with pytest.raises(RecordSchemaError):
        summarize(items_of(item("q1")), FixedGrader(), [d])
    d2 = directory(tmp_path, [{"qid": "q1"}], "r2")
    with pytest.raises(RecordSchemaError):
        summarize(items_of(item("q1")), FixedGrader(), [d2])


# ───────────── 독립 반복 ─────────────
def test_same_directory_twice_is_not_two_independent_runs(tmp_path):
    d = directory(tmp_path, [record()])
    with pytest.raises(RunContractError, match="같은 실행 폴더"):
        summarize(items_of(item()), FixedGrader(), [d, d])


def test_relative_and_absolute_path_of_same_directory_are_duplicates(tmp_path, monkeypatch):
    d = directory(tmp_path, [record()])
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RunContractError):
        summarize(items_of(item()), FixedGrader(), [d, d.parent / "r1" / ".." / "r1"])
    with pytest.raises(RunContractError):
        from pathlib import Path

        summarize(items_of(item()), FixedGrader(), [Path("r1"), d])


def test_duplicate_run_id_across_directories_rejected(tmp_path):
    a = directory(tmp_path, [record(run_id="same")], "a")
    b = directory(tmp_path, [record(run_id="same")], "b")
    with pytest.raises(RunContractError, match="run_id 중복"):
        summarize(items_of(item()), FixedGrader(), [a, b])


def test_different_config_snapshot_rejected(tmp_path):
    a = directory(tmp_path, [record(run_id="a")], "a", config={"k": 1})
    b = directory(tmp_path, [record(run_id="b")], "b", config={"k": 2})
    with pytest.raises(RunContractError, match="설정 스냅샷"):
        summarize(items_of(item()), FixedGrader(), [a, b])


def test_api_subdir_uses_parent_config_snapshot(tmp_path):
    a = directory(tmp_path, [record(run_id="a")], "a", config={"k": 1})
    b = directory(tmp_path, [record(run_id="b")], "b", config={"k": 2})
    for d in (a, b):
        sub = d / "api"
        sub.mkdir()
        (sub / "records.jsonl").write_text(
            (d / "records.jsonl").read_text(encoding="utf-8"), encoding="utf-8"
        )
    with pytest.raises(RunContractError):
        summarize(items_of(item()), FixedGrader(), [a / "api", b / "api"])


def test_different_config_name_rejected(tmp_path):
    r1 = record(run_id="a")
    r2 = record(run_id="b")
    r2.config_name = "other-arm"
    a, b = directory(tmp_path, [r1], "a"), directory(tmp_path, [r2], "b")
    with pytest.raises(RunContractError, match="config_name"):
        summarize(items_of(item()), FixedGrader(), [a, b])


def test_identical_results_in_distinct_runs_are_valid_independent_runs(tmp_path):
    a = directory(tmp_path, [record(run_id="a")], "a", config={"k": 1})
    b = directory(tmp_path, [record(run_id="b")], "b", config={"k": 1})
    s = summarize(
        items_of(item()), FixedGrader(), [a, b]
    )  # 내용이 같다는 이유로 중복 판정하지 않는다
    assert s["runs"] == 2 and s["run_ids"] == ["a", "b"] and s["score_status"] == "COMPLETE_STRICT"


# ───────────── 미채점·legacy ─────────────
def test_ungraded_answer_blocks_strict_and_is_zero_when_allowed(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(tmp_path, [record("q1"), record("q2")])
    g = FixedGrader(none_for={"q2"})
    with pytest.raises(InvalidGradeError, match="미채점 1건"):
        summarize(its, g, [d])
    s = summarize(its, FixedGrader(none_for={"q2"}), [d], allow_invalid=True)
    assert (
        s["n_invalid_grade"] == 1 and s["draws"][0]["answer_sem"] == 0.5
    )  # 채점기 오류는 0점 실패로(보수적)
    assert s["score_status"] == "DIAGNOSTIC_INCOMPLETE"


def test_grader_failure_is_not_counted_as_model_refusal(tmp_path):
    its = items_of(item("q1"))
    d = directory(tmp_path, [record("q1")])
    s = summarize(its, FixedGrader(none_for={"q1"}), [d], allow_invalid=True)
    assert s["unjust_refusal_per_run"] == 0 and s["status_counts"] == {"answered": 1}


def test_explicit_failures_are_zero_and_not_blocked(tmp_path):
    its = items_of(item("q1"), item("q2"), item("q3"))
    d = directory(
        tmp_path,
        [
            record("q1", status=Status.RETRIEVAL_ERROR),
            record("q2", status=Status.GENERATION_ERROR),
            record("q3", status=Status.TIMEOUT),
        ],
    )
    s = summarize(its, FixedGrader(), [d])
    assert s["draws"][0]["answer_sem"] == 0 and s["score_status"] == "COMPLETE_STRICT"
    assert s["status_counts"] == {"retrieval_error": 1, "generation_error": 1, "timeout": 1}


def test_legacy_cache_use_is_blocked_unless_historical_replay(tmp_path):
    d = directory(tmp_path, [record()])

    class LegacyGrader(FixedGrader):
        def grade_run(self, items, recs):
            self.legacy_hits += 1
            return super().grade_run(items, recs)

    with pytest.raises(LegacyGradeError):
        summarize(items_of(item()), LegacyGrader(), [d])
    s = summarize(items_of(item()), LegacyGrader(), [d], historical_replay=True)
    assert s["n_legacy_grades"] == 1 and s["score_status"] == "HISTORICAL_REPLAY_LEGACY_CACHE"


def test_strict_false_marks_unverified_and_never_raises(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(tmp_path, [record("q1")])
    s = summarize(its, FixedGrader(), [d], strict=False)
    assert s["score_status"] == "UNVERIFIED" and s["n_missing"] == 1


# ───────────── Evidence 정책 ─────────────
def test_summarize_evidence_policies_are_explicit_and_differ(tmp_path):
    its = items_of(item("q1"), item("q2"))
    d = directory(tmp_path, [record("q1"), record("q2", status=Status.INSUFFICIENT_EVIDENCE)])
    all_ = summarize(its, FixedGrader(), [d])
    ans = summarize(its, FixedGrader(), [d], evidence_denominator="answered_graded")
    assert (
        all_["evidence_policy"] == "answerable_all" and all_["evidence"] == 0.5
    )  # 부당 거부 0 포함
    assert ans["evidence_policy"] == "answered_graded" and ans["evidence"] == 1.0  # 거부 제외
    assert all_["evidence_policy_detail"] != ans["evidence_policy_detail"]
    with pytest.raises(ValueError):
        summarize(its, FixedGrader(), [d], evidence_denominator="x")


def test_compute_metrics_default_is_legacy_and_policy_selectable():
    its = [item("q1"), item("q2")]
    rs = [record("q1", answer="partial"), record("q2", status=Status.INSUFFICIENT_EVIDENCE)]
    gr = [Grade(run_id="synthetic", qid="q1", answer_score=0.5, evidence_score=1, grader="fixture")]
    legacy = compute_metrics(its, rs, gr)
    assert legacy["evidence_policy"] == "answered_graded" and legacy["evidence_accuracy"] == 1
    assert legacy["n_evidence_graded"] == 1 and legacy["evidence_denominator_n"] == 1
    new = compute_metrics(its, rs, gr, evidence_denominator="answerable_all")
    assert new["evidence_policy"] == "answerable_all" and new["evidence_accuracy"] == 0.5
    assert new["evidence_denominator_n"] == 2
    assert (
        new["evidence_by_policy"]
        == legacy["evidence_by_policy"]
        == {
            "answered_graded": 1.0,
            "answerable_all": 0.5,
        }
    )
    # 정책 외 값은 기존과 동일
    for key in ("answer_accuracy", "false_refusal_rate", "n_evidence_graded", "hit@5"):
        assert new[key] == legacy[key]
    with pytest.raises(ValueError):
        compute_metrics(its, rs, gr, evidence_denominator="nope")


def test_compute_metrics_answerable_all_counts_missing_and_errors_as_zero():
    its = [item("q1"), item("q2"), item("q3")]
    rs = [record("q1"), record("q2", status=Status.TIMEOUT)]  # q3 누락
    gr = [Grade(run_id="synthetic", qid="q1", answer_score=1, evidence_score=1, grader="fixture")]
    m = compute_metrics(its, rs, gr, evidence_denominator="answerable_all")
    assert m["evidence_accuracy"] == pytest.approx(1 / 3, abs=1e-4) and m["n_missing"] == 1


def test_compute_metrics_answerable_all_is_none_when_answered_but_ungraded():
    m = compute_metrics([item("q1")], [record("q1")], evidence_denominator="answerable_all")
    assert m["evidence_accuracy"] is None and m["answer_accuracy"] is None and m["n_ungraded"] == 1


# ───────────── OR Hit 와 ALL Hit ─────────────
def hit(doc, page, rank):
    return RetrievalHit(
        chunk_id=f"{doc}:p{page:04d}:0001",
        rank=rank,
        score=1.0,
        document_id=doc,
        page_start=page,
        page_end=page,
        applicable_models=[MODEL],
    )


def test_hit_all_differs_from_or_hit_for_multi_source_items():
    multi = item("q1", gold=(("laser_ko", 1), ("laser_ko", 7)))
    one_of_two = record("q1", hits=[hit("laser_ko", 1, 1)])
    both = record("q1", hits=[hit("laser_ko", 1, 1), hit("laser_ko", 7, 2)])
    late = record(  # 두 번째 근거(쪽 7)는 순위 9 — top-5 밖
        "q1",
        hits=[hit("laser_ko", 1, 1)]
        + [hit("laser_ko", 30 + r, r) for r in range(2, 9)]
        + [hit("laser_ko", 7, 9)],
    )
    m1 = compute_metrics([multi], [one_of_two])
    assert (
        m1["hit@5"] == 1.0 and m1["hit_all@5"] == 0.0 and m1["n_multi_gold"] == 1
    )  # OR 는 유지, ALL 은 부족
    assert compute_metrics([multi], [both])["hit_all@5"] == 1.0
    m3 = compute_metrics([multi], [late])
    assert m3["hit@5"] == 1.0 and m3["hit_all@5"] == 0.0
    assert compute_metrics([multi], [late], k=10)["hit_all@10"] == 1.0


def test_hit_all_single_source_equals_or_hit_and_no_evidence_is_excluded():
    single = item("q1")
    r = record("q1", hits=[hit("laser_ko", 1, 1)])
    m = compute_metrics([single, item("n1", answerable=False)], [r])
    assert m["hit@5"] == m["hit_all@5"] == 1.0  # 근거 없음 문항은 분모에서 제외(정답형 1개)
    miss = compute_metrics([single], [record("q1", hits=[hit("laser_ko", 3, 1)])])
    assert miss["hit@5"] == miss["hit_all@5"] == 0.0


def test_hit_all_does_not_require_every_chunk_just_every_gold_page():
    multi = item("q1", gold=(("laser_ko", 2), ("laser_ko", 3)))
    spanning = RetrievalHit(  # 한 청크가 쪽 2~3 을 모두 덮는다
        chunk_id="laser_ko:p0002:0001",
        rank=1,
        score=1.0,
        document_id="laser_ko",
        page_start=2,
        page_end=3,
        applicable_models=[MODEL],
    )
    assert compute_metrics([multi], [record("q1", hits=[spanning])])["hit_all@5"] == 1.0
