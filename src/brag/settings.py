"""환경 변수(.env) 로더. API 키는 반드시 여기서만 읽는다."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env", override=False)


def require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"환경 변수 {name} 가 비어 있습니다. .env 를 확인하세요.")
    return value
