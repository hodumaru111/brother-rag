"""코드 fingerprint 와 Git 상태 (D-07).

실행에 사용된 Lab 소스 파일별 SHA-256 과 전체 fingerprint 를 manifest 에 기록해,
서로 다른 코드 버전의 결과가 한 run 에 조용히 섞이지 않게 한다. 줄바꿈은 LF 로 정규화한다.
fingerprint 는 변경 탐지용이며 서명(인증)이 아니다.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

LAB_DIR = Path(__file__).resolve().parent


def code_files(lab_dir: Path = LAB_DIR) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(lab_dir.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        raw = p.read_bytes().replace(b"\r\n", b"\n")
        out[p.relative_to(lab_dir).as_posix()] = hashlib.sha256(raw).hexdigest()
    return out


def fingerprint(files: dict[str, str]) -> str:
    text = "".join(f"{k}:{v}\n" for k, v in sorted(files.items()))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def current_code() -> dict:
    files = code_files()
    return {"fingerprint": fingerprint(files), "files": files}


def git_state(root: Path) -> dict:
    def run(*a: str) -> str | None:
        try:
            r = subprocess.run(
                ["git", *a], cwd=root, capture_output=True, text=True, timeout=15, check=False
            )
            return r.stdout if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    sha = run("rev-parse", "HEAD")
    st = run("status", "--porcelain", "--untracked-files=all")
    if st is None:
        return {"sha": sha.strip() if sha else None, "dirty": None}
    lines = [x for x in st.splitlines() if x.strip()]
    untracked = sum(1 for x in lines if x.startswith("??"))
    return {
        "sha": sha.strip() if sha else None,
        "dirty": bool(lines),
        "dirty_tracked_paths": len(lines) - untracked,
        "dirty_untracked_paths": untracked,
    }
