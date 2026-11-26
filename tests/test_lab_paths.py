import os
import sys

import pytest
from lab_helpers import cfg, no_network, quiet  # noqa: F401

from brag.evaluate.lab import paths
from brag.evaluate.lab.config import ConfigError
from brag.evaluate.lab.engine import start_run
from brag.evaluate.lab.paths import (
    PathError,
    create_run_dir,
    default_base,
    trusted_base,
    validate_run_id,
)

WIN = sys.platform == "win32"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "eval").mkdir()
    return root


@pytest.mark.parametrize(
    "rid",
    ["CON", "con", "PRN", "AUX", "NUL", "nul", "COM1", "com9", "LPT1", "lpt9", "aux.txt", "Con.log",
     "nul.tar.gz", "a.nul", "COM¹", "a.", "a ", "a b", "a:b", "a*b", "a?b", "a<b", "a>b", "a|b", 'a"b',
     "a/b", "a\\b", "..", ".", "-lead", ".hidden", "_x", "x" * 65, "", "한글", "a\x00b", "a\nb"],
)  # fmt: skip
def test_invalid_or_reserved_run_ids_blocked(rid):
    with pytest.raises(PathError):
        validate_run_id(rid)


@pytest.mark.parametrize(
    "rid", ["lab-1", "a", "Run_2026.11.25", "x" * 64, "console", "com10", "auxiliary"]
)
def test_valid_run_ids(rid):
    assert validate_run_id(rid) == rid


def test_non_str_run_id_blocked():
    for bad in (None, 5, b"x", ["a"]):
        with pytest.raises(PathError):
            validate_run_id(bad)


def test_reserved_name_blocked_before_any_directory_is_created(repo):
    with pytest.raises(ConfigError):
        start_run(cfg(run_id="NUL"), emit=quiet, repo_root=repo)
    assert not (repo / "runs").exists()  # 검증이 디렉터리 생성보다 먼저


def test_default_base_is_current_worktree_runs(repo):
    assert default_base(repo) == repo / "runs" / "evaluation_lab"
    assert not (repo / "runs").exists()  # 검증만으로는 아무것도 만들지 않는다


def test_run_dir_creation_is_exclusive(repo):
    d = create_run_dir(repo, None, "r1")
    assert d == repo / "runs" / "evaluation_lab" / "r1" and d.is_dir()
    with pytest.raises(FileExistsError):
        create_run_dir(repo, None, "r1")


@pytest.mark.parametrize(
    "raw",
    [
        "\\\\?\\C:\\dev\\x",
        "\\\\.\\C:\\dev\\x",
        "\\\\server\\share\\x",
        "//?/C:/dev/x",
        "relative/path",
        "C:\\a\\..\\b",
    ],
)
def test_trusted_base_rejects_prefixes_and_relative(repo, raw):
    with pytest.raises(PathError):
        trusted_base(repo, raw)


def test_trusted_base_rejects_protected_repo_dirs_and_extended_prefix(repo):
    for sub in ("eval", "data", "configs", "src", "docs", ".git", "tests"):
        with pytest.raises(PathError):
            trusted_base(repo, repo / sub)
    if WIN:  # \\?\ 접두를 붙인 같은 경로(감사 D-01 재현)
        with pytest.raises(PathError):
            trusted_base(repo, "\\\\?\\" + str(repo / "eval"))
    ok = trusted_base(repo, repo / "runs" / "x")
    assert ok == repo / "runs" / "x"


def test_trusted_base_rejects_other_worktree_and_repo(tmp_path, repo):
    other = tmp_path / "other_worktree"
    (other / ".git").mkdir(parents=True)
    (other / "docs").mkdir()
    with pytest.raises(PathError):
        trusted_base(repo, other / "docs")
    with pytest.raises(PathError):
        trusted_base(repo, other)
    plain = tmp_path / "plain_dir"
    assert trusted_base(repo, plain) == plain  # .git 없는 임시 루트는 허용(테스트용)


@pytest.mark.skipif(not WIN, reason="Windows 시스템 디렉터리")
def test_trusted_base_rejects_system_dirs(repo):
    for var in ("SystemRoot", "ProgramFiles"):
        p = os.environ.get(var)
        if p:
            with pytest.raises(PathError):
                trusted_base(repo, os.path.join(p, "Temp"))


@pytest.mark.skipif(not WIN, reason="대소문자 구분 없는 파일시스템")
def test_case_variants_cannot_bypass_protection(repo):
    swapped = str(repo / "EVAL").replace("repo", "REPO")
    with pytest.raises(PathError):
        trusted_base(repo, swapped)
    assert trusted_base(repo, str(repo / "RUNS" / "x"))  # runs 의 대소문자 변형은 runs


def _junction(link, target):
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError, AttributeError):
        pass
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        return False


def test_junction_or_symlink_runs_dir_is_rejected(tmp_path, repo):
    outside = tmp_path / "outside_target"
    outside.mkdir()
    if not _junction(repo / "runs", outside):
        pytest.skip("junction/symlink 를 만들 수 없는 환경")
    with pytest.raises(PathError):
        default_base(repo)
    with pytest.raises(ConfigError):
        start_run(cfg(), emit=quiet, repo_root=repo)
    assert list(outside.iterdir()) == []  # 링크 너머에 아무것도 쓰지 않음


def test_junction_evaluation_lab_dir_is_rejected(tmp_path, repo):
    (repo / "runs").mkdir()
    target = repo / "eval"  # 공식 평가 폴더를 가리키는 링크
    if not _junction(repo / "runs" / "evaluation_lab", target):
        pytest.skip("junction/symlink 를 만들 수 없는 환경")
    before = sorted(p.name for p in target.iterdir())
    with pytest.raises(ConfigError):
        start_run(cfg(), emit=quiet, repo_root=repo)
    assert sorted(p.name for p in target.iterdir()) == before


def test_trusted_base_rejects_link_component(tmp_path, repo):
    real = tmp_path / "real_dir"
    real.mkdir()
    link = tmp_path / "linked"
    if not _junction(link, real):
        pytest.skip("junction/symlink 를 만들 수 없는 환경")
    with pytest.raises(PathError):
        trusted_base(repo, link / "x")


def test_post_create_recheck_detects_swap(repo, monkeypatch):
    calls = {"n": 0}
    real = paths._reparse

    def flaky(p):
        if p.name == "r9":
            calls["n"] += 1
            return calls["n"] > 1  # 생성 직후 재검증에서 링크로 바뀐 것처럼 보이게 함
        return real(p)

    monkeypatch.setattr(paths, "_reparse", flaky)
    with pytest.raises(PathError):
        create_run_dir(repo, None, "r9")
    assert not (repo / "runs" / "evaluation_lab" / "r9").exists()  # 되돌림


def test_invalid_base_dir_creates_nothing(tmp_path, repo):
    with pytest.raises(ConfigError):
        start_run(cfg(), emit=quiet, repo_root=repo, base_dir=repo / "eval")
    assert sorted(p.name for p in (repo / "eval").iterdir()) == []


def test_cli_has_no_out_root_option():
    from brag.evaluate.lab.cli import main

    with pytest.raises(SystemExit) as e:
        main(["run", "--out-root", "C:\\x"])
    assert e.value.code == 2


def test_reparse_check_works_independently_of_realpath_comparison(tmp_path, repo, monkeypatch):
    """심층 방어: realpath 비교가 무력화되어도 reparse point 검사가 링크를 막는다(변이 M21 방지)."""
    outside = tmp_path / "outside_target2"
    outside.mkdir()
    if not _junction(repo / "runs", outside):
        pytest.skip("junction/symlink 를 만들 수 없는 환경")
    monkeypatch.setattr(paths.os.path, "realpath", os.path.abspath)
    with pytest.raises(PathError, match="junction|symlink"):
        default_base(repo)
