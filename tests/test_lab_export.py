import csv
import json
import signal

import pytest
from lab_helpers import cfg, no_network, quiet  # noqa: F401

from brag.evaluate.lab import export as exp
from brag.evaluate.lab.adapters.mock import MockAdapter
from brag.evaluate.lab.config import MockProfile, StopConditions
from brag.evaluate.lab.engine import IntegrityError, resume_run, start_run
from brag.evaluate.lab.export import _cell, export_all, summarize, verify_export
from brag.evaluate.lab.storage import LockedError, RunLock, Store

FILES = [
    "exam.jsonl",
    "gold.jsonl",
    "responses.jsonl",
    "grades.jsonl",
    "wrong_answers.csv",
    "partial_answers.csv",
    "review_required.csv",
    "error_analysis.json",
    "token_usage.csv",
    "run_manifest.json",
    "checkpoint.json",
    "report.md",
    "state.sqlite",
]


def go(tmp_path, c, stop=None, adapter=None):
    return start_run(c, stop, adapter, emit=quiet, base_dir=tmp_path)


def rows(p):
    with p.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def jl(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def test_all_artifacts_and_consistency(tmp_path):
    c = cfg(seed=11, mock=MockProfile(partial=10, wrong=10, review=10, timeout=5))
    out = go(tmp_path, c).out_dir
    for f in FILES:
        assert (out / f).exists(), f
    s = Store(out)
    summ = summarize(s)
    s.close()
    assert summ["executed"] == 30 and summ["is_complete"]
    assert len(rows(out / "wrong_answers.csv")) == summ["outcomes"]["WRONG"]
    assert len(rows(out / "partial_answers.csv")) == summ["outcomes"]["PARTIAL"]
    assert len(rows(out / "review_required.csv")) == summ["outcomes"]["REVIEW_REQUIRED"]
    grades = jl(out / "grades.jsonl")
    assert len(grades) == 30
    assert sum(1 for g in grades if g["outcome"] == "TIMEOUT") == summ["timeout"]
    ea = json.loads((out / "error_analysis.json").read_text(encoding="utf-8"))
    assert ea["inferred_causes"] == "not_assessed" and "Mock" in ea["disclaimer"]


def test_csv_has_utf8_bom_for_excel(tmp_path):
    out = go(tmp_path, cfg(mock=MockProfile(wrong=50))).out_dir
    raw = (out / "wrong_answers.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw


def test_manifest_fields_and_usage_separation(tmp_path):
    out = go(tmp_path, cfg(token_budget=5000, repeat=3)).out_dir
    m = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
    for k in (
        "run_id", "batch_id", "status", "started_at", "ended_at", "git", "python", "lab_version",
        "versions", "code", "adapter", "seed", "rounds", "config", "planned_questions",
        "difficulty_distribution", "category_distribution", "exam_sha256", "gold_sha256",
        "config_sha256", "results_digest", "real_usage", "synthetic_usage", "mock", "stop_reason",
        "resume_count", "stop_policy",
    ):  # fmt: skip
        assert k in m, k
    assert m["mock"] is True and m["real_usage"] == {
        "api_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
    }
    assert m["synthetic_usage"]["tokens_estimated"] > 0
    assert m["token_budget"] == {"value": 5000, "enforced": False}
    assert m["planned_questions"] == 90
    tok = rows(out / "token_usage.csv")
    assert {t["kind"] for t in tok} == {"mock"} and all(t["real_input_tokens"] == "0" for t in tok)
    assert "Mock 평가 결과" in (out / "report.md").read_text(encoding="utf-8")


def test_interrupted_run_exports_partial(tmp_path):
    out = go(tmp_path, cfg(), StopConditions(stop_after=7)).out_dir
    m = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
    assert m["status"] == "stopped_early" and m["stop_reason"]
    assert len(jl(out / "grades.jsonl")) == 7
    assert "미실행 23" in (out / "report.md").read_text(encoding="utf-8")


def test_export_refuses_when_gold_file_tampered(tmp_path):
    out = go(tmp_path, cfg()).out_dir
    g = out / "gold.jsonl"
    g.write_text(g.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(IntegrityError):
        export_all(out)
    assert g.read_text(encoding="utf-8").endswith(" ")  # 덮어쓰지 않음


def test_csv_formula_injection_neutralised():
    assert _cell("=1+1").startswith("'") and _cell("@x").startswith("'") and _cell("ok") == "ok"


def test_sigint_handled_as_safe_interrupt(tmp_path):
    c = cfg()

    class Interrupter(MockAdapter):
        def answer(self, q, attempt):
            if q.qid == "Q004":
                signal.raise_signal(signal.SIGINT)  # Ctrl+C 와 동일 경로
            return super().answer(q, attempt)

    r = go(tmp_path, c, adapter=Interrupter(c.mock, c.seed))
    assert r.status == "interrupted"
    s = Store(r.out_dir)
    assert len(s.done_keys()) == 4
    s.close()


# ── D-09 원자적 export·완료 판별 ──────────────────────────────────────────


def test_export_manifest_complete_with_hashes_and_counts(tmp_path):
    out = go(tmp_path, cfg()).out_dir
    em = json.loads((out / exp.EXPORT_MANIFEST).read_text(encoding="utf-8"))
    assert em["state"] == "complete" and em["executed"] == 30 and em["planned"] == 30
    assert (
        em["files"]["grades.jsonl"]["records"] == 30 and em["files"]["exam.jsonl"]["records"] == 30
    )
    assert verify_export(out)["state"] == "complete"
    assert not list(out.glob(".export-*"))  # 임시 폴더 정리


def test_verify_export_states(tmp_path):
    assert verify_export(tmp_path)["state"] == "missing"
    c = cfg()
    out = go(tmp_path, c, StopConditions(stop_after=5)).out_dir
    assert verify_export(out)["state"] == "complete"
    resume_run(
        c.run_id, emit=quiet, base_dir=tmp_path
    )  # DB 가 앞서가면 이전 export 는 stale 이 아님: 재개가 export 갱신
    assert verify_export(out)["state"] == "complete"
    # 외부 수정 → corrupt
    (out / "grades.jsonl").write_text("x\n", encoding="utf-8")
    assert verify_export(out) == {
        "state": "corrupt",
        "generation": verify_export(out)["generation"],
        "file": "grades.jsonl",
    }
    export_all(out)
    assert verify_export(out)["state"] == "complete"
    # DB 만 앞서간 경우(export 없이 기록 추가) → stale
    s = Store(out)
    s.set_meta("status", "interrupted")
    s.close()
    assert verify_export(out)["state"] == "stale"


def test_interrupted_publish_is_not_mistaken_for_complete(tmp_path, monkeypatch):
    c = cfg()
    out = go(tmp_path, c, StopConditions(stop_after=5)).out_dir
    old_gen = verify_export(out)["generation"]
    s = Store(out)
    s.close()
    calls = {"n": 0}
    real = exp._replace

    def dying(src, dst):
        calls["n"] += 1
        if calls["n"] == 4:
            raise OSError("simulated crash during publish")
        return real(src, dst)

    monkeypatch.setattr(exp, "_replace", dying)
    with pytest.raises(OSError):
        export_all(out)
    v = verify_export(out)
    assert v["state"] == "in_progress" and v["generation"] != old_gen  # 일부 파일만 새 것
    assert list(out.glob(".export-*"))  # 남은 임시물
    monkeypatch.setattr(exp, "_replace", real)
    export_all(out)  # 안전한 재생성
    assert verify_export(out)["state"] == "complete" and not list(out.glob(".export-*"))


def test_export_reads_one_consistent_snapshot_even_if_db_changes_midway(tmp_path, monkeypatch):
    c = cfg()
    out = go(tmp_path, c, StopConditions(stop_after=5)).out_dir
    other = Store(out)
    real_collect = exp.collect
    state = {"done": False}

    def collect_and_write(store):
        r = real_collect(store)
        if not state["done"]:  # 스냅샷 도중 다른 연결이 문항을 하나 더 커밋
            state["done"] = True
            from brag.evaluate.lab.contracts import AdapterResponse, Grade, Outcome

            qid = "Q006"
            g = Grade(qid, 0, Outcome.CORRECT, None, "answered", True, 1, 1, True, "")
            other.record_item(
                0, qid, [{"attempt": 0, "status": "ok"}], AdapterResponse(answer="a"), g
            )
        return r

    monkeypatch.setattr(exp, "collect", collect_and_write)
    export_all(out)
    other.close()
    em = json.loads((out / exp.EXPORT_MANIFEST).read_text(encoding="utf-8"))
    man = json.loads((out / "run_manifest.json").read_text(encoding="utf-8"))
    assert len(jl(out / "grades.jsonl")) == em["executed"] == 5  # 파일·manifest 모두 같은 시점(5건)
    assert man["results_digest"] == em["results_digest"]
    monkeypatch.undo()
    assert verify_export(out)["state"] == "stale"  # DB 는 6건 → 오래된 export 로 판별


def test_concurrent_exports_are_serialized(tmp_path):
    out = go(tmp_path, cfg()).out_dir
    with RunLock(out / "export.lock"), pytest.raises(LockedError):
        export_all(out)


def test_export_allowed_while_run_lock_is_held(tmp_path):
    out = go(tmp_path, cfg(), StopConditions(stop_after=3)).out_dir
    with RunLock(out / "run.lock"):  # 다른 프로세스가 실행 중인 상황
        export_all(out)
    assert verify_export(out)["state"] == "complete"
