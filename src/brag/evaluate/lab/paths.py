"""run_id 검증과 저장 위치 보호 (D-01, D-10).

원칙
- CLI 의 저장 위치는 현재 worktree 의 `runs/evaluation_lab/` 하나로 고정한다.
- API(테스트 등)에서만 신뢰 가능한 `base_dir` 를 따로 줄 수 있으며, 같은 검사를 거친다.
- 문자열 접두어 비교가 아니라 정규화된 실제 경로·reparse point(symlink/junction) 검사로 판단한다.
- 디렉터리는 검증 후에만 만들고, 만든 직후 다시 검증한다.

알려진 한계(TOCTOU): 검증과 `mkdir` 사이, 또는 이후에 같은 권한의 다른 프로세스가
경로 구성요소를 symlink/junction 으로 바꾸는 경쟁은 완전히 막을 수 없다. 생성 직후 재검증으로
창을 줄이고, run 디렉터리는 `os.mkdir` 의 원자적 생성(이미 있으면 실패)으로만 만든다.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

RUN_ID_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,62}[A-Za-z0-9_-])?$")
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"}
_RESERVED |= {f"COM{i}" for i in "0123456789¹²³"} | {f"LPT{i}" for i in "0123456789¹²³"}
SUBPATH = ("runs", "evaluation_lab")


class PathError(ValueError):
    """저장 위치·run_id 가 안전하지 않음."""


def validate_run_id(run_id: object) -> str:
    if type(run_id) is not str:
        raise PathError("run_id 는 문자열")
    if not RUN_ID_RE.match(run_id):
        raise PathError(
            "run_id 는 영문·숫자·._- 만, 1~64자, 영숫자로 시작, 점·공백으로 끝날 수 없음"
        )
    for seg in run_id.split("."):
        if seg.upper().rstrip(" ") in _RESERVED:
            raise PathError("Windows 예약 장치명은 run_id 로 쓸 수 없음")
    return run_id


def _reparse(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _no_links(p: Path) -> None:
    for comp in (p, *p.parents):
        if _reparse(comp):
            raise PathError(f"symlink/junction(reparse point) 경로는 허용하지 않음: {comp.name}")


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def _bad_prefix(s: str) -> bool:
    s = s.replace("/", "\\")
    return s.startswith(("\\\\?\\", "\\\\.\\")) or (
        s.startswith("\\\\") and not s.startswith("\\\\?")
    )


def _system_dirs() -> list[str]:
    out = []
    for k in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(k)
        if v:
            out.append(_norm(v))
    return out


def _inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("\\/") + os.sep)


def default_base(repo_root: Path) -> Path:
    """CLI/기본 저장 위치. 검증만 하고 만들지 않는다."""
    root = Path(os.path.abspath(repo_root))
    if _bad_prefix(str(root)):
        raise PathError("저장소 경로에 extended-length/device/UNC 접두어는 허용하지 않음")
    base = root.joinpath(*SUBPATH)
    for comp in (root.joinpath(SUBPATH[0]), base):  # 존재하는 구성요소만 검사
        if comp.exists():
            if _reparse(comp):
                raise PathError(f"{comp.name} 가 symlink/junction 입니다")
            if not comp.is_dir():
                raise PathError(f"{comp.name} 가 디렉터리가 아닙니다")
    if _norm(os.path.realpath(base)) != _norm(base):
        raise PathError("runs/evaluation_lab 의 실제 경로가 저장소 밖/다른 위치를 가리킴")
    return base


def trusted_base(repo_root: Path, base_dir: str | Path) -> Path:
    """API 용 별도 저장 루트(신뢰 가능한 테스트 루트). 저장소 안이면 runs/ 하위만, 다른 저장소·시스템 경로는 거부."""
    raw = str(base_dir)
    if _bad_prefix(raw):
        raise PathError("extended-length/device/UNC 경로는 허용하지 않음")
    p = Path(raw)
    if not p.is_absolute() or ".." in p.parts:
        raise PathError("base_dir 는 '..' 없는 절대 경로여야 함")
    n = _norm(p)
    root_n = _norm(repo_root)
    if _inside(n, root_n):
        if not _inside(n, _norm(Path(repo_root).joinpath(SUBPATH[0]))):
            raise PathError("저장소 안에서는 runs/ 하위만 허용")
    else:
        for sysd in _system_dirs():
            if _inside(n, sysd):
                raise PathError("시스템 디렉터리는 허용하지 않음")
        for anc in (p, *p.parents):  # 다른 저장소/worktree 안쪽 거부
            if (anc / ".git").exists() and _norm(anc) != root_n:
                raise PathError("다른 저장소/worktree 안에는 저장하지 않음")
    _no_links(p)
    return p


def resolve_base(repo_root: Path, base_dir: str | Path | None) -> Path:
    return default_base(repo_root) if base_dir is None else trusted_base(repo_root, base_dir)


def run_dir_for(repo_root: Path, base_dir: str | Path | None, run_id: str) -> Path:
    """검증된 run 디렉터리 경로(만들지 않음)."""
    validate_run_id(run_id)
    base = resolve_base(repo_root, base_dir)
    out = base / run_id
    if _reparse(out):
        raise PathError("run 디렉터리가 symlink/junction 입니다")
    return out


def create_run_dir(repo_root: Path, base_dir: str | Path | None, run_id: str) -> Path:
    """검증 → base 생성 → 원자적 `os.mkdir`(이미 있으면 FileExistsError) → 재검증."""
    out = run_dir_for(repo_root, base_dir, run_id)
    base = out.parent
    base.mkdir(parents=True, exist_ok=True)
    resolve_base(repo_root, base_dir)  # 생성 후 재검증
    os.mkdir(out)
    if _reparse(out) or _norm(os.path.realpath(out)) != _norm(out):
        try:
            os.rmdir(out)
        finally:
            raise PathError("run 디렉터리 생성 직후 경로 변경이 감지됨")
    return out
