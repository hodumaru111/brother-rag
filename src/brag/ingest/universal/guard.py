"""출력 경로 보호. 문자열 비교가 아니라 **실제 경로**(심볼릭 링크·junction·`..` 해석 후)로 판정한다.

거부 대상(이 저장소와 같은 저장소의 다른 worktree 포함):
- 운영 데이터·색인: `data/raw`, `data/processed`, `data/index`, 색인 임시·백업 사본(`data/` 아래
  `index*`·`.vector-build-*`·`*backup*`·`*.bak`·`*.old`·`processed*`·`raw*`)
- 설정·소스·검사: `configs`, `src`, `eval`, `deploy`, `scripts`, `tests`, `docs`, `.github`
- Git 내부: 경로 어디든 `.git` 구성요소가 있는 경우
- 같은 저장소의 **다른 worktree 전체**(다른 사람의 작업 폴더에 쓰지 않는다)
- 위 경로를 포함하는 상위 폴더(예: 저장소 루트, `data`)

출력 폴더 아래의 `artifacts/`·`logs/` 가 바깥(특히 보호 경로)을 가리키는 링크이거나, 쓸 파일이 링크이면 거부한다.
읽기 전용 동작만 한다(git 메타데이터 파일을 읽을 뿐 git 을 실행하지 않는다).
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path

PROTECTED_DIRS = (
    "data/raw",
    "data/processed",
    "data/index",
    "configs",
    "src",
    "eval",
    "deploy",
    "scripts",
    "tests",
    "docs",
    ".github",
)
DATA_NAME_PATTERNS = (
    "index*",
    ".vector-build-*",
    "*backup*",
    "*.bak",
    "*.old",
    "processed*",
    "raw*",
)


class OutputGuardError(Exception):
    pass


def real(path: Path | str) -> Path:
    """링크·junction·`..` 를 해석한 실제 경로(Windows 대소문자 정규화)."""
    return Path(os.path.normcase(str(Path(path).resolve())))


def within(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def find_repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return None


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def related_roots(root: Path) -> list[Path]:
    """같은 저장소의 worktree 루트들(자신 제외). git 메타데이터 파일만 읽는다."""
    git = root / ".git"
    common: Path | None = None
    if git.is_dir():
        common = git
    elif git.is_file():
        text = _read(git) or ""
        if text.startswith("gitdir:"):
            gitdir = (root / text[len("gitdir:") :].strip()).resolve()
            rel = _read(gitdir / "commondir")
            common = (gitdir / rel).resolve() if rel else gitdir.parent.parent
    if common is None:
        return []
    roots: list[Path] = []
    if common.name == ".git":
        roots.append(common.parent)
    wt_dir = common / "worktrees"
    if wt_dir.is_dir():
        for entry in sorted(wt_dir.iterdir()):
            pointer = _read(entry / "gitdir")
            if pointer:
                roots.append(Path(pointer).parent)
    me = real(root)
    out: list[Path] = []
    for r in roots:
        rr = real(r)
        if rr != me and rr not in out:
            out.append(rr)
    return out


def assert_output_safe(out_dir: Path | str, repo_root: Path | None = None) -> None:
    root = repo_root if repo_root is not None else find_repo_root()
    target = real(out_dir)
    if ".git" in [part.lower() for part in target.parts]:
        raise OutputGuardError("Git 내부 경로에는 출력할 수 없음")
    if root is None:
        return
    me = real(root)
    if within(me, target):
        raise OutputGuardError("저장소 루트 또는 그 상위 폴더에는 출력할 수 없음")
    for other in related_roots(root):
        if within(target, other) or within(other, target):
            raise OutputGuardError("같은 저장소의 다른 worktree 에는 출력할 수 없음")
    for base in (me, *related_roots(root)):
        for rel in PROTECTED_DIRS:
            guarded = real(base / rel)
            if within(target, guarded) or within(guarded, target):
                raise OutputGuardError(f"보호된 경로에는 출력할 수 없음: {rel}")
        data = real(base / "data")
        if within(data, target):
            raise OutputGuardError("data 폴더 또는 그 상위에는 출력할 수 없음")
        if within(target, data):
            first = target.relative_to(data).parts[0]
            if any(fnmatch.fnmatch(first, pat) for pat in DATA_NAME_PATTERNS):
                raise OutputGuardError(f"운영 데이터·색인·백업 이름의 경로: data/{first}")


def ensure_subdir(out_dir: Path, name: str) -> Path:
    """`out_dir/name` 을 만든다. 이미 있는데 바깥(링크·junction)을 가리키면 거부한다."""
    sub = out_dir / name
    expected = real(out_dir) / name
    if sub.exists() or sub.is_symlink():
        if sub.is_symlink() or real(sub) != expected:
            raise OutputGuardError(f"출력 하위 폴더가 링크이거나 바깥을 가리킴: {name}")
    else:
        sub.mkdir(parents=True)
    return sub


def safe_write(path: Path, data: bytes, out_root: Path, *, overwrite: bool = True) -> None:
    """출력 폴더 안의 일반 파일만 쓴다(링크 대상 쓰기·경로 이탈 금지). 임시 파일 후 교체."""
    root = real(out_root)
    parent = real(path.parent)
    if not within(parent, root):
        raise OutputGuardError("출력 폴더 밖으로 쓰려 함")
    if path.is_symlink():
        raise OutputGuardError(f"링크 파일에는 쓸 수 없음: {path.name}")
    if path.exists() and not overwrite:
        raise FileExistsError(path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)
