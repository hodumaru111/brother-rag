"""커밋 금지 파일 검사 (pre-commit + CI).

금지: 원본 PDF, 청크/색인 파일, .env, 비공개 평가 문항, 2MB 초과 파일.
인자로 파일 목록을 받으면 그 파일만, 없으면 git이 추적하는 전체 파일을 검사한다.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN_EXT = {
    ".pdf",
    ".faiss",
    ".index",
    ".pkl",
    ".pickle",
    ".npy",
    ".npz",
    ".parquet",
    ".sqlite",
    ".db",
    ".bin",
    ".safetensors",
    ".pt",
}
FORBIDDEN_PATTERNS = [
    (r"(^|/)\.env$", "API 키 파일(.env)"),
    (r"^data/(raw|processed|index)/(?!\.gitkeep$|README\.md$)", "원문·정제·색인 데이터"),
    (r"^data/(index\.[^/]+|\.vector-build-[^/]*)/", "색인 이전·임시 사본 (make add-doc·증분 색인)"),
    (r"(^|/)chunks[^/]*\.jsonl$", "청크 파일(원문 텍스트 포함)"),
    (r"(private|hidden|비공개)", "비공개 평가 자료로 보이는 파일명"),
    (r"(^|/)secrets\.toml$", "Streamlit secrets"),
]
MAX_BYTES = 2 * 1024 * 1024
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{20,}|AIza[0-9A-Za-z_\-]{30,})")


def tracked_files() -> list[str]:
    try:
        out = subprocess.check_output(["git", "ls-files"], text=True)
        return [p for p in out.splitlines() if p]
    except Exception:  # noqa: BLE001
        return [str(p) for p in Path(".").rglob("*") if p.is_file() and ".git" not in p.parts]


def check(paths: list[str]) -> list[str]:
    errors = []
    for p in paths:
        path = Path(p)
        norm = path.as_posix().removeprefix("./")
        if path.suffix.lower() in FORBIDDEN_EXT:
            errors.append(f"{norm}: 금지 확장자 {path.suffix}")
        for pat, why in FORBIDDEN_PATTERNS:
            if re.search(pat, norm, re.IGNORECASE):
                errors.append(f"{norm}: {why}")
        if path.is_file():
            if path.stat().st_size > MAX_BYTES:
                errors.append(f"{norm}: 2MB 초과 ({path.stat().st_size:,} bytes)")
            elif path.suffix in {".py", ".yaml", ".yml", ".json", ".md", ".toml", ".txt", ""}:
                text = path.read_text(encoding="utf-8", errors="ignore")
                if SECRET_RE.search(text):
                    errors.append(f"{norm}: API 키로 보이는 문자열")
    return errors


def main() -> int:
    paths = sys.argv[1:] or tracked_files()
    errors = check(paths)
    for e in errors:
        print(f"✗ {e}")
    if errors:
        print("\n커밋 금지 파일이 있습니다. CONTRIBUTING.md '5. 절대 금지' 참고.")
        return 1
    print(f"✓ 금지 파일 없음 ({len(paths)}개 검사)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
