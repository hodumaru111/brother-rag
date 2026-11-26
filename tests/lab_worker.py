"""프로세스 수준 테스트용 워커(자식 프로세스 전용, pytest 가 직접 수집하지 않음).

사용: lab_worker.py <run|resume> <run_id> <base_dir> [stop_after|-] [max_err|-]
환경변수: SLEEP=문항당 대기(초), CRASH=pre:N|post:N (N번째 문항 COMMIT 직전/직후 os._exit),
          EXPORT_CRASH=N (export 게시 N번째 파일 직후 os._exit), PERM=영구 오류 비율(%),
          APPROVE=재개 승인 사유, CTRLC=1(이 프로세스에서 Ctrl+C 재활성화)
"""

import os
import sys
import time

from brag.evaluate.lab import engine, export, storage
from brag.evaluate.lab.adapters.mock import MockAdapter
from brag.evaluate.lab.config import ConfigError, LabConfig, MockProfile, StopConditions
from brag.evaluate.lab.contracts import Mode

if os.environ.get("CTRLC") == "1" and sys.platform == "win32":
    import ctypes

    ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

cmd, run_id, base_dir = sys.argv[1:4]
stop_after = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] != "-" else None
max_err = int(sys.argv[5]) if len(sys.argv) > 5 and sys.argv[5] != "-" else None
SLEEP = float(os.environ.get("SLEEP", "0"))
CRASH = os.environ.get("CRASH")
EXPORT_CRASH = os.environ.get("EXPORT_CRASH")
PERM = int(os.environ.get("PERM", "0"))

if CRASH:
    when, n = CRASH.split(":")
    counter = {"c": 0, "in_item": False}

    class Proxy:
        def __init__(self, conn):
            self._c = conn

        def execute(self, sql, *a):
            if sql.strip() == "COMMIT" and counter["in_item"]:
                counter["c"] += 1
                if counter["c"] == int(n):  # N번째 문항 저장의 COMMIT
                    if when == "pre":
                        os._exit(9)
                    self._c.execute(sql, *a)
                    os._exit(9)
            return self._c.execute(sql, *a)

        def __getattr__(self, k):
            return getattr(self._c, k)

    orig = storage.Store.__init__

    def patched(self, out):
        orig(self, out)
        self.conn = Proxy(self.conn)

    storage.Store.__init__ = patched
    real_record = storage.Store.record_item

    def record(self, *a, **k):
        counter["in_item"] = True
        try:
            return real_record(self, *a, **k)
        finally:
            counter["in_item"] = False

    storage.Store.record_item = record

if EXPORT_CRASH:
    ec = {"n": 0}
    real_replace = export._replace

    def dying(src, dst):
        real_replace(src, dst)
        ec["n"] += 1
        if ec["n"] == int(EXPORT_CRASH):
            os._exit(9)

    export._replace = dying


class Slow(MockAdapter):
    def answer(self, q, attempt):
        if SLEEP:
            time.sleep(SLEEP)
        return super().answer(q, attempt)


def emit(m):
    print(m, flush=True)


stop = StopConditions(stop_after, max_err)
prof = MockProfile(0, 0, 0, 0, 0, 0, permanent_error=PERM)
try:
    if cmd == "run":
        cfg = LabConfig(run_id=run_id, mode=Mode.QUICK, questions=30, seed=5, mock=prof)
        r = engine.start_run(cfg, stop, Slow(cfg.mock, cfg.seed), emit=emit, base_dir=base_dir)
    else:
        probe = engine.run_dir_for(engine.find_repo_root(), base_dir, run_id)
        st = storage.Store(probe)
        c = LabConfig.from_json(st.get_meta("config"))
        st.close()
        r = engine.resume_run(
            run_id,
            stop,
            Slow(c.mock, c.seed),
            emit=emit,
            base_dir=base_dir,
            approve_error_resume=os.environ.get("APPROVE"),
        )
    print("RESULT", r.status, r.processed_now, flush=True)
except ConfigError as e:
    print("CONFIG_ERROR", e, flush=True)
    sys.exit(2)
except storage.LockedError as e:
    print("LOCKED", e, flush=True)
    sys.exit(4)
