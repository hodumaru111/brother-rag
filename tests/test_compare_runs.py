"""Synthetic fixtures only: never run a pipeline or call an API."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest

from brag.evaluate.compare_runs import compare, main, write_reports
from brag.evaluate.metrics import compute_metrics
from brag.schemas import EvalItem, Grade, RunRecord


def dump(path, rows):
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )


def edit(path, **changes):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    rows[0].update(changes)
    dump(path, rows)


def case(root, no_ev=False):
    (root / "inputs").mkdir()
    evaluation = root / "inputs/eval.jsonl"
    item = dict(
        qid="Q1",
        question="Synthetic evaluation",
        category="no_evidence" if no_ev else "spec",
        target_models=["HL-L2464DW"],
        answerable=not no_ev,
        source="team",
    )
    if not no_ev:
        item.update(
            gold_answer="Synthetic fact",
            key_facts=["Synthetic fact"],
            gold_evidence=[dict(document_id="laser_ko", page=1)],
        )
    dump(evaluation, [item])
    digest = hashlib.sha256(evaluation.read_bytes()).hexdigest()
    for name in ("before", "after"):
        folder = root / name
        folder.mkdir()
        record = dict(
            run_id=name,
            qid="Q1",
            config_name="synthetic",
            git_sha="synthetic-code",
            started_at="2026-01-01T00:00:00Z",
            latency_ms=100,
            status="answered",
            answer="Synthetic response: never an API result",
            retrieval={
                "vector": [
                    dict(
                        chunk_id="laser_ko:1",
                        rank=1,
                        score=1,
                        document_id="laser_ko",
                        page_start=1,
                        page_end=1,
                        applicable_models=["HL-L2464DW"],
                    )
                ]
            },
            llm_calls=[
                dict(
                    model="synthetic-model",
                    purpose="generate",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=0.01,
                    latency_ms=100,
                )
            ],
        )
        dump(folder / "records.jsonl", [record])
        dump(
            folder / "grades.jsonl",
            [
                dict(
                    run_id=name,
                    qid="Q1",
                    answer_score=1,
                    evidence_score=1,
                    grader="synthetic-grader",
                )
            ],
        )
        (folder / "meta.json").write_text(
            json.dumps(
                dict(
                    run_id=name,
                    eval_sha256=digest,
                    chunks_sha256="0" * 64,
                    prompt_sha256="1" * 64,
                )
            ),
            encoding="utf-8",
        )
        (folder / "config.yaml").write_text("name: synthetic\n", encoding="utf-8")
    return evaluation


def two_items(root):
    """Q2 를 더한다. 빈 records 파일은 거부되므로, 한 문항(Q1)만 기록이 빠진 '누락'은 문항 2개로 만든다."""
    evaluation = root / "inputs/eval.jsonl"
    first = json.loads(evaluation.read_text(encoding="utf-8").splitlines()[0])
    dump(evaluation, [first, dict(first, qid="Q2")])
    digest = hashlib.sha256(evaluation.read_bytes()).hexdigest()
    for name in ("before", "after"):
        folder = root / name
        for file_name in ("records.jsonl", "grades.jsonl"):
            rows = [
                json.loads(x) for x in (folder / file_name).read_text(encoding="utf-8").splitlines()
            ]
            dump(folder / file_name, [*rows, dict(rows[0], qid="Q2")])
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        meta["eval_sha256"] = digest
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def drop_q1(folder):
    for file_name in ("records.jsonl", "grades.jsonl"):
        path = folder / file_name
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        dump(path, [row for row in rows if row["qid"] != "Q1"])


def result(root, **kwargs):
    return compare(root / "inputs/eval.jsonl", root / "before", root / "after", **kwargs)[0]


def miss(path):
    edit(
        path,
        retrieval={
            "vector": [
                dict(
                    chunk_id="laser_ko:2",
                    rank=1,
                    score=1,
                    document_id="laser_ko",
                    page_start=2,
                    page_end=2,
                    applicable_models=["HL-L2464DW"],
                )
            ]
        },
    )


@pytest.mark.parametrize(
    ("side", "label", "delta"), [("before", "IMPROVED", 1), ("after", "WORSENED", -1)]
)
def test_hit_directions(tmp_path, side, label, delta):
    case(tmp_path)
    miss(tmp_path / side / "records.jsonl")
    r = result(tmp_path)
    assert r["items"][0]["classification"] == label
    assert r["items"][0]["delta_hit5"] == delta
    assert r["metric_deltas"]["hit@5"] == delta


def test_unchanged_and_exact_metrics(tmp_path):
    evaluation = case(tmp_path)
    r = result(tmp_path)
    assert r["classification_counts"] == {"UNCHANGED": 1}
    for name in ("before", "after"):
        records = [RunRecord.model_validate_json((tmp_path / name / "records.jsonl").read_text())]
        grades = [Grade.model_validate_json((tmp_path / name / "grades.jsonl").read_text())]
        items = [EvalItem.model_validate_json(evaluation.read_text())]
        assert r[name]["metrics"] == compute_metrics(items, records, grades)
    assert r["condition_checks"]["config_sha256"] == "SAME"
    assert r["same_conditions_verified"] is False


@pytest.mark.parametrize(
    ("no_ev", "outcome", "score"), [(True, "normal_refusal", 1), (False, "false_refusal", 0)]
)
def test_refusals(tmp_path, no_ev, outcome, score):
    case(tmp_path, no_ev)
    edit(tmp_path / "after/records.jsonl", status="insufficient_evidence")
    row = result(tmp_path)["items"][0]
    assert row["after_outcome"] == outcome
    assert row["after_answer_score"] == score
    assert row["classification"] == ("IMPROVED" if no_ev else "WORSENED")


@pytest.mark.parametrize("status", ["retrieval_error", "generation_error", "timeout"])
def test_failure_is_not_improvement(tmp_path, status):
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    edit(tmp_path / "after/records.jsonl", status=status)
    r = result(tmp_path)
    assert r["items"][0]["classification"] == "WORSENED"
    assert r["after"]["metrics"]["answer_accuracy"] == 0
    assert r["after"]["metrics"]["n_items"] == 1
    assert r["items"][0]["after_status"] == status


def test_missing_record_is_not_improvement(tmp_path):
    case(tmp_path)
    two_items(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    drop_q1(tmp_path / "after")
    r = result(tmp_path)
    q1 = next(row for row in r["items"] if row["qid"] == "Q1")
    assert q1["classification"] == "WORSENED" and q1["after_status"] == "missing"
    assert r["after"]["missing_qids"] == ["Q1"] and r["after"]["metrics"]["n_missing"] == 1
    assert r["after"]["metrics"]["n_items"] == 2  # 분모는 평가셋 전체를 유지한다


def test_recovered_execution_not_quality_improvement(tmp_path):
    case(tmp_path)
    edit(tmp_path / "before/records.jsonl", status="timeout")
    assert result(tmp_path)["items"][0]["classification"] == "INCOMPARABLE"


def test_late_answer_not_improvement(tmp_path):
    case(tmp_path)
    edit(tmp_path / "after/records.jsonl", latency_ms=70000)
    row = result(tmp_path)["items"][0]
    assert row["after_over_deadline"]
    assert row["classification"] == "WORSENED"


@pytest.mark.parametrize("kind", ["absent", "empty", "evidence_null"])
def test_ungraded_is_unfinalized(tmp_path, kind):
    case(tmp_path)
    path = tmp_path / "after/grades.jsonl"
    if kind == "absent":
        path.unlink()
    elif kind == "empty":
        dump(path, [])
    else:
        edit(path, evidence_score=None)
    r = result(tmp_path)
    assert r["items"][0]["classification"] == "INCOMPARABLE"
    assert r["items"][0]["after_evidence_score"] is None
    assert r["metric_deltas"]["evidence_accuracy"] is None
    if kind != "evidence_null":
        assert r["after"]["metrics"]["answer_accuracy"] is None
        assert r["metric_deltas"]["answer_accuracy"] is None
    else:
        assert r["after"]["metrics"]["evidence_accuracy"] == 0


def test_tradeoff_not_invented_weighted_score(tmp_path):
    case(tmp_path)
    edit(tmp_path / "before/grades.jsonl", answer_score=0)
    miss(tmp_path / "after/records.jsonl")
    row = result(tmp_path)["items"][0]
    assert row["classification"] == "INCOMPARABLE"
    assert row["reason"] == "metric directions conflict"


def test_dataset_mismatch_blocks_direct_comparison(tmp_path):
    case(tmp_path)
    meta = tmp_path / "after/meta.json"
    value = json.loads(meta.read_text())
    value["eval_sha256"] = "f" * 64
    meta.write_text(json.dumps(value))
    r = result(tmp_path)
    assert not r["dataset_comparable"]
    assert r["after"]["dataset"] == "MISMATCH"
    assert r["after"]["metrics"] is None
    assert r["metric_deltas"] == {}
    assert r["items"][0]["after_hit5"] is None


def test_metadata_missing_never_assumed_equal(tmp_path):
    case(tmp_path)
    for side in ("before", "after"):
        (tmp_path / side / "meta.json").unlink()
        (tmp_path / side / "config.yaml").unlink()
    r = result(tmp_path)
    assert not r["dataset_comparable"]
    assert r["before"]["dataset"] == "UNKNOWN"
    assert r["condition_checks"]["config_sha256"] == "UNKNOWN"
    assert r["items"][0]["classification"] == "INCOMPARABLE"


def test_explicit_historical_snapshots_enable_legacy_comparison(tmp_path):
    evaluation = case(tmp_path)
    for side in ("before", "after"):
        (tmp_path / side / "meta.json").unlink()
    r = result(tmp_path, before_eval=evaluation, after_eval=evaluation)
    assert r["dataset_comparable"]
    assert r["condition_checks"]["chunks_sha256"] == "UNKNOWN"


def test_different_snapshot_same_qids_blocks(tmp_path):
    evaluation = case(tmp_path)
    snapshot = tmp_path / "changed.jsonl"
    snapshot.write_bytes(evaluation.read_bytes())
    edit(snapshot, question="Different evaluation question")
    r = result(tmp_path, after_eval=snapshot)
    assert r["after"]["dataset"] == "MISMATCH"


def test_changed_conditions_allow_observation_without_causal_claim(tmp_path):
    case(tmp_path)
    (tmp_path / "after/config.yaml").write_text("name: changed\n")
    edit(
        tmp_path / "after/records.jsonl",
        latency_ms=50,
        llm_calls=[
            dict(
                model="another-synthetic-model",
                purpose="generate",
                input_tokens=20,
                output_tokens=10,
                cost_usd=0.02,
            )
        ],
    )
    r = result(tmp_path)
    assert r["condition_checks"]["config_sha256"] == "DIFFERENT"
    assert r["condition_checks"]["models"] == "DIFFERENT"
    assert r["metric_deltas"]["latency_ms.p95"] == -50
    assert r["metric_deltas"]["tokens.total"] == 15
    assert r["metric_deltas"]["cost_usd.total"] == 0.01
    assert not r["same_conditions_verified"]


@pytest.mark.parametrize("which", ["eval", "records", "grades"])
def test_duplicate_qids_rejected(tmp_path, which):
    evaluation = case(tmp_path)
    path = evaluation if which == "eval" else tmp_path / f"after/{which}.jsonl"
    path.write_bytes(path.read_bytes() * 2)
    with pytest.raises(ValueError, match="duplicate qid"):
        result(tmp_path)


@pytest.mark.parametrize(
    ("file", "changes"),
    [
        ("records", {"qid": "unknown"}),
        ("grades", {"qid": "unknown"}),
        ("grades", {"run_id": "wrong"}),
        ("records", {"git_sha": "wrong"}),
    ],
)
def test_invalid_associations_rejected(tmp_path, file, changes):
    case(tmp_path)
    if file == "records" and "git_sha" in changes:
        meta = tmp_path / "after/meta.json"
        value = json.loads(meta.read_text())
        value["git_sha"] = "synthetic-code"
        meta.write_text(json.dumps(value))
    edit(tmp_path / f"after/{file}.jsonl", **changes)
    with pytest.raises(ValueError):
        result(tmp_path)


@pytest.mark.parametrize("content", ["{broken\n", "[]\n", '{"qid":"only"}\n'])
def test_invalid_jsonl_schema(tmp_path, content):
    case(tmp_path)
    (tmp_path / "after/records.jsonl").write_text(content)
    with pytest.raises(ValueError):
        result(tmp_path)


def test_nonfinite_numbers_rejected(tmp_path):
    case(tmp_path)
    edit(tmp_path / "after/records.jsonl", latency_ms=float("nan"))
    with pytest.raises(ValueError, match="non-finite"):
        result(tmp_path)


def test_empty_evaluation_rejected(tmp_path):
    evaluation = case(tmp_path)
    dump(evaluation, [])
    with pytest.raises(ValueError, match="empty evaluation"):
        result(tmp_path)


def test_grade_without_run_record_rejected(tmp_path):
    evaluation = case(tmp_path)
    first = json.loads(evaluation.read_text(encoding="utf-8").splitlines()[0])
    dump(evaluation, [first, dict(first, qid="Q2")])
    edit(tmp_path / "after/grades.jsonl", qid="Q2")  # 기록은 Q1 뿐인데 채점은 Q2
    with pytest.raises(ValueError, match="grade without"):
        result(tmp_path)


@pytest.mark.parametrize("side", ["before", "after"])
def test_empty_records_are_rejected_like_the_single_run_report(tmp_path, side):
    case(tmp_path)
    (tmp_path / side / "records.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="empty file"):
        result(tmp_path)


def test_empty_after_records_cli_exits_2_without_output(tmp_path):
    evaluation = case(tmp_path)
    (tmp_path / "after/records.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "after/grades.jsonl").write_text("", encoding="utf-8")  # 다른 오류가 먼저 나지 않게
    out = tmp_path / "report"
    argv = ["--eval", str(evaluation), "--before", str(tmp_path / "before")]
    argv += ["--after", str(tmp_path / "after"), "--out", str(out)]
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2 and not out.exists()


@pytest.mark.parametrize("target", ["existing", "before/nested", "inputs/nested", "missing/nested"])
def test_output_protection(tmp_path, target):
    evaluation = case(tmp_path)
    if target == "existing":
        (tmp_path / target).mkdir()
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "--eval",
                str(evaluation),
                "--before",
                str(tmp_path / "before"),
                "--after",
                str(tmp_path / "after"),
                "--out",
                str(tmp_path / target),
            ]
        )
    assert exc.value.code == 2
    assert not (tmp_path / target / "comparison.json").exists()


def test_cli_outputs_and_input_hashes(tmp_path):
    evaluation = case(tmp_path)
    paths = [p for p in tmp_path.rglob("*") if p.is_file()]
    hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    out = tmp_path / "report"
    assert (
        main(
            [
                "--eval",
                str(evaluation),
                "--before",
                str(tmp_path / "before"),
                "--after",
                str(tmp_path / "after"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    assert {p.name for p in out.iterdir()} == {
        "comparison.md",
        "comparison.json",
        "item_deltas.csv",
    }
    r = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    assert r["classification_counts"] == {"UNCHANGED": 1}
    with (out / "item_deltas.csv").open(encoding="utf-8-sig", newline="") as f:
        assert list(csv.DictReader(f))[0]["qid"] == "Q1"
    assert "대회 공식 점수" in (out / "comparison.md").read_text(encoding="utf-8")
    assert "Synthetic response" not in (out / "comparison.json").read_text(encoding="utf-8")
    assert all(hashlib.sha256(p.read_bytes()).hexdigest() == h for p, h in hashes.items())


def test_input_changed_after_read_blocks_output(tmp_path):
    evaluation = case(tmp_path)
    r, inputs = compare(evaluation, tmp_path / "before", tmp_path / "after")
    evaluation.write_bytes(evaluation.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="input changed"):
        write_reports(r, inputs, tmp_path / "report", [])
    assert not (tmp_path / "report").exists()


def test_write_error_cleans_only_created_output(tmp_path, monkeypatch):
    evaluation = case(tmp_path)
    r, inputs = compare(evaluation, tmp_path / "before", tmp_path / "after")
    original = Path.open

    def fail_csv(self, *args, **kwargs):
        if self.name == "item_deltas.csv":
            raise OSError("synthetic disk failure")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_csv)
    with pytest.raises(OSError):
        write_reports(r, inputs, tmp_path / "report", [])
    assert not (tmp_path / "report").exists()
    assert evaluation.exists()


def test_final_stage_and_top_five_match_existing_metrics(tmp_path):
    case(tmp_path)
    hits = [
        dict(
            chunk_id=f"laser_ko:{i}",
            rank=i,
            score=1,
            document_id="laser_ko",
            page_start=1 if i == 6 else 2,
            page_end=1 if i == 6 else 2,
            applicable_models=["HL-L2464DW"],
        )
        for i in range(1, 7)
    ]
    edit(tmp_path / "after/records.jsonl", retrieval={"rerank": hits, "vector": [hits[-1]]})
    r = result(tmp_path)
    assert r["items"][0]["after_hit5"] is False
    assert r["after"]["metrics"]["hit@5"] == 0
    assert r["items"][0]["classification"] == "WORSENED"


@pytest.mark.parametrize("key", ["chunks_sha256", "prompt_sha256"])
def test_changed_data_or_prompt_is_reported(tmp_path, key):
    case(tmp_path)
    path = tmp_path / "after/meta.json"
    meta = json.loads(path.read_text())
    meta[key] = "a" * 64
    path.write_text(json.dumps(meta))
    r = result(tmp_path)
    assert r["condition_checks"][key] == "DIFFERENT"
    assert r["dataset_comparable"] and not r["same_conditions_verified"]


@pytest.mark.parametrize("meta", ["[]", "{broken", '{"eval_sha256":"invalid"}'])
def test_bad_metadata_rejected(tmp_path, meta):
    case(tmp_path)
    (tmp_path / "after/meta.json").write_text(meta)
    with pytest.raises(ValueError):
        result(tmp_path)


def test_unknown_missing_and_both_failures_stay_incomparable(tmp_path):
    case(tmp_path)
    two_items(tmp_path)
    for side in ("before", "after"):
        drop_q1(tmp_path / side)
    r = result(tmp_path)
    q1 = next(row for row in r["items"] if row["qid"] == "Q1")
    assert q1["classification"] == "INCOMPARABLE"
    for side in ("before", "after"):
        assert r[side]["missing_qids"] == ["Q1"]
        assert r[side]["metrics"]["n_missing"] == 1


def test_csv_formula_prefix_escaped(tmp_path):
    evaluation = case(tmp_path)
    for path in [evaluation, *tmp_path.glob("*/records.jsonl"), *tmp_path.glob("*/grades.jsonl")]:
        edit(path, qid="=synthetic")
    r, inputs = compare(
        evaluation,
        tmp_path / "before",
        tmp_path / "after",
        before_eval=evaluation,
        after_eval=evaluation,
    )
    # Old meta hashes intentionally mismatch; formula protection also works for a blocked report.
    write_reports(r, inputs, tmp_path / "report", [])
    with (tmp_path / "report/item_deltas.csv").open(encoding="utf-8-sig", newline="") as f:
        assert list(csv.DictReader(f))[0]["qid"] == "'=synthetic"


def test_library_writer_protects_inputs_even_without_explicit_roots(tmp_path):
    evaluation = case(tmp_path)
    r, inputs = compare(evaluation, tmp_path / "before", tmp_path / "after")
    with pytest.raises(ValueError, match="overlaps"):
        write_reports(r, inputs, tmp_path / "before/nested", [])


# ───────────── 문항별 자원 지표·집계·메타데이터·보고서 구성 ─────────────
def _after_usage(root, latency, calls, **changes):
    edit(root / "after/records.jsonl", latency_ms=latency, llm_calls=calls, **changes)


def _call(tokens_in=10, tokens_out=5, cost=0.01, source="measured"):
    return dict(
        model="synthetic-model",
        purpose="generate",
        input_tokens=tokens_in,
        output_tokens=tokens_out,
        cost_usd=cost,
        latency_ms=1,
        token_source=source,
    )


def test_resource_deltas_are_recorded_but_not_used_for_classification(tmp_path):
    case(tmp_path)
    _after_usage(tmp_path, 300, [_call(20, 20, 0.03)])
    row = result(tmp_path)["items"][0]
    assert (row["delta_latency_ms"], row["delta_tokens"], row["delta_cost_usd"]) == (200, 25, 0.02)
    assert row["classification"] == "UNCHANGED"  # 느려지고 비싸져도 정확도 분류는 바뀌지 않는다


def test_resource_columns_blocked_when_dataset_unverified(tmp_path):
    case(tmp_path)
    (tmp_path / "after/meta.json").unlink()
    row = result(tmp_path)["items"][0]
    assert row["classification"] == "INCOMPARABLE"
    assert row["before_latency_ms"] is None and row["delta_cost_usd"] is None


def test_usage_caveats_for_timeout_and_estimated_tokens(tmp_path):
    case(tmp_path)
    _after_usage(tmp_path, 100, [], status="timeout")
    row = result(tmp_path)["items"][0]
    assert row["classification"] == "WORSENED" and row["usage_caveat"] == "timeout_usage_unknown"
    case_dir = tmp_path / "again"
    case_dir.mkdir()
    case(case_dir)
    _after_usage(case_dir, 100, [_call(source="estimated")])
    assert result(case_dir)["items"][0]["usage_caveat"] == "estimated_usage"


def test_counts_reasons_and_transitions(tmp_path):
    case(tmp_path)
    miss(tmp_path / "after/records.jsonl")
    out = result(tmp_path)
    assert (out["n_items"], out["n_comparable"]) == (1, 1)
    assert out["worsened_qids"] == ["Q1"]
    assert out["status_transitions"] == {"answered -> answered": 1}
    assert out["incomparable_reasons"] == {}
    (tmp_path / "before/meta.json").unlink()
    blocked = result(tmp_path)
    assert blocked["n_comparable"] == 0
    assert blocked["incomparable_reasons"] == {"evaluation identity unverified or mismatched": 1}


def test_direction_columns_separate_retrieval_from_answer_quality(tmp_path):
    case(tmp_path)
    miss(tmp_path / "after/records.jsonl")
    row = result(tmp_path)["items"][0]
    assert (row["hit5_direction"], row["answer_score_direction"]) == ("down", "same")
    assert row["classification"] == "WORSENED"


def test_metadata_presence_is_reported(tmp_path):
    case(tmp_path)
    (tmp_path / "after/meta.json").unlink()
    meta = result(tmp_path)["metadata"]
    assert meta[0]["meta_present"] is True and meta[0]["meta_missing_fields"] == [
        "git_sha",
        "config_name",
    ]
    assert meta[1]["meta_present"] is False and "eval_sha256" in meta[1]["meta_missing_fields"]


def test_markdown_has_required_sections_and_no_body_text(tmp_path):
    case(tmp_path)
    miss(tmp_path / "after/records.jsonl")
    edit(tmp_path / "before/grades.jsonl", answer_score=0.5)  # 검색은 악화, 답변 점수는 개선
    out = tmp_path / "report"
    assert (
        main(
            [
                "--eval",
                str(tmp_path / "inputs/eval.jsonl"),
                "--before",
                str(tmp_path / "before"),
                "--after",
                str(tmp_path / "after"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    text = (out / "comparison.md").read_text(encoding="utf-8")
    for number in "123456":
        assert f"## {number}." in text
    assert "방향이 엇갈린 문항: Q1" in text
    for forbidden in ("Synthetic evaluation", "Synthetic response", "Synthetic fact"):
        assert forbidden not in text
        for name in ("item_deltas.csv", "comparison.json"):
            assert forbidden not in (out / name).read_text(encoding="utf-8-sig")


def test_markdown_blocked_banner_when_identity_unknown(tmp_path):
    case(tmp_path)
    (tmp_path / "before/meta.json").unlink()
    out = tmp_path / "report"
    main(
        [
            "--eval",
            str(tmp_path / "inputs/eval.jsonl"),
            "--before",
            str(tmp_path / "before"),
            "--after",
            str(tmp_path / "after"),
            "--out",
            str(out),
        ]
    )
    text = (out / "comparison.md").read_text(encoding="utf-8")
    assert "점수 변화 비교를 차단했다" in text and "차단됨" in text


# ───────────── PR #64 B 리뷰 반영: 경로 충돌 메시지·Hit@5 진단 목록·종료 코드 ─────────────
def _argv(root, out):
    return [
        "--eval",
        str(root / "inputs/eval.jsonl"),
        "--before",
        str(root / "before"),
        "--after",
        str(root / "after"),
        "--out",
        str(out),
    ]


def test_output_parent_missing_message_is_distinct(tmp_path):
    case(tmp_path)
    r, inputs = compare(tmp_path / "inputs/eval.jsonl", tmp_path / "before", tmp_path / "after")
    out = tmp_path / "no_such_parent" / "report"
    with pytest.raises(ValueError, match="parent directory does not exist") as exc:
        write_reports(r, inputs, out, [])
    assert "overlaps" not in str(exc.value)
    assert "no_such_parent" in str(exc.value) and not out.exists()


def test_output_overlap_message_names_conflicting_path(tmp_path, capsys):
    case(tmp_path)
    before_files = {p: p.read_bytes() for p in (tmp_path / "before").iterdir()}
    with pytest.raises(SystemExit) as exc:
        main(_argv(tmp_path, tmp_path / "before" / "nested"))
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "overlaps protected input path" in err
    assert str((tmp_path / "before").resolve()) in err
    assert "parent directory does not exist" not in err
    assert not (tmp_path / "before" / "nested").exists()
    assert {p: p.read_bytes() for p in (tmp_path / "before").iterdir()} == before_files


def _miss_qid(path, qid):
    """miss() 와 같은 검색 실패를 지정한 문항에만 적용한다."""
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    scratch = path.parent / "_scratch.jsonl"
    dump(scratch, [rows[0]])
    miss(scratch)
    missed = json.loads(scratch.read_text(encoding="utf-8"))["retrieval"]
    scratch.unlink()
    for row in rows:
        if row["qid"] == qid:
            row["retrieval"] = missed
    dump(path, rows)


def test_markdown_lists_hit5_improved_and_worsened_qids(tmp_path):
    case(tmp_path)
    two_items(tmp_path)
    _miss_qid(tmp_path / "before/records.jsonl", "Q1")  # Q1: 개선(실패→적중)
    _miss_qid(tmp_path / "after/records.jsonl", "Q2")  # Q2: 악화(적중→실패)
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    assert "진단용 Hit@5 개선 문항: Q1" in text
    assert "진단용 Hit@5 악화 문항: Q2" in text
    for forbidden in ("Synthetic evaluation", "Synthetic response", "Synthetic fact"):
        assert forbidden not in text


def test_markdown_hit5_diagnostic_none_when_no_change(tmp_path):
    case(tmp_path)
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    assert "진단용 Hit@5 개선 문항: 없음" in text and "진단용 Hit@5 악화 문항: 없음" in text


def test_hit5_diagnostic_does_not_make_ungraded_item_improved(tmp_path):
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    (tmp_path / "after/grades.jsonl").unlink()  # after 미채점
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    r = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    assert r["items"][0]["classification"] == "INCOMPARABLE"
    assert "진단용 Hit@5 개선 문항: Q1" in text  # 진단 목록에는 보이지만
    assert "개선 1 /" not in text and "악화 문항: 없음" in text  # 분류 개선으로 세지 않는다


def test_hit5_diagnostic_omitted_when_dataset_not_verified(tmp_path):
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    (tmp_path / "before/meta.json").unlink()  # 평가셋 동일성 확인 불가
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    assert "진단용 Hit@5" not in (out / "comparison.md").read_text(encoding="utf-8")


def test_hit5_diagnostic_excludes_undetermined_hit5(tmp_path):
    case(tmp_path)
    two_items(tmp_path)
    drop_q1(tmp_path / "after")  # Q1 기록 누락 → Hit@5 미확정
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    r = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    q1 = r["items"][0]
    assert q1["qid"] == "Q1" and q1["after_status"] == "missing"
    lines = [x for x in text.splitlines() if x.startswith("- 진단용 Hit@5")]
    assert len(lines) == 2 and all("Q1" not in x for x in lines)


@pytest.mark.parametrize("kind", ["mismatch", "unknown"])
def test_dataset_not_comparable_exits_zero_with_flag_false(tmp_path, kind):
    case(tmp_path)
    if kind == "mismatch":
        meta = tmp_path / "after/meta.json"
        value = json.loads(meta.read_text())
        value["eval_sha256"] = "f" * 64
        meta.write_text(json.dumps(value))
    else:
        (tmp_path / "before/meta.json").unlink()
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0  # 종료 코드 0 은 '비교 가능'을 뜻하지 않는다.
    assert json.loads((out / "comparison.json").read_text("utf-8"))["dataset_comparable"] is False


@pytest.mark.parametrize("target", ["after", "inputs", "snapshots"])
def test_output_overlap_identifies_each_protected_input(tmp_path, capsys, target):
    evaluation = case(tmp_path)
    argv = _argv(tmp_path, tmp_path / target / "report")
    if target == "snapshots":
        folder = tmp_path / target
        folder.mkdir()
        snapshot = folder / "historical.jsonl"
        snapshot.write_bytes(evaluation.read_bytes())
        argv += ["--before-eval", str(snapshot)]
    paths = [p for p in tmp_path.rglob("*") if p.is_file()]
    original = {p: p.read_bytes() for p in paths}
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "output overlaps protected input path" in err
    assert str((tmp_path / target).resolve()) in err
    assert not (tmp_path / target / "report").exists()
    assert all(p.read_bytes() == content for p, content in original.items())


def test_existing_output_collision_names_path_and_preserves_files(tmp_path, capsys):
    case(tmp_path)
    out = tmp_path / "existing-report"
    out.mkdir()
    previous = out / "comparison.md"
    previous.write_text("Previous synthetic report", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(_argv(tmp_path, out))
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "output must be a new directory" in err and str(out) in err
    assert previous.read_text(encoding="utf-8") == "Previous synthetic report"
    assert list(out.iterdir()) == [previous]


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize("status", ["retrieval_error", "generation_error", "timeout"])
def test_hit5_diagnostic_excludes_execution_failures(tmp_path, side, status):
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    edit(tmp_path / side / "records.jsonl", status=status)
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    diagnostic = [line for line in text.splitlines() if line.startswith("- 진단용 Hit@5")]
    assert len(diagnostic) == 2
    assert all("Q1" not in line for line in diagnostic)
    report = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    assert report["items"][0]["classification"] != "IMPROVED"


# ───────────── PR #64 C 리뷰(P2): 기한 초과 문항은 진단용 Hit@5 목록에서 제외 ─────────────
def _diag_lines(text):
    return [line for line in text.splitlines() if line.startswith("- 진단용 Hit@5")]


def _run_cli(tmp_path):
    out = tmp_path / "report"
    assert main(_argv(tmp_path, out)) == 0
    text = (out / "comparison.md").read_text(encoding="utf-8")
    report = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
    return text, report


def test_late_after_answer_not_listed_as_hit5_improvement(tmp_path):
    # C 재현: before 검색 실패, after 정답 쪽 1위·answered 이지만 61초.
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    edit(tmp_path / "after/records.jsonl", latency_ms=61000, status="answered")
    text, report = _run_cli(tmp_path)
    row = report["items"][0]
    assert row["hit5_direction"] == "up"  # 원값은 그대로 기록
    assert row["after_over_deadline"] is True and row["after_status"] == "answered"
    assert row["classification"] == "WORSENED"  # 기존 판정 규칙 유지
    diagnostic = _diag_lines(text)
    assert len(diagnostic) == 2 and all("Q1" not in line for line in diagnostic)
    assert "진단용 Hit@5 개선 문항: 없음" in text
    assert "- 악화 문항: Q1" in text  # 2절 분류 목록의 악화는 유지


@pytest.mark.parametrize(
    ("late_side", "change"),
    [
        ("before", "improved"),  # before 가 늦음 + Hit@5 개선
        ("before", "worsened"),  # before 가 늦음 + Hit@5 악화
        ("after", "worsened"),  # after 가 늦음 + Hit@5 악화
    ],
)
def test_hit5_diagnostic_excludes_late_runs_on_either_side(tmp_path, late_side, change):
    case(tmp_path)
    if change == "improved":
        miss(tmp_path / "before/records.jsonl")
    else:
        miss(tmp_path / "after/records.jsonl")
    edit(tmp_path / late_side / "records.jsonl", latency_ms=61000)
    text, report = _run_cli(tmp_path)
    row = report["items"][0]
    assert row[f"{late_side}_over_deadline"] is True
    assert row["hit5_direction"] == ("up" if change == "improved" else "down")
    diagnostic = _diag_lines(text)
    assert len(diagnostic) == 2 and all("Q1" not in line for line in diagnostic)


def test_hit5_diagnostic_keeps_on_time_runs_including_exact_deadline(tmp_path):
    # 정상 실행(기한 이내)은 기존대로 개선·악화 목록에 남는다. 60,000ms 는 초과가 아니다(metrics: > timeout_ms).
    case(tmp_path)
    two_items(tmp_path)
    _miss_qid(tmp_path / "before/records.jsonl", "Q1")  # Q1 개선
    _miss_qid(tmp_path / "after/records.jsonl", "Q2")  # Q2 악화
    for side in ("before", "after"):
        path = tmp_path / side / "records.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        for row in rows:
            row["latency_ms"] = 60000
        dump(path, rows)
    text, report = _run_cli(tmp_path)
    assert not any(i["before_over_deadline"] or i["after_over_deadline"] for i in report["items"])
    assert "진단용 Hit@5 개선 문항: Q1" in text
    assert "진단용 Hit@5 악화 문항: Q2" in text


def test_late_item_does_not_hide_other_items_in_diagnostic(tmp_path):
    # 늦은 문항(Q1)만 제외되고 정상 문항(Q2)은 목록에 남는다. 분류 규칙은 그대로.
    case(tmp_path)
    two_items(tmp_path)
    _miss_qid(tmp_path / "before/records.jsonl", "Q1")
    _miss_qid(tmp_path / "before/records.jsonl", "Q2")
    path = tmp_path / "after/records.jsonl"
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["qid"] == "Q1":
            row["latency_ms"] = 61000
    dump(path, rows)
    text, report = _run_cli(tmp_path)
    by_qid = {item["qid"]: item for item in report["items"]}
    assert by_qid["Q1"]["classification"] == "WORSENED"
    assert "진단용 Hit@5 개선 문항: Q2" in text
    assert "Q1" not in "".join(_diag_lines(text))


def test_hit5_diagnostic_omitted_for_dataset_mismatch_even_with_hit5_change(tmp_path):
    # 평가셋 SHA 불일치: 진단 목록 자체를 출력하지 않고 JSON 은 comparable=false.
    case(tmp_path)
    miss(tmp_path / "before/records.jsonl")
    meta = tmp_path / "after/meta.json"
    value = json.loads(meta.read_text(encoding="utf-8"))
    value["eval_sha256"] = "f" * 64
    meta.write_text(json.dumps(value), encoding="utf-8")
    text, report = _run_cli(tmp_path)
    assert report["dataset_comparable"] is False
    assert report["items"][0]["classification"] == "INCOMPARABLE"
    assert "진단용 Hit@5" not in text
