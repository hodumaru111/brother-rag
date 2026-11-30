"""NF-2: 검증된 Export 소비 계약 (`read_verified_export`). 불완전·혼합·손상 Export 는 정상 결과로 소비되지 않는다."""

import hashlib
import json
import shutil
import threading

import pytest
from lab_helpers import cfg, no_network, quiet  # noqa: F401

from brag.evaluate.lab import export as exp
from brag.evaluate.lab.config import StopConditions
from brag.evaluate.lab.engine import resume_run, start_run
from brag.evaluate.lab.export import (
    EXPORT_MANIFEST,
    ExportNotConsumable,
    _manifest_digest,
    export_all,
    read_verified_export,
    verify_export,
)
from brag.evaluate.lab.storage import Store


def go(tmp_path, stop=None, run_id="t1"):
    return start_run(cfg(run_id), stop, None, emit=quiet, base_dir=tmp_path).out_dir


def mf(out):
    return json.loads((out / EXPORT_MANIFEST).read_text(encoding="utf-8"))


def put_mf(out, m, rehash=True):
    if rehash:
        m["manifest_sha256"] = _manifest_digest(m)
    (out / EXPORT_MANIFEST).write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")


def blocked(out, state, **kw):
    with pytest.raises(ExportNotConsumable) as e:
        read_verified_export(out, retries=1, **kw)
    assert e.value.state == state, (e.value.state, e.value.detail)
    return e.value


def test_complete_export_is_consumable_and_returns_the_verified_bytes(tmp_path):
    out = go(tmp_path)
    ve = read_verified_export(out)
    assert ve.freshness == "current" and ve.manifest["state"] == "complete"
    assert ve.manifest["contract_version"] == "export-2" and ve.manifest["run_id"] == out.name
    assert set(ve.files) == set(ve.manifest["required_files"]) and len(ve.files) == 11
    assert len(ve.jsonl("grades.jsonl")) == 30
    for name, data in ve.files.items():  # 반환 바이트 = 매니페스트가 약속한 바이트
        assert exp._digest(name, data) == ve.manifest["files"][name]["sha256"]
    snap = ve.manifest["db_snapshot"]
    assert (
        snap["executed"] == 30
        and snap["status"] == "completed"
        and len(snap["code_fingerprint"]) == 64
    )
    assert verify_export(out)["state"] == "complete"


def test_in_progress_is_not_consumable(tmp_path, monkeypatch):
    out = go(tmp_path, StopConditions(stop_after=5))
    calls = {"n": 0}
    real = exp._replace

    def dying(src, dst):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("crash")
        return real(src, dst)

    monkeypatch.setattr(exp, "_replace", dying)
    with pytest.raises(OSError):
        export_all(out)
    monkeypatch.undo()
    blocked(out, "in_progress")
    assert verify_export(out)["state"] == "in_progress"
    export_all(out)  # 재생성 후 정상 소비
    assert read_verified_export(out).freshness == "current"


def test_missing_file_blocked(tmp_path):
    out = go(tmp_path)
    (out / "report.md").unlink()
    e = blocked(out, "corrupt")
    assert e.file == "report.md" and verify_export(out) == {
        "state": "corrupt",
        "generation": e.generation,
        "file": "report.md",
    }


def test_hash_mismatch_blocked(tmp_path):
    out = go(tmp_path)
    p = out / "grades.jsonl"
    p.write_bytes(p.read_bytes() + b"\n")
    assert blocked(out, "corrupt").file == "grades.jsonl"


def test_record_count_mismatch_blocked_even_when_manifest_is_rehashed(tmp_path):
    out = go(tmp_path)
    m = mf(out)
    m["files"]["grades.jsonl"]["records"] = (
        29  # 매니페스트 자체 해시까지 다시 맞춰도 레코드 수가 다르면 차단
    )
    put_mf(out, m)
    e = blocked(out, "corrupt")
    assert "레코드" in e.detail and e.file == "grades.jsonl"


def test_edited_manifest_without_rehash_blocked(tmp_path):
    out = go(tmp_path)
    m = mf(out)
    m["executed"] = 1
    put_mf(out, m, rehash=False)
    assert "자체 해시" in blocked(out, "corrupt").detail


def test_required_file_list_must_match(tmp_path):
    out = go(tmp_path)
    m = mf(out)
    m["required_files"] = [x for x in m["required_files"] if x != "report.md"]
    put_mf(out, m)
    assert "필수 파일" in blocked(out, "corrupt").detail


def test_old_contract_version_blocked(tmp_path):
    out = go(tmp_path)
    m = mf(out)
    m["contract_version"] = "export-1"
    put_mf(out, m)
    assert "계약 버전" in blocked(out, "corrupt").detail


def test_mixed_generation_files_blocked(tmp_path):
    c = cfg("mix")
    out = start_run(c, StopConditions(stop_after=5), emit=quiet, base_dir=tmp_path).out_dir
    old = {
        n: (out / n).read_bytes() for n in ("grades.jsonl", "run_manifest.json", "responses.jsonl")
    }
    resume_run("mix", emit=quiet, base_dir=tmp_path)  # 새 세대(30건)
    assert read_verified_export(out).freshness == "current"
    for name in old:  # 세대 A 의 파일 하나를 세대 B 세트에 섞는다
        cur = (out / name).read_bytes()
        (out / name).write_bytes(old[name])
        e = blocked(out, "corrupt")
        assert e.file == name, (name, e.detail)
        (out / name).write_bytes(cur)
    assert read_verified_export(out).freshness == "current"  # 복원하면 다시 정상


def test_export_copied_to_another_run_folder_is_rejected(tmp_path):
    out = go(tmp_path)
    other = tmp_path / "other_run"
    shutil.copytree(out, other, ignore=shutil.ignore_patterns("*.lock"))
    assert "run_id" in blocked(other, "corrupt").detail


def test_stale_snapshot_is_distinct_from_corrupt(tmp_path):
    out = go(tmp_path, StopConditions(stop_after=5))
    s = Store(out)
    s.set_meta("status", "interrupted")  # DB 가 export 이후 앞서간 상황
    s.close()
    ve = read_verified_export(out)  # 기본: 소비 가능하지만 stale 로 표시
    assert ve.freshness == "stale" and verify_export(out)["state"] == "stale"
    blocked(out, "stale", require_current=True)
    export_all(out)
    assert read_verified_export(out, require_current=True).freshness == "current"


def test_missing_export_state(tmp_path):
    out = go(tmp_path)
    (out / EXPORT_MANIFEST).unlink()
    blocked(out, "missing")
    assert verify_export(out) == {"state": "missing"}


def test_publish_during_verification_is_detected_and_retried(tmp_path, monkeypatch):
    out = go(tmp_path)
    real = exp._read_file
    state = {"done": False}

    def read_and_republish(p):
        data = real(p)
        if p.name == "grades.jsonl" and not state["done"]:
            state["done"] = True
            export_all(out)  # 검증 도중 다른 프로세스가 새 세대를 게시
        return data

    monkeypatch.setattr(exp, "_read_file", read_and_republish)
    ve = read_verified_export(out)  # 한 번 실패(changed) 후 재시도로 일관된 새 세대를 반환
    assert state["done"]
    for name, data in ve.files.items():
        assert exp._digest(name, data) == ve.manifest["files"][name]["sha256"]
    with pytest.raises(ExportNotConsumable) as e:  # 재시도 없이 한 번만 보면 changed
        state["done"] = False
        read_verified_export(out, retries=1)
    assert e.value.state == "changed"


def test_file_changed_between_verification_and_use_cannot_leak_into_result(tmp_path):
    out = go(tmp_path)
    ve = read_verified_export(out)
    (out / "grades.jsonl").write_text("tampered\n", encoding="utf-8")  # 검증 이후 디스크 변경
    assert (
        hashlib.sha256(ve.files["grades.jsonl"]).hexdigest()
        == ve.manifest["files"]["grades.jsonl"]["sha256"]
    )
    assert (
        len(ve.jsonl("grades.jsonl")) == 30
    )  # 반환된 바이트는 검증 시점 그대로(디스크를 다시 열지 않음)
    blocked(out, "corrupt")  # 이후의 새 소비는 차단


def test_concurrent_publish_and_read_never_returns_a_mixed_set(tmp_path):
    out = go(tmp_path, StopConditions(stop_after=5))
    stop = threading.Event()
    errs = []

    def publisher():
        try:
            for _ in range(40):
                export_all(out)
        except Exception as e:  # noqa: BLE001
            errs.append(e)
        finally:
            stop.set()

    t = threading.Thread(target=publisher)
    t.start()
    ok = bad = 0
    while not stop.is_set() or ok == 0:
        try:
            ve = read_verified_export(out, retries=20, wait=0.01)
        except ExportNotConsumable as e:
            assert e.state in ("in_progress", "changed", "corrupt"), e.state
            bad += 1
            continue
        for name, data in ve.files.items():  # 성공한 소비는 항상 한 세대의 일관된 세트
            assert exp._digest(name, data) == ve.manifest["files"][name]["sha256"]
        rm = json.loads(ve.files["run_manifest.json"])
        assert rm["results_digest"] == ve.manifest["db_snapshot"]["results_digest"]
        ok += 1
    t.join()
    assert not errs and ok > 0


def test_cli_verify_reports_each_state(tmp_path, monkeypatch):
    from lab_helpers import lab_cli, lab_engine

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.setattr(lab_cli, "find_repo_root", lambda: root)
    monkeypatch.setattr(lab_engine, "find_repo_root", lambda: root)
    assert lab_cli.main(["run", "--run-id", "v1", "--stop-after", "3"]) == 0
    assert lab_cli.main(["export", "--run-id", "v1", "--verify"]) == 0
    out = root / "runs" / "evaluation_lab" / "v1"
    (out / "grades.jsonl").write_text("x\n", encoding="utf-8")
    assert lab_cli.main(["export", "--run-id", "v1", "--verify"]) == 1


def test_windows_sharing_violation_is_transient_not_missing(tmp_path, monkeypatch):
    """게시 교체 순간의 PermissionError 를 '파일 없음(missing)'으로 오분류하지 않는다(동시성 테스트가 발견한 결함의 직접 회귀)."""
    out = go(tmp_path)
    real = exp._read_file.__globals__["Path"].read_bytes
    state = {"n": 0}

    def flaky(self, *a, **k):
        if self.name == EXPORT_MANIFEST and state["n"] < 1:
            state["n"] += 1
            raise PermissionError("sharing violation")
        return real(self, *a, **k)

    monkeypatch.setattr(exp.Path, "read_bytes", flaky)
    e = blocked(out, "changed")  # 재시도 없이 한 번 보면 일시 오류(missing 아님)
    assert "PermissionError" in e.detail
    state["n"] = 0
    assert (
        read_verified_export(out, retries=3, wait=0.0).freshness == "current"
    )  # 재시도하면 정상 소비
