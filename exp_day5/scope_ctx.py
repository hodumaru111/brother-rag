"""문항 scope 의 thread-local 보관(가벼운 모듈 — budget_guard·usage_scope 가 공유). 파이프라인은 작업 스레드 하나에서만 돌므로 thread-local 로 충분하다."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

_local = threading.local()
UNSCOPED = "unscoped"


def current_scope() -> str:
    return getattr(_local, "scope", None) or UNSCOPED


@contextmanager
def scope_context(scope: str) -> Iterator[None]:
    prev = getattr(_local, "scope", None)
    _local.scope = scope
    try:
        yield
    finally:
        _local.scope = prev
