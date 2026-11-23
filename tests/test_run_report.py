"""오프라인 평가 리포트(brag.evaluate.run_report, `python -m brag.evaluate.report --out`) 테스트.

전부 합성 데이터다. 실제 평가 결과·PDF·API 는 쓰지 않는다.
"""

import csv
import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from brag.evaluate import report, run_report
from brag.evaluate.metrics import compute_metrics
from brag.schemas import EvalItem, Grade, LLMCall, RetrievalHit, RunRecord, Status


def _item(qid, category, answerable=True, pages=()):
    base = {
        "qid": qid,
        "question": "q",
        "category": category,
        "answerable": answerable,
        "source": "team",
    }
    if answerable:
        base |= {
            "target_models": ["HL-L2464DW"],
            "key_facts": ["a"],
            "gold_evidence": [{"document_id": "laser_ko", "page": p} for p in pages],
        }
    return EvalItem(**base)


ITEMS = [
    _item("q1", "spec", pages=(10,)),
    _item("q2", "howto", pages=(50,)),
    _item("q3", "compound", pages=(20, 21)),
    _item("q4", "no_evidence", answerable=False),
    _item("q5", "no_evidence", answerable=False),
]


def _hit(page, rank=1):
    return RetrievalHit(
        chunk_id=f"laser_ko:p{page:04d}:0001", rank=rank, score=1.0, document_id="laser_ko",
        page_start=page, page_end=page, applicable_models=["HL-L2464DW"],
    )  # fmt: skip


def _rec(qid, status="answered", pages=(), lat=1000.0, run_id="r1", cost=0.01):
    return RunRecord(
        run_id=run_id, qid=qid, config_name="c", git_sha="x", started_at=datetime(2026, 11, 23),
        latency_ms=lat, status=status, retrieval={"rerank": [_hit(p, i + 1) for i, p in enumerate(pages)]},
        llm_calls=[LLMCall(model="m", purpose="generate", input_tokens=100, output_tokens=20, cost_usd=cost)],
    )  # fmt: skip


RECORDS = [
    _rec("q1", pages=(10,)),  # 정답, 쪽 적중
    _rec("q2", pages=(7,)),  # 답했으나 gold 쪽 못 찾음
    _rec("q3", pages=(20,)),  # gold 2쪽 중 1쪽만 찾음
    _rec("q4", "insufficient_evidence"),  # 근거 없음 문항을 올바르게 거부
    _rec("q5", pages=(1,)),  # 근거 없음 문항에 답함
]
GRADES = [
    Grade(run_id="r1", qid="q1", answer_score=1.0, evidence_score=1.0, grader="a"),
    Grade(run_id="r1", qid="q2", answer_score=0.5, evidence_score=0.0, grader="a"),
    Grade(run_id="r1", qid="q3", answer_score=1.0, evidence_score=0.5, grader="a"),
]


def _write(path, models):
    path.write_text(
        "\n".join(json.dumps(m.model_dump(mode="json"), ensure_ascii=False) for m in models) + "\n",
        encoding="utf-8",
    )
    return path


def _setup(tmp_path, items=ITEMS, records=RECORDS, grades=GRADES):
    e = _write(tmp_path / "eval.jsonl", items)
    r = _write(tmp_path / "records.jsonl", records)
    g = _write(tmp_path / "grades.jsonl", grades) if grades is not None else None
    return e, r, g


def _run(tmp_path, **kw):
    e, r, g = _setup(tmp_path, **kw)
    out = tmp_path / "out"
    code = run_report.generate(e, r, g, out)
    return code, out


def _summary(out):
    return json.loads((out / "summary.json").read_text(encoding="utf-8"))


# ───────────── 정상 실행 · 기존 지표와 일치 ─────────────
def test_normal_run_writes_three_files_and_matches_compute_metrics(tmp_path):
    code, out = _run(tmp_path)
    assert code == 0
    assert sorted(p.name for p in out.iterdir()) == ["items.csv", "report.md", "summary.json"]
    expected = json.loads(json.dumps(compute_metrics(ITEMS, RECORDS, GRADES, k=5)))
    assert _summary(out)["metrics"] == expected  # 지표는 compute_metrics 그대로
    md = (out / "report.md").read_text(encoding="utf-8")
    assert f"{expected['answer_accuracy']:.4f}" in md
    assert "대회 공식 점수·순위가 아니다" in md


def test_answerable_and_no_evidence_are_split_with_their_own_denominators(tmp_path):
    _, out = _run(tmp_path)
    s = _summary(out)
    assert s["by_answerable"]["answerable"]["n_items"] == 3
    assert s["by_answerable"]["no_evidence"]["n_items"] == 2
    assert s["by_answerable"]["no_evidence"]["no_evidence_refusal_rate"] == 0.5
    assert s["by_answerable"]["no_evidence"]["unsupported_answer_rate"] == 0.5
    assert {c: g["n_items"] for c, g in s["by_category"].items()} == {
        "compound": 1, "howto": 1, "no_evidence": 2, "spec": 1,
    }  # fmt: skip
    assert s["lists"]["unsupported_answer"] == ["q5"]


def test_internal_core_and_auxiliary_sections_are_separate(tmp_path):
    _, out = _run(tmp_path)
    md = (out / "report.md").read_text(encoding="utf-8")
    core = md.split("## 1. 내부 핵심 지표")[1].split("## 2. 보조 지표")[0]
    aux = md.split("## 2. 보조 지표")[1].split("## 3.")[0]
    assert "Answer Accuracy" in core and "Evidence Accuracy" in core and "Hit@5" in core
    assert "P50" not in core and "토큰" not in core and "비용" not in core
    assert "P50 / P95" in aux and "토큰" in aux and "비용" in aux and "Answer Accuracy" not in aux


def test_auxiliary_hit_detail_and_item_rows(tmp_path):
    _, out = _run(tmp_path)
    aux = _summary(out)["auxiliary"]
    assert aux["gold_found_distribution"] == {"none": 1, "partial": 1, "all": 1}
    assert aux["complete_hit@5"] == 0.0 and aux["complete_hit_n_multi_gold"] == 1
    rows = {r["qid"]: r for r in csv.DictReader((out / "items.csv").open(encoding="utf-8"))}
    assert rows["q2"]["flags"] == "hit_miss" and rows["q3"]["gold_pages_found"] == "1/2"
    assert rows["q5"]["flags"] == "unsupported_answer" and rows["q4"]["graded"] == "n/a"
    assert rows["q1"]["graded"] == "yes" and rows["q1"]["input_tokens"] == "100"


# ───────────── 미채점 · 누락 · 오류 ─────────────
def test_ungraded_item_makes_answer_accuracy_unconfirmed(tmp_path):
    _, out = _run(tmp_path, grades=GRADES[:2])  # q3 미채점
    s = _summary(out)
    assert s["metrics"]["answer_accuracy"] is None and s["metrics"]["n_ungraded"] == 1
    assert s["metrics"]["answer_accuracy_partial"] is not None  # 참고용으로만 존재
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "| Answer Accuracy | **미확정**" in md and "미채점 1문항" in md
    assert s["lists"]["ungraded"] == ["q3"]


def test_no_grades_file_leaves_answer_accuracy_unconfirmed(tmp_path):
    _, out = _run(tmp_path, grades=None)
    assert _summary(out)["metrics"]["answer_accuracy"] is None
    assert "inputs" in _summary(out) and "grades.jsonl" not in _summary(out)["inputs"]


def test_missing_record_is_scored_per_metrics_rules_but_flagged_at_the_top(tmp_path):
    _, out = _run(tmp_path, records=[r for r in RECORDS if r.qid != "q3"])
    s = _summary(out)
    assert s["integrity"]["status"] == "INCOMPLETE" and s["integrity"]["missing_records"] == ["q3"]
    assert s["metrics"]["n_missing"] == 1 and s["lists"]["missing"] == ["q3"]
    md = (out / "report.md").read_text(encoding="utf-8")
    assert md.index("기록 누락 1문항") < md.index("## 입력 파일")  # 맨 위 경고


def test_error_and_timeout_records_are_listed(tmp_path):
    records = [_rec("q1", "retrieval_error"), _rec("q2", "timeout", lat=61_000.0), *RECORDS[2:]]
    _, out = _run(tmp_path, records=records, grades=GRADES[2:])
    s = _summary(out)
    assert s["lists"]["error"] == ["q1"] and s["lists"]["timeout"] == ["q2"]
    assert s["metrics"]["n_error"] == 1 and s["metrics"]["n_timeout"] == 1


def test_grades_for_unanswered_items_are_reported_as_unused(tmp_path):
    records = [_rec("q1", "retrieval_error"), *RECORDS[1:]]
    _, out = _run(tmp_path, records=records)
    assert _summary(out)["integrity"]["grades_unused"] == ["q1"]


# ───────────── 입력 무결성: 점수를 계산하지 않는다 ─────────────
@pytest.mark.parametrize(
    ("which", "needle"),
    [
        ("items", "평가셋에 qid 중복"),
        ("records", "실행 기록에 qid 중복"),
        ("grades", "채점에 qid 중복"),
    ],
)
def test_duplicate_qid_blocks_scoring(tmp_path, capsys, which, needle):
    kw = {
        "items": [*ITEMS, ITEMS[0]],
        "records": [*RECORDS, RECORDS[0]],
        "grades": [*GRADES, GRADES[0]],
    }
    code, out = _run(tmp_path, **{which: kw[which]})
    assert code == 2 and not out.exists()
    assert needle in capsys.readouterr().out


def test_unknown_qid_blocks_scoring(tmp_path, capsys):
    code, out = _run(
        tmp_path,
        records=[*RECORDS, _rec("zz")],
        grades=[*GRADES, Grade(run_id="r1", qid="yy", answer_score=1, grader="a")],
    )
    text = capsys.readouterr().out
    assert code == 2 and not out.exists()
    assert "평가셋에 없는 qid" in text and "zz" in text and "yy" in text


def test_run_id_mismatch_blocks_scoring(tmp_path, capsys):
    code, out = _run(tmp_path, grades=[Grade(run_id="other", qid="q1", answer_score=1, grader="a")])
    assert code == 2 and not out.exists() and "run_id" in capsys.readouterr().out
    sub = tmp_path / "mixed"
    sub.mkdir()
    code, _ = _run(sub, records=[*RECORDS[:4], _rec("q5", run_id="r2")])
    assert code == 2 and "여러 개 섞임" in capsys.readouterr().out


def test_invalid_json_and_schema_errors_name_the_file_and_record(tmp_path, capsys):
    e, r, g = _setup(tmp_path)
    r.write_text(r.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    assert run_report.generate(e, r, g, tmp_path / "o1") == 2
    assert "records.jsonl:6 JSON 오류" in capsys.readouterr().out
    r.write_text('{"qid": "q1"}\n', encoding="utf-8")
    assert run_report.generate(e, r, g, tmp_path / "o2") == 2
    assert "1번째 레코드 형식 오류" in capsys.readouterr().out
    assert not (tmp_path / "o1").exists() and not (tmp_path / "o2").exists()


@pytest.mark.parametrize("which", ["eval", "records", "grades"])
def test_empty_files_never_produce_scores(tmp_path, capsys, which):
    e, r, g = _setup(tmp_path)
    {"eval": e, "records": r, "grades": g}[which].write_text("", encoding="utf-8")
    out = tmp_path / "out"
    assert run_report.generate(e, r, g, out) == 2
    assert not out.exists()  # summary.json 도 report.md 도 없다 = 점수가 만들어지지 않았다
    assert "비어 있음" in capsys.readouterr().out


def test_missing_input_file_is_reported_not_crashed(tmp_path, capsys):
    e, r, g = _setup(tmp_path)
    assert run_report.generate(e, tmp_path / "none.jsonl", g, tmp_path / "out") == 2
    assert "실행 기록" in capsys.readouterr().out


# ───────────── 출력 경로 보호 ─────────────
def test_output_path_is_protected(tmp_path, capsys):
    e, r, g = _setup(tmp_path)
    full = tmp_path / "full"
    full.mkdir()
    (full / "keep.txt").write_text("KEEP", encoding="utf-8")
    for bad in (
        e,
        full,
        tmp_path / "nope" / "out",
        tmp_path,
    ):  # 기존 파일, 비어 있지 않은 폴더, 없는 상위 폴더, 입력이 있는 폴더
        assert run_report.generate(e, r, g, bad) == 2
    assert (full / "keep.txt").read_text(encoding="utf-8") == "KEEP" and not (
        tmp_path / "nope"
    ).exists()
    assert e.read_text(encoding="utf-8").startswith('{"qid"')
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run_report.generate(e, r, g, empty) == 0  # 빈 폴더는 허용


def test_write_failure_leaves_no_partial_output(tmp_path, monkeypatch, capsys):
    e, r, g = _setup(tmp_path)
    original = Path.open

    def flaky(path, *args, **kwargs):
        if path.name == "items.csv" and args and args[0] == "x":
            raise OSError("disk full")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", flaky)
    out = tmp_path / "out"
    with pytest.raises(OSError, match="disk full"):
        run_report.generate(e, r, g, out)
    assert not out.exists()


# ───────────── 재현성 · 개인정보 · 공식 점수 혼동 방지 ─────────────
def test_inputs_are_hashed_unchanged_and_no_local_paths_leak(tmp_path):
    e, r, g = _setup(tmp_path)
    before = {p: p.read_bytes() for p in (e, r, g)}
    out = tmp_path / "out"
    assert run_report.generate(e, r, g, out) == 0
    assert {p: p.read_bytes() for p in (e, r, g)} == before
    inputs = _summary(out)["inputs"]
    for p in (e, r, g):
        assert inputs[p.name]["sha256"] == hashlib.sha256(before[p]).hexdigest()
    for name in run_report.OUT_FILES:
        assert str(tmp_path) not in (out / name).read_text(encoding="utf-8")


def test_no_official_composite_is_computed(tmp_path):
    _, out = _run(tmp_path)

    def keys(x):
        if isinstance(x, dict):
            for k, v in x.items():
                yield k
                yield from keys(v)

    assert not [
        k for k in keys(_summary(out)) if "composite" in k.lower() or "official" in k.lower()
    ]
    assert (
        "Composite" not in (out / "report.md").read_text(encoding="utf-8").split("## 해석 주의")[0]
    )


# ───────────── 기존 CLI(report.py) ─────────────
def test_legacy_run_option_still_prints_one_row_and_writes_metrics_json(tmp_path, capsys):
    e, r, g = _setup(tmp_path)
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    r.rename(run_dir / "records.jsonl")
    assert report.main(["--run", str(run_dir), "--eval", str(e), "--grades", str(g)]) is None
    assert "| r1 |" in capsys.readouterr().out
    assert json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))["n_items"] == 5


def test_cli_out_option_and_argument_errors(tmp_path):
    e, r, g = _setup(tmp_path)
    out = tmp_path / "cli_out"
    assert (
        report.main(["--eval", str(e), "--records", str(r), "--grades", str(g), "--out", str(out)])
        == 0
    )
    assert (out / "report.md").exists()
    with pytest.raises(SystemExit) as exc:
        report.main(["--eval", str(e), "--out", str(tmp_path / "x")])  # --records·--run 없음
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        report.main(["--eval", str(e)])  # 기존 규칙: --run 필요
    assert exc.value.code == 2


@pytest.mark.parametrize("selected", ["rerank_miss", "rerank_empty", "hybrid_hit"])
def test_hit_scope_uses_final_result_and_retains_existing_metrics(tmp_path, selected):
    both = [_hit(20), _hit(21, 2)]
    retrieval = {
        "rerank_miss": {"vector": both, "rerank": [_hit(7)]},
        "rerank_empty": {"vector": both, "rerank": []},
        "hybrid_hit": {"vector": [_hit(7)], "hybrid": both},
    }[selected]
    record = RunRecord.model_validate(_rec("q3").model_dump() | {"retrieval": retrieval})
    items, records, grades = [ITEMS[2]], [record], [GRADES[2]]
    code, out = _run(tmp_path, items=items, records=records, grades=grades)
    assert code == 0
    summary = _summary(out)
    expected = compute_metrics(items, records, grades)
    assert summary["metrics"] == expected
    hit = int(selected == "hybrid_hit")
    assert expected["hit@5"] == hit
    assert summary["auxiliary"]["complete_hit@5"] == hit
    assert expected["hit@5_by_stage"]["vector"] == 1 - hit
    with (out / "items.csv").open(encoding="utf-8", newline="") as stream:
        assert list(csv.DictReader(stream))[0]["gold_pages_found"] == ("2/2" if hit else "0/2")
    markdown = (out / "report.md").read_text(encoding="utf-8")
    assert "final_hits(rec)가 선택한 최종 검색 결과 기준" in markdown
    assert "단계별 비교는 B의 검색 실험 로그" in markdown
    assert "대회 공식 점수·순위가 아니다" in markdown


def test_cli_help_explains_final_hit_scope(capsys):
    with pytest.raises(SystemExit) as exc:
        report.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "최종 검색 결과 기준" in help_text
    assert "B의 검색 실험 로그" in help_text
    assert "대회 공식 점수 아님" in help_text


@pytest.mark.parametrize("estimated", [False, True])
def test_estimated_usage_labels_do_not_change_metrics(tmp_path, estimated):
    call = (
        RECORDS[0]
        .llm_calls[0]
        .model_copy(
            update={"token_source": "estimated" if estimated else "measured", "cost_usd": 0.0}
        )
    )
    records = [RECORDS[0].model_copy(update={"llm_calls": [call]}), *RECORDS[1:]]
    _, out = _run(tmp_path, records=records)
    assert _summary(out)["metrics"] == compute_metrics(ITEMS, records, GRADES)
    markdown = (out / "report.md").read_text(encoding="utf-8")
    for prefix in ("| 토큰 합계", "| 비용 USD 합계"):
        line = next(line for line in markdown.splitlines() if line.startswith(prefix))
        assert ("추정치 포함" in line) is estimated
        assert ("비용 0은 무료 호출이 아님" in line) is estimated
    with (out / "items.csv").open(encoding="utf-8", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert ("estimated_usage" in row["flags"]) is estimated
    assert _summary(out)["metrics"]["tokens"]["n_estimated_calls"] == int(estimated)


@pytest.mark.parametrize("has_calls", [False, True])
def test_timeout_usage_unknown_is_annotated_without_filling_values(tmp_path, has_calls):
    record = RECORDS[0].model_copy(
        update={"status": Status.TIMEOUT, "llm_calls": RECORDS[0].llm_calls if has_calls else []}
    )
    records = [record, *RECORDS[1:]]
    _, out = _run(tmp_path, records=records)
    assert _summary(out)["metrics"] == compute_metrics(ITEMS, records, GRADES)
    markdown = (out / "report.md").read_text(encoding="utf-8")
    assert "타임아웃에서는 토큰 사용량·비용을 알 수 없어 0으로 기록될 수 있다" in markdown
    assert "기록된 0은 실제 사용량 0의 증거가 아니다" in markdown
    with (out / "items.csv").open(encoding="utf-8", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert ("timeout_usage_unknown" in row["flags"]) is not has_calls
    assert int(row["input_tokens"]) == (100 if has_calls else 0)


def test_documented_output_files_are_git_ignored():
    root = Path(__file__).resolve().parents[1]
    document = (root / "docs/EVAL_REPORT.md").read_text(encoding="utf-8")
    assert "--out runs/<run_id>/report" in document
    assert "--out reports/" not in document
    paths = [f"runs/synthetic-run/report/{name}" for name in run_report.OUT_FILES]
    result = subprocess.run(
        [
            "git",
            "-c",
            f"safe.directory={root.as_posix()}",
            "-C",
            str(root),
            "check-ignore",
            "--stdin",
            "-z",
        ],
        input="\0".join(paths) + "\0",
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.split("\0")[:-1] == paths
    assert "튜터(Runner) 비공개 문항 로그에는 사용하지 않는다" in document


def test_writer_rechecks_directory_after_initial_validation(tmp_path):
    out = tmp_path / "out"
    assert run_report.check_out_dir(out) is None
    out.mkdir()
    keep = out / "keep.txt"
    keep.write_text("KEEP", encoding="utf-8")
    with pytest.raises(ValueError, match="비어 있지"):
        run_report.write_outputs(out, {"report.md": "Synthetic report"})
    assert keep.read_text() == "KEEP"
    assert not (out / "report.md").exists()


def test_writer_never_overwrites_file_created_during_writing(tmp_path, monkeypatch):
    out = tmp_path / "out"
    original = Path.open

    def create_competing_file(path, *args, **kwargs):
        if path.name == "items.csv" and args and args[0] == "x":
            with original(path, "w", encoding="utf-8") as stream:
                stream.write("OTHER WRITER")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", create_competing_file)
    with pytest.raises(FileExistsError):
        run_report.write_outputs(out, {"report.md": "Synthetic report", "items.csv": "new"})
    assert (out / "items.csv").read_text() == "OTHER WRITER"
    assert not (out / "report.md").exists()


def test_c_error_stages_and_sensitive_bodies_are_not_reported(tmp_path):
    cases = [
        ("insufficient_evidence", "out_of_scope"),
        ("insufficient_evidence", "no_chunks"),
        ("generation_error", "format"),
        ("generation_error", "citation"),
        ("timeout", "generate"),
    ]
    records = [
        record.model_copy(
            update={
                "status": Status(status),
                "error_stage": stage,
                "answer": "SYNTHETIC_BODY_DO_NOT_EXPORT",
                "error_message": "SYNTHETIC_ERROR_DO_NOT_EXPORT",
                "llm_calls": [] if status == "timeout" else record.llm_calls,
            }
        )
        for record, (status, stage) in zip(RECORDS, cases, strict=True)
    ]
    _, out = _run(tmp_path, records=records)
    summary = _summary(out)
    assert summary["metrics"] == compute_metrics(ITEMS, records, GRADES)
    assert summary["metrics"]["n_error"] == 2
    assert summary["metrics"]["n_timeout"] == 1
    assert summary["lists"]["false_refusal"] == ["q1", "q2"]
    with (out / "items.csv").open(encoding="utf-8", newline="") as stream:
        assert [row["error_stage"] for row in csv.DictReader(stream)] == [
            stage for _, stage in cases
        ]
    for name in run_report.OUT_FILES:
        text = (out / name).read_text(encoding="utf-8")
        assert "SYNTHETIC_BODY_DO_NOT_EXPORT" not in text
        assert "SYNTHETIC_ERROR_DO_NOT_EXPORT" not in text
