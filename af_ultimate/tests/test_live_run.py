"""live_run 안전장치 시험 (모두 mock·API 0회). 캡·체크포인트·강제종료 재개·실패/재시도 한도·키 비노출·mock 분리."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
HAVE = (WORK / "af_ultimate/capture/capture_AF-07d.json").is_file() and (
    WORK / "hybrid/af_p2/AF-07d/index_meta.json"
).is_file()
PY = sys.executable


def jl(p):
    return (
        [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]
        if Path(p).is_file()
        else []
    )


class Caps(unittest.TestCase):
    def test_plan_estimate_marks_unmeasured_arms_and_blocks(self):
        """예산 모델에 없는 팔을 임의 기본값으로 통과시키지 않는다. V2 확정 팔은 기준 팔(AF-U1-LITE-SEL) 항목으로 계산한다."""
        import tempfile
        from unittest import mock

        from af_ultimate import live_run as LR

        model = {
            "measured": {"calls_per_q_mean": 6.8, "calls_per_q_p95": 8},
            "arms": {"AF-U1-LITE-SEL": {"projected_usd_per_q": 0.0005}},
        }
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "m.json"
            f.write_text(json.dumps(model), encoding="utf-8")
            with mock.patch.object(LR, "BUDGET", f):
                ok = LR.plan_estimate(40, ["AF-U1-LITE-SEL", "V2-U1-LITE-FST", "V2-U1-LITE-RW0"], 2)
                bad = LR.plan_estimate(40, ["V2-U1-LITE-Q"], 2)
        self.assertEqual(ok["unmeasured_arms"], [])
        self.assertAlmostEqual(ok["est_usd"], 0.0005 * 240, places=5)
        self.assertEqual(bad["unmeasured_arms"], ["V2-U1-LITE-Q"])
        self.assertTrue(LR.validate_caps(bad, 0.25, 2400))  # 비용 UNMEASURED → 실행 불가

    def test_validate_caps(self):
        from af_ultimate import live_run as LR

        est = {"est_usd": 0.1, "est_calls_p95_basis": 1000}
        self.assertEqual(LR.validate_caps(est, 0.25, 1300), [])
        self.assertTrue(LR.validate_caps(est, 0.05, 1300))
        self.assertTrue(LR.validate_caps(est, 0.25, 900))
        self.assertTrue(LR.validate_caps(est, float("nan"), 1300))
        self.assertTrue(LR.validate_caps(est, -1, 1300))
        self.assertTrue(LR.validate_caps(est, 5, 1300))
        self.assertEqual(LR.validate_caps(est, 5, 1300, allow_high=True), [])

    def test_run_key_unique_per_round_arm_question(self):
        from af_ultimate.live_run import run_key

        ks = {run_key("S", r, a, q) for r in (1, 2) for a in ("A", "B") for q in ("T-1", "T-2")}
        self.assertEqual(len(ks), 8)


@unittest.skipUnless(HAVE, "AF-07d 색인·캐시·캡처 데이터 없음")
class Mock(unittest.TestCase):
    def run_cli(self, root, *args):
        env = dict(
            os.environ,
            AF_ULT_SESS_ROOT=str(root),
            PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}",
            PYTHONIOENCODING="utf-8",
            PYTHONDONTWRITEBYTECODE="1",
        )
        env.pop("OPENAI_API_KEY", None)
        return subprocess.run(
            [PY, "-m", "af_ultimate.live_run", *args],
            cwd=REPO,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    base = [
        "--mock",
        "--approve-live",
        "--arms",
        "AF-07d",
        "AF-ULT-LITE",
        "--qids",
        "T-001",
        "T-002",
        "T-003",
        "--max-usd",
        "0.05",
        "--max-calls",
        "200",
    ]

    def test_plan_only_makes_no_session(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_cli(
                d,
                "--arms",
                "AF-ULT-ACC",
                "--qids",
                "T-001",
                "--max-usd",
                "0.05",
                "--max-calls",
                "200",
            )
            self.assertEqual(r.returncode, 0)
            self.assertIn("PLAN ONLY", r.stdout)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_missing_key_refuses_live(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_cli(
                d,
                "--approve-live",
                "--arms",
                "AF-ULT-ACC",
                "--qids",
                "T-001",
                "--max-usd",
                "0.05",
                "--max-calls",
                "200",
            )
            self.assertEqual(r.returncode, 4)
            self.assertNotIn("sk-", r.stdout + r.stderr)

    def test_crash_then_resume_no_duplicate_calls(self):
        with tempfile.TemporaryDirectory() as d:
            r1 = self.run_cli(
                d, *self.base, "--session", "X", "--rounds", "2", "--inject-crash-after", "4"
            )
            self.assertNotEqual(r1.returncode, 0)
            sd = Path(d) / "mock-X"
            before = {r["run_key"] for r in jl(sd / "checkpoint.jsonl")}
            self.assertTrue(before)
            r2 = self.run_cli(d, "--mock", "--approve-live", "--resume", "X")
            self.assertEqual(r2.returncode, 0, r2.stdout[-500:] + r2.stderr[-500:])
            ck = jl(sd / "checkpoint.jsonl")
            keys = [r["run_key"] for r in ck]
            self.assertEqual(len(keys), 12)
            self.assertEqual(len(set(keys)), 12)  # 2회차×2팔×3문항, 중복 없음
            self.assertTrue(before <= set(keys))
            fin = {}
            for ledger in (sd / "executor_out" / "af_generation").glob("live-*/usage.jsonl"):
                for e in jl(ledger):
                    if e["event"] == "question_finished":
                        fin[(ledger.parent.name, e["arm"], e["qid"])] = (
                            fin.get((ledger.parent.name, e["arm"], e["qid"]), 0) + 1
                        )
            self.assertEqual(max(fin.values()), 1)
            self.assertEqual(
                sum(fin.values()), 12
            )  # 완료 문항을 다시 호출하지 않음(문항당 question_finished 1회)
            self.assertTrue(
                all(
                    r["status"] in ("answered", "insufficient_evidence") and r["brag_run_id"]
                    for r in ck
                )
            )
            s = json.loads((sd / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(s["mock"])
            self.assertIn("mock", s["usage_source"])
            self.assertEqual(s["actual"]["records_completed"], 12)
            self.assertEqual(
                json.loads((sd / "key_scan.json").read_text())["api_key_pattern_hits"], []
            )
            self.assertEqual(len(jl(sd / "raw_responses.jsonl")) >= 12, True)  # 원문 응답 보존

    def test_failure_stops_records_and_retry_limit(self):
        with tempfile.TemporaryDirectory() as d:
            r1 = self.run_cli(d, *self.base, "--session", "Y", "--inject-fail-qid", "T-002")
            self.assertEqual(r1.returncode, 2)
            sd = Path(d) / "mock-Y"
            self.assertEqual([r["qid"] for r in jl(sd / "checkpoint.jsonl")], ["T-001"])
            f = jl(sd / "failures.jsonl")
            self.assertEqual(
                (f[0]["qid"], f[0]["status"], f[0]["attempt"]), ("T-002", "generation_error", 1)
            )
            r2 = self.run_cli(
                d, "--mock", "--approve-live", "--resume", "Y", "--inject-fail-qid", "T-002"
            )
            self.assertEqual(r2.returncode, 2)
            r3 = self.run_cli(d, "--mock", "--approve-live", "--resume", "Y")
            self.assertEqual(r3.returncode, 2)
            self.assertIn("재시도 한도", r3.stdout)  # 2회 실패 → 사람 확인 전 중단

    def test_failure_then_clean_resume_completes(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_cli(d, *self.base, "--session", "Z", "--inject-fail-qid", "T-002")
            r = self.run_cli(d, "--mock", "--approve-live", "--resume", "Z")
            self.assertEqual(r.returncode, 0, r.stdout[-400:])
            sd = Path(d) / "mock-Z"
            self.assertEqual(len({x["run_key"] for x in jl(sd / "checkpoint.jsonl")}), 6)

    def test_resume_rejects_changed_plan(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_cli(d, *self.base, "--session", "W", "--inject-fail-qid", "T-002")
            r = self.run_cli(d, "--mock", "--approve-live", "--resume", "W", "--arms", "AF-ULT-ACC")
            self.assertNotEqual(r.returncode, 0)

    def test_runtime_call_cap_stops_and_never_exceeds(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["AF_ULT_TEST_SKIP_CAP_VALIDATION"] = "1"
            try:
                r = self.run_cli(
                    d,
                    "--mock",
                    "--approve-live",
                    "--session",
                    "C",
                    "--arms",
                    "AF-07d",
                    "AF-ULT-LITE",
                    "--qids",
                    "T-001",
                    "T-002",
                    "T-003",
                    "--max-usd",
                    "0.05",
                    "--max-calls",
                    "12",
                )
            finally:
                os.environ.pop("AF_ULT_TEST_SKIP_CAP_VALIDATION")
            self.assertEqual(r.returncode, 2, r.stdout[-300:])
            s = json.loads((Path(d) / "mock-C" / "summary.json").read_text(encoding="utf-8"))
            self.assertLessEqual(s["actual"]["calls"], 12)
            self.assertLess(s["actual"]["records_completed"], 6)  # 호출 상한에서 중단


if __name__ == "__main__":
    unittest.main()
