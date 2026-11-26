"""검증을 통과한 파생 파일만 최종 경로에 저장한다(실패하면 최종 경로를 만들지 않고 임시 파일도 지운다). #121 build_tablefacts 는 검증 전에 출력을 써서 실패 파일이 색인으로 유입될 수 있었다."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from pathlib import Path


def publish_jsonl(
    path, rows: Sequence[dict], validators: Sequence[Callable[[Sequence[dict]], list]]
) -> list:
    """rows 를 임시 파일로 쓰고 validators 를 모두 통과해야 path 로 원자적 교체. 반환: 오류 목록(비어 있으면 저장됨)."""
    path = Path(path)
    errors: list = []
    for v in validators:
        errors += list(v(rows))
    if errors:
        return errors
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return []
