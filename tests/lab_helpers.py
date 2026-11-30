"""Evaluation Lab 테스트 공용: 네트워크 차단·설정 생성·가짜 저장소.

`no_network` 는 이 파일을 import 한 Lab 테스트 모듈에서만 autouse 로 적용된다(다른 저장소 테스트에는
영향 없음). Python 수준 호출 감지일 뿐 OS 전체의 네트워크 격리가 아니다(C 확장·subprocess 는 범위 밖).
"""

from __future__ import annotations

import socket

import pytest

from brag.evaluate.lab import cli as lab_cli
from brag.evaluate.lab import engine as lab_engine
from brag.evaluate.lab.config import LabConfig, MockProfile
from brag.evaluate.lab.contracts import Difficulty, Mode

ZERO = MockProfile(0, 0, 0, 0, 0, 0)  # 오류 주입 없음

_BLOCKED = (
    "connect",
    "connect_ex",
    "sendto",
    "sendmsg",
    "sendall",
    "send",
)
_BLOCKED_MODULE = ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """외부 호출이 시도되면 테스트를 실패시킨다(Mock 전용 보장). 실제 연결은 시도하지 않는다."""

    def boom(*a, **k):
        raise AssertionError("네트워크 호출 시도 탐지")

    for name in _BLOCKED:
        if hasattr(socket.socket, name):  # 플랫폼별로 없는 메서드(예: Windows sendmsg)는 건너뜀
            monkeypatch.setattr(socket.socket, name, boom)
    for name in _BLOCKED_MODULE:
        if hasattr(socket, name):
            monkeypatch.setattr(socket, name, boom)


@pytest.fixture
def fake_repo(tmp_path, monkeypatch):
    """CLI/엔진이 쓰는 저장소 루트를 임시 가짜 저장소로 바꾼다(실제 runs/ 를 건드리지 않음)."""
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.setattr(lab_cli, "find_repo_root", lambda: root)
    monkeypatch.setattr(lab_engine, "find_repo_root", lambda: root)
    return root


def cfg(run_id="t1", **kw) -> LabConfig:
    base = dict(
        run_id=run_id,
        mode=Mode.QUICK,
        questions=30,
        difficulty=Difficulty.MIXED,
        seed=1,
        mock=ZERO,
    )
    base.update(kw)
    return LabConfig(**base)


def quiet(_msg: str) -> None:
    pass
