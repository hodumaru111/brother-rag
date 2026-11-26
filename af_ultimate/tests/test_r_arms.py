"""R 계열(로컬 cross-encoder 통합) 시험: 설정 변환, 재정렬 on/off 대조 조건, 가짜 재정렬기 mock 실행(모델 불필요)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.live import LOCAL_RERANK_K5MX, R_SPEC, ULT, r_overrides

HAVE = (WORK / "af_ultimate/preflight/stage1_selection.json").is_file() and (
    REPO / "data/index.sub400o3ptf/index_meta.json"
).is_file()


class Cfg(unittest.TestCase):
    def test_r_overrides_only_differ_by_rerank(self):
        base = {"top_k_final": 8, "generation": {"prompt_version": "v8"}, "optimization": {}}
        on = r_overrides(json.loads(json.dumps(base)), True)
        off = r_overrides(json.loads(json.dumps(base)), False)
        self.assertEqual((on["top_k_final"], on["generation"]["prompt_version"]), (5, "v10"))
        self.assertEqual(off["optimization"], {})
        on_wo = json.loads(json.dumps(on))
        on_wo["optimization"].pop("local_rerank")
        self.assertEqual(on_wo, off)  # 재정렬 유무 외에는 동일(변수 분리)
        self.assertEqual(on["optimization"]["local_rerank"], LOCAL_RERANK_K5MX)

    def test_pairs_share_ag_flags(self):
        for n, (b, rr) in R_SPEC.items():
            self.assertEqual(ULT[n], ULT[b])
            self.assertEqual(n.endswith("-RR"), rr)

    def test_k5mx_values_match_main_config(self):
        import yaml

        a = yaml.safe_load(
            (REPO / "configs/experiments/B_hybrid_minmax_v10_sub400o3p_tf_xrr20_k5.yaml").read_text(
                encoding="utf-8"
            )
        )["optimization"]["local_rerank"]
        b = yaml.safe_load(
            (
                REPO / "configs/experiments/B_hybrid_minmax_v10_sub400o3p_tf_xrr20_k5_mx.yaml"
            ).read_text(encoding="utf-8")
        )["optimization"]["local_rerank"]
        want = {**a, **b}
        for k, v in want.items():
            self.assertEqual(LOCAL_RERANK_K5MX[k], v, k)


@unittest.skipUnless(HAVE, "데이터 패키지 없음")
class Mock(unittest.TestCase):
    def test_mock_rr_and_k5_arms_with_fake_reranker(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(
                os.environ,
                AF_ULT_SESS_ROOT=d,
                PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}",
                PYTHONIOENCODING="utf-8",
            )
            env.pop("OPENAI_API_KEY", None)
            p = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "af_ultimate.live_run",
                    "--mock",
                    "--approve-live",
                    "--session",
                    "R",
                    "--arms",
                    "R0-K5MX",
                    "R1-BAL-RR",
                    "R1-BAL-K5",
                    "R1-TOP8",
                    "R3-ADAPT-RR",
                    "--qids",
                    "T-023",
                    "T-009",
                    "--max-usd",
                    "0.05",
                    "--max-calls",
                    "100",
                ],
                cwd=REPO,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(p.returncode, 0, p.stdout[-400:])
            ck = [
                json.loads(x)
                for x in (Path(d) / "mock-R" / "checkpoint.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(len(ck), 10)
            for dd in (Path(d) / "mock-R" / "executor_out" / "af_generation").glob("live-*"):
                tr = [
                    json.loads(x)
                    for x in next((dd / "runs").glob("*/trace.jsonl"))
                    .read_text(encoding="utf-8")
                    .splitlines()
                ]
                arm = {
                    r["arm"]
                    for r in (
                        json.loads(x)
                        for x in (dd / "usage.jsonl").read_text(encoding="utf-8").splitlines()
                    )
                }.pop()
                if (
                    arm == "R3-ADAPT-RR"
                ):  # 적응형 K: trace.context(자르기 전 8)와 실제 생성 근거 수를 구분해 기록
                    for t in tr:
                        a = t["af_adaptive_k"]
                        self.assertEqual(a["final_context_count"], a["selected_k"])
                        self.assertLessEqual(a["selected_k"], a["configured_kmax"])
                        self.assertEqual(len(t["af_ultimate_context"]), a["final_context_count"])
                        self.assertEqual(a["pipeline_context_count"], len(t["context"]))
                if arm.endswith("-RR") or arm in ("R0-K5MX", "R1-TOP8"):
                    self.assertTrue(
                        all(t.get("local_rerank_ok") for t in tr), arm
                    )  # 재정렬 경로 실행
                else:
                    self.assertTrue(
                        all("local_rerank_ok" not in t for t in tr), arm
                    )  # 대조 팔은 재정렬 없음


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import)


@unittest.skipUnless(HAVE, "데이터 패키지 없음")
class StrictRerank(unittest.TestCase):
    def test_rerank_failure_aborts_not_hybrid_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(
                os.environ,
                AF_ULT_SESS_ROOT=d,
                AF_FAKE_RR_FAIL="1",
                PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}",
                PYTHONIOENCODING="utf-8",
            )
            env.pop("OPENAI_API_KEY", None)
            p = subprocess.run(
                [sys.executable, "-m", "af_ultimate.live_run", "--mock", "--approve-live",
                 "--session", "F", "--arms", "R1-BAL-RR", "--qids", "T-023",
                 "--max-usd", "0.05", "--max-calls", "100"],
                cwd=REPO, env=env, capture_output=True, text=True, encoding="utf-8",
            )  # fmt: skip
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("RerankAbort", p.stdout + p.stderr)
            self.assertIn("완료 0/1", p.stdout + p.stderr)


class Preflight(unittest.TestCase):
    def test_import_block_is_explicit_fail(self):
        # 모델 캐시는 있다고 두고(합성 스냅샷) torch 로드가 막힌 경우 → FAIL(1). 캐시가 없으면 그보다 먼저 BLOCKED(2)
        tmp = tempfile.mkdtemp()
        snap = Path(tmp) / "models--BAAI--bge-reranker-v2-m3" / "snapshots" / "x"
        snap.mkdir(parents=True)
        (snap / "config.json").write_text("{}", encoding="utf-8")
        code = (
            "import sys; sys.modules['torch']=None; "
            "from af_ultimate.rr_preflight import main; sys.exit(main(None, sys.argv[1]))"
        )
        p = subprocess.run(
            [sys.executable, "-c", code, tmp], cwd=REPO, capture_output=True, text=True,
            encoding="utf-8", env=dict(os.environ, PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}"),
        )  # fmt: skip
        self.assertEqual(p.returncode, 1)
        self.assertIn("RERANKER_PREFLIGHT_FAIL", p.stdout)
