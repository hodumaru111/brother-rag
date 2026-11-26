"""적응형 K 상한·보충 칸 집계 회귀 시험(합성 데이터, API·모델 0)."""

import sys
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate import k_audit as KA  # noqa: E402
from af_ultimate.assembler import Unit  # noqa: E402
from af_ultimate.ctx121 import load_select  # noqa: E402
from af_ultimate.r_adaptive import KMAX, choose_k  # noqa: E402
from af_ultimate.r_study import units_c0  # noqa: E402
from brag.schemas import Chunk  # noqa: E402


def mk(cid, text, models=("DCP-T830DW",), page=10, ctype="text"):
    return Chunk(
        chunk_id=f"inkjet_ko:p{page:04d}:{cid}",
        document_id="inkjet_ko",
        document_type="inkjet_manual",
        applicable_models=list(models),
        model_tag_source="table_row" if ctype == "table_row" else "document",
        title="t",
        page_start=page,
        page_end=page,
        source_url="x",
        version="1",
        collected_at=datetime(2026, 1, 1),
        chunk_type=ctype,
        text=text,
    )


class Store(dict):
    def get(self, k, d=None):
        return super().get(k, d)


S = load_select()


def row(main_ids, extra_ids, q="DCP-T830DW 의 메모리 용량은 얼마인가요?", subq=None):
    return {
        "question": q,
        "context": main_ids + extra_ids,
        "extra_rows": extra_ids,
        "subqueries": subq,
    }


class ChooseK(unittest.TestCase):
    def test_never_above_kmax_or_available(self):
        texts = ["관련 없음"] * 12
        self.assertLessEqual(choose_k("DCP-T830DW 메모리", ["DCP-T830DW"], texts, 5, 8, 1.0), 8)
        self.assertEqual(
            choose_k("DCP-T830DW 메모리", ["DCP-T830DW"], ["x"] * 3, 5, 3, 0.6), 3
        )  # 근거 < kmin
        self.assertEqual(choose_k("q", [], [], 5, 0, 0.6), 0)  # 후보 0


class SupplementalRows(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.main = [
            mk(f"000{i}", f"본문 {i} 내용 줄\n다음 줄 {i}", page=10 + i) for i in range(1, 9)
        ]
        self.extra = [
            mk(
                "0201",
                "DCP-T830DW | 일반 사양 > 메모리 | 128 MB\n추가 줄 " + "가" * 300,
                ctype="table_row",
                page=30,
            ),
            mk("0202", "DCP-T830DW | 일반 사양 > 무게 | 6.6 kg", ctype="table_row", page=30),
        ]
        for c in self.main + self.extra:
            self.store[c.chunk_id] = c
        self.r = row([c.chunk_id for c in self.main], [c.chunk_id for c in self.extra])

    def test_supplements_counted_once_and_trimmed(self):
        us = units_c0(self.r, self.store, S)
        ids = [u.chunk.chunk_id for u in us]
        self.assertEqual(len(ids), len(set(ids)))  # 이전 구현: 보충 칸 2번
        self.assertEqual(sum(u.origin == "extra_row" for u in us), 2)
        self.assertTrue(all(len(u.chunk.text) <= 200 for u in us if u.origin == "extra_row"))

    def test_selected_k_differs_from_final_count_normally(self):
        main, supp = KA.split(self.r, "C0", None, self.store, S)
        k = choose_k(
            self.r["question"],
            ["DCP-T830DW"],
            [u.chunk.text for u in main],
            5,
            min(KMAX, len(main)),
            1.0,
        )
        self.assertLessEqual(k, KMAX)
        self.assertEqual(len(main[:k] + supp), k + 2)  # 정상: 최종 근거 = 선택 K + 보충 칸(K 밖)

    def test_legacy_reproduces_overflow(self):
        # 이전 r_adaptive: 상한 = trace.context 전체(주 8 + 보충 2) → 선택 K 10 > kmax 8
        leg = [Unit(chunk=self.store.get(i)) for i in self.r["context"]]
        k = choose_k(
            self.r["question"], ["DCP-T830DW"], [u.chunk.text for u in leg], 5, len(leg), 1.0
        )
        self.assertEqual(k, 10)
        vs, main, supp = KA.variants(self.r, {"models": ["DCP-T830DW"]}, "C0", None, self.store, S)
        self.assertGreater(vs["A0"]["selected_k"], KMAX)  # 결함 재현
        self.assertLessEqual(vs["A1"]["selected_k"], KMAX)  # 수정
        self.assertEqual(len(vs["A1"]["final"]), vs["A1"]["selected_k"] + 2)

    def test_multi_query_trims_with_subqueries(self):
        r = dict(self.r, subqueries="DCP-T830DW 무게 | DCP-T830DW 메모리")
        us = units_c0(r, self.store, S)
        self.assertEqual(sum(u.origin == "extra_row" for u in us), 2)


class DedupAndProtect(unittest.TestCase):
    def test_dup_supplement_dropped_but_same_page_other_fact_kept(self):
        kept = [Unit(chunk=mk("0001", "메모리 128 MB\n무게 6.6 kg", page=30))]
        dup = Unit(
            chunk=mk("0201", "DCP-T830DW | 메모리 | 128 MB", ctype="table_row", page=30),
            origin="extra_row",
        )
        other = Unit(
            chunk=mk("0202", "DCP-T830DW | 소음 | 50 dB", ctype="table_row", page=30),
            origin="extra_row",
        )
        out, dropped = KA.dedup_supp(kept, [dup, other])
        self.assertEqual(dropped, 1)
        self.assertEqual([u.chunk.chunk_id for u in out], [other.chunk.chunk_id])

    def test_compound_question_model_evidence_restored(self):
        q = "DCP-T830DW 와 MFC-T930DW 의 메모리 용량은 각각 얼마인가요?"
        main = [
            Unit(chunk=mk(f"000{i}", f"DCP-T830DW 메모리 {i}", page=10 + i)) for i in range(1, 6)
        ]
        main.append(
            Unit(chunk=mk("0006", "MFC-T930DW 메모리 128 MB", models=("MFC-T930DW",), page=20))
        )
        kept, why = KA.protect(q, ["DCP-T830DW", "MFC-T930DW"], main, 3)
        self.assertIn(main[5], kept)
        self.assertIn("model:MFC-T930DW", why)
        self.assertLessEqual(len(kept), len(main))

    def test_no_protection_when_already_covered(self):
        main = [
            Unit(chunk=mk(f"000{i}", "DCP-T830DW 메모리 128 MB", page=10 + i)) for i in range(1, 6)
        ]
        kept, why = KA.protect("DCP-T830DW 메모리 128 MB 맞나요?", ["DCP-T830DW"], main, 3)
        self.assertEqual((len(kept), why), (3, []))

    def test_dup_rate(self):
        a = Unit(chunk=mk("0001", "같은 줄\n다른 줄 A"))
        b = Unit(chunk=mk("0002", "같은 줄\n다른 줄 B"))
        self.assertAlmostEqual(KA.dup_rate([a, b]), 1 / 3, places=3)


class LlmopsLoader(unittest.TestCase):
    def test_checkpoint_selects_only_matching_run_and_mean_skips_none(self):
        import json
        import tempfile

        from af_ultimate import llmops_audit as LA

        with tempfile.TemporaryDirectory() as d:
            s = Path(d) / "S1"
            run = s / "executor_out" / "af_generation" / "live-1" / "runs" / "r1"
            run.mkdir(parents=True)
            (s / "checkpoint.jsonl").write_text(
                json.dumps({"arm": "A", "qid": "T-1", "live_dir": "live-1", "brag_run_id": "R1"})
                + chr(10),
                encoding="utf-8",
            )
            recs = [
                {"run_id": "R1", "qid": "T-1", "llm_calls": []},
                {"run_id": "R0", "qid": "T-1", "llm_calls": []},
            ]
            (run / "records.jsonl").write_text(
                chr(10).join(json.dumps(r) for r in recs), encoding="utf-8"
            )
            (run / "trace.jsonl").write_text(
                json.dumps({"qid": "T-1", "context": ["a"]}), encoding="utf-8"
            )
            got = LA.load_records([str(s)])
            self.assertEqual(list(got), [("A", "T-1")])
            self.assertEqual(
                got[("A", "T-1")]["rec"]["run_id"], "R1"
            )  # 같은 문항의 다른 실행 기록은 섞지 않음
        self.assertEqual(LA._mean([1.0, None, 0.0]), 0.5)
        self.assertIsNone(LA._mean([None]))

    def test_text_lookup_separates_chunk_families(self):
        """같은 ID(':0001')의 AF 부모 본문이 C0 조각 본문으로 덮이지 않는다(계열별 사전)."""
        import tempfile
        from types import SimpleNamespace
        from unittest import mock

        from af_ultimate import llmops_audit as LA

        rel = SimpleNamespace(
            ev={"d:p1:0001": "AF 부모"}, evidence_only_index=lambda: ({"eo:1": "근거전용"}, set())
        )
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "data/processed").mkdir(parents=True)
            (Path(d) / LA.FAMILY_STORE["C0"]).write_text("", encoding="utf-8")
            fake = SimpleNamespace(_by_id={"d:p1:0001": "C0 조각"})
            with (
                mock.patch.object(LA, "REPO", Path(d)),
                mock.patch("brag.generate.store.ChunkStore.from_jsonl", return_value=fake),
            ):
                af = LA.text_lookup("AF", rel)[1]
                c0 = LA.text_lookup("C0", rel)[1]
                c1 = LA.text_lookup("C1", rel)[1]
        self.assertEqual(af["d:p1:0001"], "AF 부모")
        self.assertEqual(c0["d:p1:0001"], "C0 조각")
        self.assertIn("eo:1", c0)
        self.assertIsNone(c1)  # C1 저장소 파일 없음 → 미측정
        self.assertEqual(LA.ARM_FAMILY["C1C2-121"], "C1")


if __name__ == "__main__":
    unittest.main()
