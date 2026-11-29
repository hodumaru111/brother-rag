"""실행 폴더 단일 실행자 잠금(프로세스·스레드 간). API 호출 0.

문제(독립 검수 후보 4): 임시 파일 교체(`_write_once`)는 파일 하나의 쓰기만 원자적으로 만들 뿐, 두 실행자가 같은 `--out`(또는 같은 run 폴더)에서
records·trace·api·원장·config/contract 를 동시에 쓰는 것은 막지 못한다. 두 실행자가 같은 qid 를 동시에 기록하거나 api 복구를 동시에 해 중복 행이 생길 수 있다.

해결: 폴더 안의 `.run.lock` 파일을 `O_CREAT|O_EXCL` 로 만들어(원자적, Windows·POSIX 공통) 소유권을 잡는다. 내용은 소유자 정보(pid·호스트·시각·token).
- 이미 있으면 RunLockedError — 호출자는 즉시 중단한다(기다리지 않는다).
- 같은 스레드의 재진입은 허용(카운트), **다른 스레드**는 같은 프로세스여도 거부한다.
- 소유 프로세스가 죽어 남은 **stale 잠금**은 자동으로 훔치지 않는다. 같은 호스트에서 pid 가 살아 있지 않음이 확인될 때만 `break_stale=True`(명시)로 제거한다.
- 정상 종료·예외 모두에서 token 이 같을 때만 잠금 파일을 지운다.
기존 Evaluation Lab 에는 재사용할 실행 폴더 잠금이 없었다(검색 확인). V7 회귀 도구의 `Budget.lock` 은 같은 프로세스 안의 API 호출 직렬화용이라 다른 문제다.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

LOCK_NAME = ".run.lock"
_guard = threading.Lock()
_held: dict[str, list] = {}  # 정규화 경로 → [소유 스레드 id, 재진입 횟수, token]


class RunLockedError(RuntimeError):
    """다른 실행자가 이 실행 폴더를 쓰고 있다(또는 stale 잠금이 남아 있다) — 기록을 섞지 않도록 즉시 중단한다."""


def _key(p: Path) -> str:
    return os.path.normcase(os.path.realpath(p))


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_holder(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001  (쓰는 도중이거나 훼손 — 소유자 불명)
        return {}


@contextlib.contextmanager
def run_lock(directory: Path, *, break_stale: bool = False) -> Iterator[None]:
    """`directory/.run.lock` 단일 실행자 잠금. 이미 다른 실행자가 쥐고 있으면 RunLockedError."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / LOCK_NAME
    key = _key(path)
    me = threading.get_ident()
    with _guard:
        held = _held.get(key)
        if held is not None:
            if held[0] != me:
                raise RunLockedError(
                    f"{path}: 같은 프로세스의 다른 스레드가 이 실행 폴더를 쥐고 있다"
                )
            held[1] += 1
            reentrant = True
        else:
            reentrant = False
    if reentrant:
        try:
            yield
        finally:
            with _guard:
                _held[key][1] -= 1
        return
    token = uuid.uuid4().hex
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "token": token,
            "created_at": time.time(),
        }
    )
    for attempt in (0, 1):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder = read_holder(path)
            same_host = holder.get("host") == socket.gethostname()
            alive = pid_alive(int(holder.get("pid", 0) or 0)) if same_host else True
            if same_host and not alive and break_stale and attempt == 0:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)  # 소유 프로세스가 죽었음이 확인된 stale 잠금만 명시적으로 제거
                continue
            why = (
                "소유 프로세스가 없는 stale 잠금(--break-stale-lock 로만 제거)"
                if same_host and not alive
                else "다른 실행자가 사용 중"
            )
            raise RunLockedError(f"{path}: {why} — 소유자 {holder or '불명'}") from None
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        break
    with _guard:
        _held[key] = [me, 1, token]
    try:
        yield
    finally:
        with _guard:
            _held.pop(key, None)
        if read_holder(path).get("token") == token:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
