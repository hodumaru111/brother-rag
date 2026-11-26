"""V2 후보 시험: FST(문서 구조 복원) · F14Q(질문 관련성 가드) · 근거 전용 단위 본문 복원. 합성 fixture + (있으면) 기존 청크 데이터. API·모델 0."""

import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.assembler import Assembler  # noqa: E402
from af_ultimate.citation import AnchorIndex, is_evidence_only  # noqa: E402
from af_ultimate.structure import StructureIndex  # noqa: E402
from brag.schemas import Chunk  # noqa: E402

CH = REPO / "data/processed/chunks_sub400o3p_tf.jsonl"


def row(doc, page, seq, text, sp="Home > 부록 > 사양", models=("DCP-T830DW",), ctype="text"):
    return {
        "chunk_id": f"{doc}:p{page:04d}:{seq:04d}",
        "document_id": doc,
        "document_type": "inkjet_manual" if "ink" in doc else "laser_manual",
        "applicable_models": list(models),
        "model_tag_source": "document",
        "title": "t",
        "section": sp.split(" > ")[-1],
        "section_path": sp,
        "page_start": page,
        "page_end": page,
        "source_url": "x",
        "version": "1",
        "collected_at": datetime(2026, 1, 1).isoformat(),
        "chunk_type": ctype,
        "text": text,
    }


def synth():
    return [
        row("inkjet_ko", 456, 1, "일반 사양\n메모리 128 MB\n무게 6.6 kg"),
        row("inkjet_ko", 459, 1, "문서 크기 사양\nA4\n인쇄 용지 사양\n일반 용지"),
        row("inkjet_ko", 460, 1, "팩스 사양\n지원\n복사 사양\n600 dpi"),
        row("inkjet_ko", 460, 2, "복사 사양\n600 dpi"),  # '복사 사양' 은 같은 쪽 중복 제목 → 1회
        row("laser_ko", 622, 1, "일반 사양\nx", sp="Home > 부록 > 사양", models=("HL-L2464DW",)),
        row("laser_ko", 624, 1, "문서 크기 사양\ny", models=("HL-L2464DW",)),
        row("laser_ko", 625, 1, "팩스 사양\nz", models=("HL-L2464DW",)),
        row(
            "inkjet_ko",
            100,
            1,
            "프린터 사양\n짧은 절은 3개 미만이라 구성 단위 없음",
            sp="Home > 인쇄 > 기타",
        ),
    ]


class Structure(unittest.TestCase):
    def setUp(self):
        self.si = StructureIndex(synth())

    def test_order_by_page_and_dedupe(self):
        key = ("inkjet_ko", "부록 > 사양")
        self.assertEqual(
            self.si.tables[key],
            [
                (456, "일반 사양"),
                (459, "문서 크기 사양"),
                (459, "인쇄 용지 사양"),
                (460, "팩스 사양"),
                (460, "복사 사양"),
            ],
        )

    def test_intent_gating_and_text_is_verbatim_titles(self):
        self.assertEqual(
            self.si.units("DCP-T830DW 사양 절에는 어떤 표가 어떤 순서로 있나요?", ["DCP-T830DW"])[
                0
            ].text.count("\n"),
            5,
        )
        self.assertEqual(
            self.si.units("DCP-T830DW 사양 의 메모리는 얼마인가요?", ["DCP-T830DW"]), []
        )  # 구조 의도 없음
        u = self.si.units("DCP-T830DW 사양 구성 순서를 알려주세요", ["DCP-T830DW"])[0]
        self.assertIn("2. 문서 크기 사양 (PDF 459쪽)", u.text)
        self.assertTrue(
            is_evidence_only(u.chunk_id) and u.chunk_id.startswith("inkjet_ko:p0456:96")
        )
        self.assertEqual(
            (u.page_start, u.page_end), (456, 456)
        )  # 다른 쪽을 덮는 것으로 오인되지 않음

    def test_model_selects_document_and_small_sections_skipped(self):
        us = self.si.units("HL-L2464DW 사양 구성 순서는?", ["HL-L2464DW"])
        self.assertEqual([u.document_id for u in us], ["laser_ko"])
        self.assertEqual(self.si.units("기타 구성 순서", []), [])  # 표 제목 3개 미만
        both = self.si.units("사양 구성 순서는?", [])
        self.assertEqual({u.document_id for u in both}, {"inkjet_ko", "laser_ko"})

    def test_anchor_partial_for_structure_unit(self):
        chunks = {c["chunk_id"]: Chunk.model_validate(c) for c in synth()}
        u = self.si.units("DCP-T830DW 사양 구성 순서", ["DCP-T830DW"])[0]
        a = AnchorIndex(chunks).anchor(u)
        self.assertIsNotNone(a)
        self.assertEqual((a.document_id, a.page_start), ("inkjet_ko", 456))

    def test_assembler_flag_off_is_identity_and_on_adds_front_unit(self):
        class Rel:
            structure = StructureIndex(synth())

        base = [Chunk.model_validate(synth()[0])]
        q = "DCP-T830DW 사양 절의 구성 순서를 알려주세요"
        off = Assembler(Rel(), {"F10"}, "lite").assemble(q, ["DCP-T830DW"], base, [])
        on = Assembler(Rel(), {"FST"}, "lite").assemble(q, ["DCP-T830DW"], base, [])
        self.assertEqual([u.id for u in off.units], [base[0].chunk_id])
        self.assertEqual(len(on.units), 2)
        self.assertEqual(on.units[0].origin, "structure")
        self.assertIn("structure", {a["origin"] for a in on.log["added"]})
        # 구조 의도가 없는 질문은 그대로
        self.assertEqual(
            len(
                Assembler(Rel(), {"FST"}, "lite")
                .assemble("메모리는 얼마인가요?", [], base, [])
                .units
            ),
            1,
        )


@unittest.skipUnless(CH.is_file(), "기존 조각 청크 파일 없음")
class RealChunks(unittest.TestCase):
    def test_spec_section_outline_reconstructed_from_existing_chunks(self):
        si = StructureIndex.from_jsonl(CH)
        ink = [t for _, t in si.tables[("inkjet_ko", "부록 > 사양")]]
        las = [t for _, t in si.tables[("laser_ko", "부록 > 사양")]]
        self.assertEqual((len(ink), ink[0], ink[-1]), (11, "일반 사양", "컴퓨터 요구 사항 사양"))
        self.assertEqual((len(las), las[0], las[-1]), (9, "일반 사양", "컴퓨터 요구 사항 사양"))
        pages = [p for p, _ in si.tables[("inkjet_ko", "부록 > 사양")]]
        self.assertEqual(pages, sorted(pages))
        # 본문은 실제 청크 줄과 일치(요약·추정 없음)
        text = {json.loads(x)["text"] for x in CH.read_text(encoding="utf-8").splitlines()}
        alltext = "\n".join(text)
        for _, t in si.tables[("inkjet_ko", "부록 > 사양")]:
            self.assertIn(t, alltext)


@unittest.skipUnless((WORK / "af/p2/data/AF-07d/chunks.jsonl").is_file(), "AF-07d 데이터 없음")
class EvidenceOnlyBodies(unittest.TestCase):
    def test_all_evidence_only_ids_resolve_deterministically(self):
        from af_ultimate.relidx import RelIndex

        rel = RelIndex(WORK, REPO)
        a, amb_a = rel.evidence_only_index()
        b, amb_b = RelIndex(WORK, REPO).evidence_only_index()
        self.assertGreater(len(a), 50)
        self.assertEqual((sorted(a), sorted(amb_a)), (sorted(b), sorted(amb_b)))  # 결정적
        self.assertTrue(all(is_evidence_only(k) for k in a))
        self.assertTrue(all(a[k].text.strip() for k in a))


class RelevanceGuard(unittest.TestCase):
    def mk(self, cid, text, doc="inkjet_ko", page=10):
        return Chunk.model_validate(row(doc, page, cid, text))

    def test_guard_keeps_slot_more_relevant_than_displaced(self):
        q = "DCP-T830DW 무선 LAN 설정 방법은 무엇인가요?"
        core = [self.mk(i, f"본문 {i} " + "가" * 80, page=10 + i) for i in range(1, 5)]
        slot = self.mk(1, "무선 LAN 설정 방법 " + "나" * 60, doc="qsg_inkjet_ko", page=5)
        disp = self.mk(9, "다" * 40, page=20)
        ranked = [c.chunk_id for c in core] + [disp.chunk_id]
        plain = Assembler(None, {"F14"}, "lite").assemble(q, [], core + [slot], [disp], ranked)
        guard = Assembler(None, {"F14Q"}, "lite").assemble(q, [], core + [slot], [disp], ranked)
        self.assertNotIn(
            slot.chunk_id, [u.id for u in plain.units]
        )  # F14 는 문서 커버리지를 보지 않음(알려진 위험)
        self.assertIn(slot.chunk_id, [u.id for u in guard.units])
        self.assertEqual(guard.log["f14"]["kept"][0]["why"], "question_relevance")

    def test_guard_still_swaps_when_displaced_is_as_relevant(self):
        q = "DCP-T830DW 메모리 용량은 얼마인가요?"
        core = [self.mk(i, "본문 " + "가" * 80, page=10 + i) for i in range(1, 5)]
        slot = self.mk(1, "관련 없는 포장 안내 " + "나" * 60, doc="qsg_inkjet_ko", page=5)
        disp = self.mk(9, "메모리 용량 128 MB " + "다" * 50, page=20)
        ranked = [c.chunk_id for c in core] + [disp.chunk_id]
        r = Assembler(None, {"F14Q"}, "lite").assemble(q, [], core + [slot], [disp], ranked)
        self.assertIn(disp.chunk_id, [u.id for u in r.units])


if __name__ == "__main__":
    unittest.main()
