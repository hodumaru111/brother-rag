"""원본 PDF의 sha256·크기를 data/manifest.json 에 기록 (역할 A).

    python scripts/make_manifest.py --doc-id inkjet_ko --file data/raw/<파일명>.pdf

source_url·version·title 은 manifest.json 에 직접 기입한다.
PDF 자체는 커밋하지 않고, 이 manifest 만 커밋한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

MANIFEST = Path("data/manifest.json")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--doc-id", required=True)
    p.add_argument("--file", required=True)
    a = p.parse_args()
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    doc = next((d for d in data["documents"] if d["document_id"] == a.doc_id), None)
    if doc is None:
        raise SystemExit(f"manifest에 {a.doc_id} 없음")
    f = Path(a.file)
    doc.update(
        file_name=f.name,
        sha256=sha256(f),
        size_bytes=f.stat().st_size,
        collected_at=doc.get("collected_at") or datetime.now().astimezone().isoformat(),
    )
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✓ {a.doc_id}: sha256={doc['sha256'][:12]}…")


if __name__ == "__main__":
    main()
