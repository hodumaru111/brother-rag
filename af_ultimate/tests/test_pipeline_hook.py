"""실제 RagPipeline(AF-07d 색인·doc_coverage·Citation Repair 설정) + 캐시 replay + 가짜 LLM 통합 테스트. API·네트워크 0회.
데이터(캡처·색인·캐시)가 없으면 사유와 함께 건너뛴다(unittest.skipUnless)."""

import json
import os
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(WORK / "tools"))
CAP = WORK / "af_ultimate/capture/capture_AF-07d.json"
HAVE = (
    CAP.is_file()
    and (WORK / "hybrid/af_p2/AF-07d/index_meta.json").is_file()
    and (WORK / "hybrid/query_embeddings.json").is_file()
    and any(
        (WORK / "af_generation").glob("live-*/live_AF-07d.yaml")
    )  # capture.build 가 읽는 실행기 설정(이전 실행 산출물)
)
os.environ.setdefault("OPENAI_API_KEY", "offline-dummy-credential")


@unittest.skipUnless(HAVE, "AF-07d 색인·캐시·캡처 데이터 없음(로컬 .cache 필요)")
class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from af_ultimate import capture as CP
        from af_ultimate.assembler import Assembler
        from af_ultimate.hook import installed
        from af_ultimate.relidx import RelIndex
        from brag.generate.llm import FakeBackend, LLMClient
        from brag.runtime import Deadline

        cls.prompts = []
        CP.install_replay()
        cls.pipe, cfg, store = CP.build("AF-07d")
        cls.cite = [1]
        cls.pipe.llm = LLMClient(
            cfg,
            backend=FakeBackend(
                lambda u: (
                    cls.prompts.append(u)
                    or "mock 답변 " + "".join(f"[{i}]" for i in cls.cite) + "."
                )
            ),
        )
        cls.rel = RelIndex(WORK, REPO)
        cls.cap = {r["qid"]: r for r in json.load(open(CAP, encoding="utf-8"))["rows"]}
        cls.go = lambda self, qid, flags, preset="balanced": cls._run(qid, flags, preset)
        cls.Deadline = Deadline
        cls.installed = staticmethod(installed)
        cls.Assembler = Assembler

    @classmethod
    def _run(cls, qid, flags, preset):
        q = cls.cap[qid]
        cls.prompts.clear()
        asm = cls.Assembler(cls.rel, flags, preset)
        tr = {}
        with cls.installed(asm) as rec:
            res = cls.pipe.answer(q["question"], cls.Deadline(120), tr)
        return res, tr, rec, cls.prompts[-1] if cls.prompts else ""

    def test_base_flags_empty_keeps_pipeline_context(self):
        _, tr, rec, prompt = self.go("T-001", set())
        self.assertEqual(
            [u.id for u in rec.assembled.units], tr["context"]
        )  # 훅이 컨텍스트를 바꾸지 않음
        self.assertEqual(tr["context"], self.cap["T-001"]["context"])  # 캡처(오프라인 기준)와 동일

    def test_offline_assembly_equals_pipeline_hook(self):
        from af_ultimate.assembler import Assembler

        for qid in ("T-001", "T-023", "T-008", "P-084"):
            q = self.cap[qid]
            base = [self.rel.ev[i] for i in q["context"]]
            cands = [
                self.rel.ev[i]
                for i in q["ranked"]
                if i not in set(q["context"]) and i in self.rel.ev
            ]
            off = [
                u.id
                for u in Assembler(self.rel, {"F08", "F10", "F12", "F13"}, "balanced")
                .assemble(q["question"], q["models"], base, cands)
                .units
            ]
            _, tr, rec, _ = self.go(qid, {"F08", "F10", "F12", "F13"})
            self.assertEqual(
                [u.id for u in rec.assembled.units], off, qid
            )  # 오프라인 시뮬레이션 == 실제 파이프라인 훅

    def test_generation_prompt_contains_assembled_evidence_only(self):
        _, tr, rec, prompt = self.go("T-023", {"F08", "F10", "F12", "F13"})
        ctx = prompt.split("[근거]")[-1].split("[질문]")[0]
        for u in rec.assembled.units:
            self.assertIn(u.chunk.text.split("\n")[0].strip()[:20], ctx)
        self.assertNotIn("AFSEARCHONLY", ctx)

    def test_citations_use_assembled_ids(self):
        res, tr, rec, _ = self.go("T-023", {"F08", "F10", "F12", "F13"})
        ids = {u.id for u in rec.assembled.units}
        self.assertTrue(res.citations)
        self.assertTrue(set(res.citations) <= ids)

    def test_evidence_only_citation_survives_convert_contract(self):
        from af_ultimate.citation import is_evidence_only
        from brag.app import convert as CV

        flags = {"F08", "F09", "F10", "F11", "F12", "F13"}
        found = 0
        for qid in list(self.cap)[:90]:
            type(self).cite = [1]
            _, _, rec, _ = self.go(qid, flags, "accuracy")
            idx = [i for i, u in enumerate(rec.assembled.units, 1) if is_evidence_only(u.id)]
            if not idx:
                continue
            type(self).cite = [idx[0]]
            res, tr, rec, _ = self.go(qid, flags, "accuracy")
            unit = rec.assembled.units[idx[0] - 1]
            self.assertFalse(
                any(is_evidence_only(c) for c in res.citations)
            )  # 근거 전용 ID 는 인용에 남지 않음
            kept, dropped = CV.valid_citation_chunks(res, self.pipe.store.get)
            self.assertEqual((len(kept), dropped), (1, 0), qid)
            self.assertEqual(kept[0].page_start, unit.chunk.page_start)
            self.assertIn(kept[0].chunk_id, [h.chunk_id for h in CV.final_stage_hits(res)])
            self.assertEqual(tr["af_ultimate_citation_map"][0]["unit"], unit.id)
            found += 1
            if found >= 3:
                break
        self.assertGreaterEqual(found, 1, "근거 전용 단위가 컨텍스트에 들어간 문항이 없음")
        type(self).cite = [1]

    def test_no_api_calls_possible(self):
        import openai.resources.chat.completions as C

        with self.assertRaises(RuntimeError):
            C.Completions.create(None)


if __name__ == "__main__":
    unittest.main()
