"""D-12: 네트워크 차단 fixture 와 Lab 의 네트워크 비의존성 검증.

실제 외부 네트워크에는 연결하지 않는다: 차단 fixture 가 호출 자체를 감지(AssertionError)하는지만 본다.
Python 수준 fixture 이므로 C 확장·subprocess·OS 전체의 네트워크 격리를 보장하지 않는다(문서화).
"""

import ast
import pathlib
import socket
import subprocess
import sys
import textwrap

import pytest
from lab_helpers import no_network  # noqa: F401

LAB = pathlib.Path(__file__).resolve().parents[1] / "src" / "brag" / "evaluate" / "lab"
BANNED_IMPORTS = {
    "socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx", "aiohttp", "openai",
    "anthropic", "ftplib", "smtplib", "telnetlib", "xmlrpc", "asyncio", "websocket", "websockets",
}  # fmt: skip


def test_connect_family_is_blocked():
    s = socket.socket()
    try:
        for fn, args in (
            (s.connect, (("127.0.0.1", 9),)),
            (s.connect_ex, (("127.0.0.1", 9),)),
            (s.send, (b"x",)),
            (s.sendall, (b"x",)),
        ):
            with pytest.raises(AssertionError, match="네트워크"):
                fn(*args)
    finally:
        s.close()


def test_udp_sendto_is_blocked():
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(AssertionError, match="네트워크"):
            u.sendto(b"x", ("127.0.0.1", 9))
    finally:
        u.close()


@pytest.mark.parametrize(
    "call",
    [
        lambda: socket.create_connection(("127.0.0.1", 9), timeout=0.1),
        lambda: socket.getaddrinfo("localhost", 80),
        lambda: socket.gethostbyname("localhost"),
        lambda: socket.gethostbyname_ex("localhost"),
    ],
)
def test_module_level_entrypoints_are_blocked(call):
    with pytest.raises(AssertionError, match="네트워크"):
        call()


def test_lab_package_has_no_network_or_api_client_imports():
    """Mock Adapter 를 포함한 Lab 소스 어디에도 네트워크·LLM 클라이언트 import 가 없다."""
    found = {}
    for p in LAB.rglob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            names = []
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                names = [n.module]
            for name in names:
                if name.split(".")[0] in BANNED_IMPORTS:
                    found.setdefault(p.name, set()).add(name)
    assert not found, found


def test_guard_is_scoped_to_modules_that_import_it(tmp_path):
    """fixture 를 import 하지 않은 다른 테스트 모듈에는 영향이 없다(별도 pytest 프로세스로 확인)."""
    src = pathlib.Path(__file__).with_name("lab_helpers.py").read_text(encoding="utf-8")
    (tmp_path / "lab_helpers.py").write_text(src, encoding="utf-8")
    (tmp_path / "test_a_guarded.py").write_text(
        textwrap.dedent(
            """
            import socket
            from lab_helpers import no_network  # noqa: F401
            def test_guard_active():
                assert socket.socket.connect.__name__ == "boom"
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "test_b_unrelated.py").write_text(
        textwrap.dedent(
            """
            import socket
            def test_guard_not_active_here():
                assert socket.socket.connect.__name__ != "boom"
            """
        ),
        encoding="utf-8",
    )
    root = pathlib.Path(__file__).resolve().parents[1]
    env = {
        "PYTHONPATH": str(root / "src"),
        "PYTHONUTF8": "1",
        "SYSTEMROOT": "C:\\Windows",
        "PATH": "",
    }
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert r.returncode == 0 and "2 passed" in r.stdout, r.stdout + r.stderr


def test_lab_runs_without_any_socket_use(tmp_path):
    """차단 fixture 가 켜진 채로 Quick 전체 실행이 통과 = Lab 이 네트워크를 쓰지 않는다."""
    from lab_helpers import cfg, quiet

    from brag.evaluate.lab.engine import start_run

    assert start_run(cfg(), emit=quiet, base_dir=tmp_path).status == "completed"
