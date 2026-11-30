# ruff: noqa: F811  (pytest fixture 를 import 해 인자로 쓰는 관용 패턴)
"""NF-3: legacy(schema v1) run 은 작업별 명확한 메시지로 차단되고 원본 파일은 읽기만 한다(어떤 파일도 만들거나 바꾸지 않음)."""

import hashlib
import pathlib
import shutil
import sqlite3

import pytest
from lab_helpers import cfg, fake_repo, no_network, quiet  # noqa: F401

from brag.evaluate.lab.cli import main
from brag.evaluate.lab.engine import start_run
from brag.evaluate.lab.storage import LegacyRunError, Store, is_legacy_run

REAL_V1 = pathlib.Path(__file__).resolve().parents[1] / "runs" / "evaluation_lab" / "i1-quick"


def snapshot(d):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(d.iterdir())
        if p.is_file()
    }


def make_legacy(d):
    """v1 형태: meta 는 있으나 schema_version 이 없는 DB(WAL 모드, 정상 종료로 -wal 없음)."""
    d.mkdir(parents=True)
    con = sqlite3.connect(d / "state.sqlite")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    con.execute("INSERT INTO meta VALUES('status', '\"completed\"')")
    con.commit()
    con.close()
    (d / "report.md").write_text("old report\n", encoding="utf-8")
    return d


@pytest.fixture
def legacy(fake_repo):
    return make_legacy(fake_repo / "runs" / "evaluation_lab" / "old1")


@pytest.mark.parametrize(
    "argv,word",
    [
        (["status", "--run-id", "old1"], "상태 조회"),
        (["resume", "--run-id", "old1"], "재개"),
        (["export", "--run-id", "old1"], "Export"),
        (["export", "--run-id", "old1", "--verify"], "Export"),
    ],
)
def test_each_command_gets_its_own_legacy_message_and_nothing_is_written(
    legacy, capsys, argv, word
):
    before = snapshot(legacy)
    assert main(argv) == 3  # 기존 종료 코드(호환성 차단) 유지
    err = capsys.readouterr().err
    assert "legacy" in err and word in err and "지원하지 않습니다" in err
    assert "원본 산출물은 변경되지 않았습니다" in err
    if word != "재개":
        assert "재개 차단" not in err  # NF-3: 요청과 무관한 '재개 차단' 문구 제거
    assert (
        snapshot(legacy) == before
    )  # 파일 추가·변경 없음(run.lock/export.lock/-wal/-shm 도 생기지 않음)
    assert sorted(p.name for p in legacy.iterdir()) == sorted(before)


def test_api_level_guards_do_not_create_side_files(legacy):
    from brag.evaluate.lab.engine import resume_run
    from brag.evaluate.lab.export import export_all

    before = sorted(p.name for p in legacy.iterdir())
    assert is_legacy_run(legacy)
    for fn in (lambda: Store(legacy), lambda: export_all(legacy)):
        with pytest.raises(LegacyRunError):
            fn()
    with pytest.raises(LegacyRunError):
        resume_run("old1", emit=quiet, base_dir=legacy.parent)
    assert sorted(p.name for p in legacy.iterdir()) == before


def test_current_run_is_never_mistaken_for_legacy_even_with_uncheckpointed_wal(tmp_path):
    out = start_run(cfg(), emit=quiet, base_dir=tmp_path).out_dir
    assert not is_legacy_run(out)
    w = Store(out)  # 열린 쓰기 연결 + 체크포인트 전 WAL
    try:
        w.set_meta("probe", 1)
        assert not is_legacy_run(out)
    finally:
        w.close()


def test_missing_run_is_not_legacy(tmp_path):
    assert not is_legacy_run(tmp_path / "nope")


@pytest.mark.skipif(not REAL_V1.exists(), reason="원본 v1 run(i1)이 없는 환경")
def test_real_v1_copy_is_blocked_without_modification(fake_repo, capsys):
    dst = fake_repo / "runs" / "evaluation_lab" / "i1-quick"
    shutil.copytree(REAL_V1, dst)
    (dst / "run.lock").unlink(missing_ok=True)
    before = snapshot(dst)
    for argv in (["status"], ["resume"], ["export"]):
        assert main([*argv, "--run-id", "i1-quick"]) == 3
    assert snapshot(dst) == before and "legacy" in capsys.readouterr().err


def test_legacy_store_open_never_uses_a_writable_connection(legacy, monkeypatch):
    """legacy 판별은 immutable 읽기 전용 연결로만 한다(쓰기 가능 연결·PRAGMA 로 파일을 건드리지 않음)."""
    from brag.evaluate.lab import storage

    calls = []
    real = sqlite3.connect

    def spy(*a, **k):
        calls.append((a, k))
        return real(*a, **k)

    monkeypatch.setattr(storage.sqlite3, "connect", spy)
    with pytest.raises(LegacyRunError):
        Store(legacy)
    assert calls and all("immutable=1" in str(a[0]) and k.get("uri") for a, k in calls)
