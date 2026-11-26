"""병렬 실행 충돌 회귀 시험(API 0, mock): 같은 세션 루트에서 서로 다른 세션 2개를 동시에 돌려도 각자 자기 실행 폴더만 집계해야 한다."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
HAVE = (WORK / "af_ultimate/capture/capture_AF-07d.json").is_file()


def jl(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]  # noqa: E731


def run(root, session, arms, qids, extra=()):
    env = dict(
        os.environ,
        AF_ULT_SESS_ROOT=str(root),
        PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}",
        PYTHONIOENCODING="utf-8",
    )
    env.pop("OPENAI_API_KEY", None)
    cmd = [
        sys.executable,
        "-m",
        "af_ultimate.live_run",
        "--mock",
        "--approve-live",
        "--session",
        session,
        "--arms",
        *arms,
        "--qids",
        *qids,
        "--max-usd",
        "0.05",
        "--max-calls",
        "200",
        *extra,
    ]
    return subprocess.Popen(
        cmd,
        cwd=REPO,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )


@unittest.skipUnless(HAVE, "캡처·색인 없음")
class Parallel(unittest.TestCase):
    def test_concurrent_sessions_do_not_absorb_each_other(self):
        with tempfile.TemporaryDirectory() as d:
            qids = ["T-001", "T-002", "T-003", "T-005"]
            ps = [
                run(d, "PA", ["AF-07d", "AF-ULT-LITE"], qids),
                run(d, "PB", ["AF-ULT-BAL", "AF-U1-LITE-SEL"], qids),
                run(d, "PC", ["AF-ULT-ACC"], qids),
            ]
            for p in ps:
                out, _ = p.communicate(timeout=900)
                self.assertEqual(p.returncode, 0, out[-400:])
            for name, arms in (
                ("PA", ["AF-07d", "AF-ULT-LITE"]),
                ("PB", ["AF-ULT-BAL", "AF-U1-LITE-SEL"]),
                ("PC", ["AF-ULT-ACC"]),
            ):
                sd = Path(d) / f"mock-{name}"
                ck = jl(sd / "checkpoint.jsonl")
                self.assertEqual(len(ck), 4 * len(arms))
                self.assertEqual({c["arm"] for c in ck}, set(arms))
                dirs = sorted((sd / "executor_out" / "af_generation").glob("live-*"))
                self.assertEqual(len(dirs), len(arms))  # 자기 실행 폴더만 존재(공유 폴더 없음)
                led = 0
                for dd in dirs:
                    rows = jl(dd / "usage.jsonl")
                    self.assertTrue({r["arm"] for r in rows} <= set(arms))
                    led += sum(1 for r in rows if r["event"] in ("completed", "failed"))
                s = json.loads((sd / "summary.json").read_text(encoding="utf-8"))
                self.assertEqual(s["actual"]["calls"], led)  # 세션 집계 == 자기 원장 합계
                self.assertEqual(s["actual"]["failures"], 0)
                for c in ck:  # 체크포인트의 실행 폴더가 그 팔의 폴더
                    self.assertIn(c["live_dir"], {x.name for x in dirs})
                    self.assertEqual(
                        {
                            r["arm"]
                            for r in jl(
                                sd
                                / "executor_out"
                                / "af_generation"
                                / c["live_dir"]
                                / "usage.jsonl"
                            )
                        },
                        {c["arm"]},
                    )
            self.assertEqual(
                [p.name for p in Path(d).iterdir() if not p.name.startswith("mock-")], []
            )

    def test_harvest_ignores_foreign_arm_dir(self):
        from af_ultimate import live_run as LR

        with tempfile.TemporaryDirectory() as d:
            ld = Path(d) / "live-x"
            (ld / "runs" / "r1").mkdir(parents=True)
            (ld / "usage.jsonl").write_text(
                json.dumps(
                    {
                        "arm": "OTHER",
                        "qid": "T-1",
                        "kind": "chat",
                        "call_id": 1,
                        "event": "completed",
                        "cost_usd": 0.1,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (ld / "runs" / "r1" / "records.jsonl").write_text(
                json.dumps(
                    {
                        "qid": "T-1",
                        "status": "answered",
                        "run_id": "r",
                        "latency_ms": 1,
                        "config_name": "live_OTHER",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            class S:
                name, ck, fail = "S", Path(d) / "ck", Path(d) / "fl"

                def done(self):
                    return set()

                def attempts(self):
                    return {}

            self.assertEqual(LR.harvest(S(), ld, 1, "MINE", ["T-1"], "provider"), (0.0, 0, 0))
            self.assertFalse(S.ck.exists())


if __name__ == "__main__":
    unittest.main()
