"""환경 점검: 모든 팀원이 같은 조건인지 확인한다.

    python scripts/doctor.py            # 점검만
    python scripts/doctor.py --fix-names # data/raw 의 PDF를 해시로 찾아 manifest 파일명으로 변경

FAIL 이 하나라도 있으면 종료 코드 1. 결과 화면을 팀 채널에 올리면 재현 증빙이 된다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
results: list[tuple[str, str, str]] = []  # (상태, 항목, 내용)


def ok(item: str, msg: str = "") -> None:
    results.append(("OK", item, msg))


def warn(item: str, msg: str) -> None:
    results.append(("WARN", item, msg))


def fail(item: str, msg: str) -> None:
    results.append(("FAIL", item, msg))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_python() -> None:
    v = sys.version_info
    want = (ROOT / ".python-version").read_text().strip()
    cur = f"{v.major}.{v.minor}"
    if not ((3, 11) <= (v.major, v.minor) < (3, 15)):
        fail("Python", f"{cur} — 3.11~3.14 필요 (팀 기준 {want})")
    elif cur != want:
        warn("Python", f"{cur} — 동작은 하지만 팀 권장 버전은 {want}")
    else:
        ok("Python", f"{platform.python_version()} ({platform.system()} {platform.machine()})")
    if sys.prefix == sys.base_prefix:
        warn("가상환경", "venv 밖에서 실행 중 — .venv 를 활성화하세요")
    else:
        ok("가상환경", sys.prefix)


def check_packages() -> None:
    py = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    groups = {"core": py["dependencies"], **py["optional-dependencies"]}
    for g, reqs in groups.items():
        if g == "all":
            continue
        missing, mismatch = [], []
        for r in reqs:
            m = re.match(r"([A-Za-z0-9_.\-]+)==([\w.]+)", r)
            if not m:
                continue
            name, pinned = m.groups()
            try:
                got = metadata.version(name)
            except metadata.PackageNotFoundError:
                missing.append(name)
                continue
            if got != pinned:
                mismatch.append(f"{name} {got}≠{pinned}")
        label = f"패키지[{g}]"
        if mismatch:
            fail(label, "버전 불일치: " + ", ".join(mismatch) + ' → pip install -e ".[all]"')
        elif missing and len(missing) == len(reqs):
            (fail if g in ("core", "dev") else warn)(label, "미설치")
        elif missing:
            fail(label, "일부 누락: " + ", ".join(missing))
        else:
            ok(label, f"{len(reqs)}개 버전 일치")
    try:
        import torch  # noqa: PLC0415

        dev = (
            "cuda"
            if torch.cuda.is_available()
            else (
                "mps"
                if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available()
                else "cpu"
            )
        )
        ok("torch", f"{torch.__version__} / 장치: {dev}")
    except ImportError:
        pass


def check_git() -> None:
    def git(*a: str) -> str:
        return subprocess.check_output(
            ["git", *a], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()

    try:
        git("rev-parse", "--git-dir")
        branch = git("symbolic-ref", "--short", "HEAD")
    except Exception:  # noqa: BLE001
        warn("git", "저장소가 아님 — scripts/bootstrap_repo.sh 또는 git clone 으로 시작")
        return
    try:
        remote = git("remote", "get-url", "origin")
        ok("git", f"브랜치 {branch} / origin {remote}")
    except Exception:  # noqa: BLE001
        warn("git", f"브랜치 {branch} / origin 미설정")
    for hook_name in ("pre-commit", "pre-push"):
        hook = ROOT / ".git" / "hooks" / hook_name
        if hook.exists() and "pre-commit" in hook.read_text(errors="ignore"):
            ok(f"{hook_name} 훅", "설치됨")
        else:
            fail(f"{hook_name} 훅", "미설치 → pre-commit install")
    try:
        name, email = git("config", "user.name"), git("config", "user.email")
        ok("git 사용자", f"{name} <{email}>")
    except Exception:  # noqa: BLE001
        fail("git 사용자", "git config user.name / user.email 설정 필요 (기여 기록용)")


def check_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        fail(".env", "없음 → cp .env.example .env")
        return
    keys = {}
    for line in env.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            keys[k.strip()] = v.strip()
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        v = keys.get(k, "") or os.getenv(k, "")
        if v:
            ok(f".env {k}", f"설정됨 (…{v[-4:]})")
        else:
            warn(f".env {k}", "비어 있음 (생성 단계 전까지는 괜찮음)")
    check_vm_access(keys)


def check_vm_access(keys: dict[str, str]) -> None:
    """(선택) Runner VM 접속 값. 배포·VM 점검을 할 팀원만 필요 (docs/DEPLOY.md §4-2). 주소는 출력하지 않는다."""
    host = os.getenv("BRAG_VM_HOST") or keys.get("BRAG_VM_HOST", "").strip('"')
    if not host:
        warn(".env BRAG_VM_HOST", "비어 있음 (VM 접속이 필요할 때만 설정, docs/DEPLOY.md §4-2)")
        return
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*@[A-Za-z0-9.-]+", host):
        fail(".env BRAG_VM_HOST", "형식 오류 → ubuntu@<VM IP> (주석은 다음 줄에)")
    else:
        ok(".env BRAG_VM_HOST", "설정됨")
    key_value = (os.getenv("BRAG_VM_KEY") or keys.get("BRAG_VM_KEY", "")).strip('"')
    key = Path(key_value or "~/.ssh/brag_oci").expanduser()
    if key.is_file():
        ok(".env BRAG_VM_KEY", f"키 파일 있음 ({key.name})")
    else:
        fail(".env BRAG_VM_KEY", f"키 파일 없음: {key} → ssh-keygen 후 공개키를 C 에게 전달")


def check_pdfs(fix_names: bool) -> None:
    man = json.loads((ROOT / "data/manifest.json").read_text(encoding="utf-8"))
    raw = ROOT / "data/raw"
    by_hash = {p: sha256(p) for p in raw.glob("*.pdf")}
    for doc in man["documents"]:
        did, want = doc["document_id"], doc["sha256"]
        for field in ("source_url", "collected_at"):
            if not doc.get(field):
                warn(f"manifest {did}", f"{field} 비어 있음 — 역할 A가 기입")
        target = raw / doc["file_name"]
        if target.exists():
            got = by_hash.get(target) or sha256(target)
            if got == want:
                ok(f"PDF {did}", f"{doc['file_name']} 해시 일치")
            else:
                fail(f"PDF {did}", f"{doc['file_name']} 해시 불일치 — 다른 판본입니다")
            continue
        found = [p for p, h in by_hash.items() if h == want]
        if found and fix_names:
            found[0].rename(target)
            ok(f"PDF {did}", f"{found[0].name} → {doc['file_name']} 이름 변경, 해시 일치")
        elif found:
            warn(f"PDF {did}", f"{found[0].name} 가 맞는 파일 → --fix-names 로 이름 변경")
        else:
            warn(f"PDF {did}", f"data/raw/{doc['file_name']} 없음 (인제스트 전까지 필요)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix-names", action="store_true")
    a = ap.parse_args()
    check_python()
    check_packages()
    check_git()
    check_env()
    check_pdfs(a.fix_names)
    icon = {"OK": "✅", "WARN": "⚠️ ", "FAIL": "❌"}
    w = max(len(i) for _, i, _ in results)
    for st, item, msg in results:
        print(f"{icon[st]} {item:<{w}}  {msg}")
    n_fail = sum(1 for s, *_ in results if s == "FAIL")
    n_warn = sum(1 for s, *_ in results if s == "WARN")
    print(f"\n결과: FAIL {n_fail} / WARN {n_warn} / OK {len(results) - n_fail - n_warn}")
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
