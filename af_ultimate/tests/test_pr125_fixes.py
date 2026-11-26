"""PR #125 B 독립 검증 결함 6건 회귀 시험. API·네트워크·모델 다운로드 0회. 실제 cross-encoder 는 쓰지 않는다(합성 재정렬기만)."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate import evalsets, hfcache, procmem  # noqa: E402
from af_ultimate import rr_status as RS  # noqa: E402

ENV = dict(os.environ, PYTHONPATH=f"{REPO / 'src'}{os.pathsep}{REPO}", PYTHONIOENCODING="utf-8")


# ───────── 1. 정상 생략·성공·실패 구분 ─────────
class RerankStatus(unittest.TestCase):
    def c(self, tr, k=5, enabled=True):
        return RS.classify(tr, enabled, k)[0]

    def test_candidates_zero(self):
        self.assertEqual(self.c({"candidates": []}), RS.SKIP_EMPTY)

    def test_candidates_below_and_equal_k(self):
        self.assertEqual(self.c({"candidates": ["a"] * 3}), RS.SKIP_LE_K)
        self.assertEqual(self.c({"candidates": ["a"] * 5}), RS.SKIP_LE_K)

    def test_candidates_above_k_success(self):
        self.assertEqual(self.c({"candidates": ["a"] * 9, "local_rerank_ok": True}), RS.OK)

    def test_real_failure_and_fallback(self):
        # 파이프라인은 예외 시 검색 순위로 fallback 하고 False 를 남긴다 → 실패이며 정상 결과가 아니다
        st, why = RS.classify({"candidates": ["a"] * 9, "local_rerank_ok": False}, True, 5)
        self.assertEqual(st, RS.FAILED)
        self.assertIn("fallback", why)
        self.assertNotIn(RS.FAILED, RS.NORMAL)

    def test_missing_state_or_not_run_is_unmeasured(self):
        self.assertEqual(self.c({}), RS.UNMEASURED)  # trace 정보 누락
        self.assertEqual(self.c({"candidates": ["a"] * 9}), RS.UNMEASURED)  # K 초과인데 실행 안 됨
        self.assertNotIn(RS.UNMEASURED, RS.NORMAL)

    def test_disabled_and_adaptive_k(self):
        self.assertEqual(self.c({"candidates": ["a"] * 9}, enabled=False), RS.DISABLED)
        self.assertEqual(self.c({"candidates": ["a"] * 6, "k_final": 6}, k=9), RS.SKIP_LE_K)


HAVE = (WORK / "hybrid/query_embeddings.json").is_file() and (
    WORK / "af_ultimate/capture/capture_AF-07d.json"
).is_file()


@unittest.skipUnless(HAVE, "AF 데이터·질의 캐시(OPTIONAL_CACHES) 없음")
class T012(unittest.TestCase):
    """B 보고 재현: 모델 필터 뒤 후보 ≤ K 인 T-012 에서 전체 실행이 멈추던 문제. 합성 재정렬기 사용(실제 성능 아님)."""

    def _run(self, fail=False):
        code = r"""
import json, os, sys
sys.argv = ["x"]
from brag.retrieve import cross_rerank as CR
from af_ultimate.rerank_fake import FakeCrossEncoderReranker
CR.CrossEncoderReranker = FakeCrossEncoderReranker
from af_ultimate import r_study as R
from af_ultimate import capture as CP
CP.install_replay()
caps = json.load(open(os.path.join(os.environ["AF_WORK"], "af_ultimate/capture/capture_AF-07d.json"), encoding="utf-8"))
items = [{"set": r["set"], "qid": r["qid"], "question": r["question"], "groups": r["groups"]}
         for r in caps["rows"] if r["set"] == "DEV30" and r["qid"] in ("T-011", "T-012", "T-013")]
try:
    rows, _, secs, st = R.run_variant("C0", 5, True, items, None)
    print(json.dumps({"rows": [[r["qid"], r["rr_status"], r["rr_skip_reason"], r["n_candidates"], bool(r["rr_order"])] for r in rows], "status": st, "calls": len(secs)}))
except SystemExit as e:
    print("ABORT", e)
"""
        env = dict(
            ENV, AF_WORK=str(WORK), AF_FAKE_RR_FAIL="1" if fail else "0", AF_EVAL_PROFILE="P44"
        )
        p = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True,
                           text=True, encoding="utf-8", timeout=600)  # fmt: skip
        return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr[-800:]

    def test_t012_normal_skip_then_next_question_runs(self):
        out = self._run()
        self.assertFalse(out.startswith("ABORT"), out)
        d = json.loads(out)
        rows = {r[0]: r for r in d["rows"]}
        self.assertEqual(rows["T-012"][1], RS.SKIP_LE_K)  # 정상 생략(이전 코드는 여기서 중단)
        self.assertLessEqual(rows["T-012"][3], 5)
        self.assertFalse(rows["T-012"][4])  # 재정렬 순서 없음 → 검색 순위 보존
        self.assertEqual(rows["T-013"][1], RS.OK)  # 생략 뒤 다음 문항 정상 실행
        self.assertEqual(d["calls"], d["status"].get(RS.OK, 0))  # 지연 집계는 실제 실행만

    def test_real_failure_still_aborts(self):
        out = self._run(fail=True)
        self.assertTrue(out.startswith("ABORT"), out)
        self.assertIn("fallback", out)


# ───────── 2. HF 캐시 경로 ─────────
class HfCache(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for k in ("AF_HF_CACHE", "HF_HUB_CACHE", "HF_HOME"):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mk(self, hub: Path):
        s = hub / "models--BAAI--bge-reranker-v2-m3" / "snapshots" / "abc"
        s.mkdir(parents=True)
        (s / "config.json").write_text("{}", encoding="utf-8")

    def test_hub_layout_and_hf_home_layout_without_double_hub(self):
        self.mk(self.tmp / "hub")
        r = hfcache.resolve(str(self.tmp / "hub"))
        self.assertEqual((r["status"], Path(r["hub"])), ("OK", self.tmp / "hub"))
        r = hfcache.resolve(str(self.tmp))  # HF_HOME 형태로 줘도 hub 를 찾고 hub/hub 로 잇지 않는다
        self.assertEqual((r["status"], Path(r["hub"])), ("OK", self.tmp / "hub"))
        os.environ["HF_HOME"] = str(self.tmp)
        r = hfcache.resolve()
        self.assertEqual((r["source"], Path(r["hub"])), ("HF_HOME/hub", self.tmp / "hub"))

    def test_priority_and_no_silent_fallthrough(self):
        self.mk(self.tmp / "good")
        os.environ["HF_HUB_CACHE"] = str(self.tmp / "good")
        os.environ["AF_HF_CACHE"] = str(self.tmp / "empty")
        r = hfcache.resolve()
        self.assertEqual(
            (r["source"], r["status"]), ("AF_HF_CACHE", "BLOCKED")
        )  # 지정값이 우선, 몰래 넘어가지 않음
        os.environ.pop("AF_HF_CACHE")
        self.assertEqual(hfcache.resolve()["source"], "HF_HUB_CACHE")

    def test_missing_model_is_blocked(self):
        (self.tmp / "hub").mkdir()
        r = hfcache.resolve(str(self.tmp / "hub"))
        self.assertEqual(r["status"], "BLOCKED")
        self.assertIn("내려받지 않습니다", r["reason"])

    def test_preflight_blocked_before_importing_torch(self):
        code = (
            "import sys; sys.modules['torch']=None; sys.modules['sentence_transformers']=None; "
            "from af_ultimate.rr_preflight import main; sys.exit(main(None, sys.argv[1]))"
        )
        p = subprocess.run([sys.executable, "-c", code, str(self.tmp)], cwd=REPO, env=ENV,
                           capture_output=True, text=True, encoding="utf-8")  # fmt: skip
        self.assertEqual(p.returncode, 2, p.stdout[-500:] + p.stderr[-500:])
        self.assertIn("RERANKER_PREFLIGHT_BLOCKED", p.stdout)


# ───────── 3. 작성자 PC 경로 ─────────
class NoHardcodedPaths(unittest.TestCase):
    def test_no_author_drive_paths(self):
        pat = re.compile(r"[A-Za-z]:[\\/]{1,2}(dev|Users)[\\/]", re.I)
        bad = []
        for p in list((REPO / "af_ultimate").rglob("*.py")) + [
            REPO / "scripts/setup_af_ultimate.ps1"
        ]:
            if "tests" in p.parts:
                continue
            for n, ln in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
                if pat.search(ln):
                    bad.append(f"{p.relative_to(REPO)}:{n}")
        self.assertEqual(bad, [])


# ───────── 4. PowerShell 5.1 stderr ─────────
@unittest.skipUnless(shutil.which("powershell"), "Windows PowerShell 없음")
class PowerShellStderr(unittest.TestCase):
    def run_helper(self, py_code: str):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "t.py").write_text(py_code, encoding="utf-8")
        ps = tmp / "h.ps1"
        ps.write_text(
            "﻿$ErrorActionPreference='Stop'\n$Python=$args[0]\n"
            "$ast=[System.Management.Automation.Language.Parser]::ParseFile($args[1],[ref]$null,[ref]$null)\n"
            "$f=$ast.FindAll({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-Py'},$true)[0]\n"
            "Invoke-Expression $f.Extent.Text\n"
            "try { $r=Invoke-Py @($args[2]); \"CODE=$($r.Code)\"; $r.Out } catch { 'THROWN' }\n",
            encoding="utf-8",
        )
        p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps),
                            sys.executable, str(REPO / "scripts/setup_af_ultimate.ps1"), str(tmp / "t.py")],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)  # fmt: skip
        shutil.rmtree(tmp, ignore_errors=True)
        return p.stdout

    def test_progress_on_stderr_is_not_failure(self):
        out = self.run_helper("import sys; sys.stderr.write('Loading 100%\\n'); print('done')")
        self.assertIn("CODE=0", out)
        self.assertNotIn("THROWN", out)
        self.assertIn("Loading 100%", out)  # stderr 를 버리지 않음

    def test_real_failure_keeps_exit_code(self):
        out = self.run_helper("import sys; sys.stderr.write('Traceback: boom\\n'); sys.exit(3)")
        self.assertIn("CODE=3", out)
        self.assertIn("boom", out)


# ───────── 5. 메모리 ─────────
class Memory(unittest.TestCase):
    def test_snapshot_not_zero_and_peak_ge_rss(self):
        m = procmem.snapshot()
        if m["status"] == "UNAVAILABLE":
            self.assertIsNone(m["rss_mb"])  # 측정 불가는 0 이 아니라 None
            return
        if sys.platform == "win32":
            self.assertGreater(m["rss_mb"], 1)
            self.assertGreaterEqual(m["peak_rss_mb"], m["rss_mb"])
        self.assertGreater(m["peak_rss_mb"], 1)

    def test_failure_reported_as_unavailable(self):
        with (
            mock.patch.object(procmem, "_win", return_value=None),
            mock.patch.object(procmem, "_posix", return_value=None),
        ):
            m = procmem.snapshot()
        self.assertEqual((m["status"], m["rss_mb"]), ("UNAVAILABLE", None))


# ───────── 6. 평가셋 프로필 ─────────
class EvalProfiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_file_reported_before_start(self):
        r = evalsets.check("P44", self.tmp)
        self.assertFalse(r["ok"])
        self.assertTrue(any("DRAFT10" in x for x in r["missing"]))
        with self.assertRaises(evalsets.EvalSetError) as cm:
            evalsets.load_items("P44", self.tmp)
        self.assertIn("DRAFT10", str(cm.exception))

    def test_p185_requires_private_mock100(self):
        with mock.patch.dict(os.environ, {"AF_MOCK100_CSV": ""}):
            r = evalsets.check("P185", self.tmp)
        self.assertTrue(any("MOCK100" in x for x in r["missing"]))

    def test_sha_mismatch_blocks_comparison(self):
        (self.tmp / "dev_team_add10_issue49.draft.jsonl").write_text("{}\n", encoding="utf-8")
        r = evalsets.check("P44", self.tmp)
        self.assertTrue(r["sha_mismatch"])
        self.assertFalse(r["ok"])

    def test_p44_counts_when_package_present(self):
        d = Path(os.environ.get("AF_EVAL_DIR") or WORK / "evalsets")
        if not (d / "dev_team_add10_issue49.draft.jsonl").is_file():
            self.skipTest("팀 평가셋 패키지(DRAFT10) 미설치")
        items, kind = evalsets.load_items("P44", d)
        self.assertEqual(len(items), 44)
        self.assertEqual(
            {s: sum(i["set"] == s for i in items) for s in kind},
            {"DEV30": 27, "DEV_PUBLIC10": 8, "DRAFT10": 9},
        )
        self.assertEqual(len(evalsets.items_digest(items)), 16)


if __name__ == "__main__":
    unittest.main()
