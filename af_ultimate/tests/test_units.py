"""AF-ULTIMATE 단위 테스트 (합성 데이터, 파일·API 의존 없음 + 실제 데이터 검사는 데이터가 있을 때만)."""

import inspect
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
from af_ultimate import rules, verify
from af_ultimate import text as T
from af_ultimate.assembler import PRESETS, Assembler
from brag.schemas import Chunk, ChunkType


def ch(
    cid, txt, models=("DCP-T830DW",), page=10, tag="document", section="일반 사양", doc="inkjet_ko"
):
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="inkjet_manual",
        applicable_models=list(models),
        model_tag_source=tag,
        title="온라인 사용자 설명서",
        section=section,
        section_path="Home > 부록 > " + section,
        page_start=page,
        page_end=page,
        source_url="https://x",
        version="v0",
        collected_at="2026-11-20T00:00:00+09:00",
        chunk_type=ChunkType.TEXT,
        text=txt,
    )


class FakeRel:
    def __init__(
        self,
        chunks,
        atoms=None,
        parent=None,
        fn=None,
        same_row=None,
        conflicts=None,
        prev=None,
        nxt=None,
        proc=(),
    ):
        self.ev = {c.chunk_id: c for c in chunks}
        self.atoms = atoms or {}
        self.parent = parent or {}
        self._fn = fn or {}
        self.fn = {k: [1] for k in self._fn}
        self.same_row = same_row or {}
        self.conflicts = conflicts or {}
        self._prev = prev or {}
        self._next = nxt or {}
        self._proc = set(proc)

    def footnote_units(self, a):
        return self._fn.get(a, [])

    def heading_unit(self, a):
        return None

    def prev_tail(self, p):
        return self._prev.get(p)

    def next_head(self, p):
        return self._next.get(p)

    def is_procedure_page(self, p):
        return p in self._proc


PAGE = "Home > 부록 > 일반 사양\n일반 사양\n소비 전력\n절전 약 0.8W\n무게\n약 9.5 kg\n치수\n420 mm"
PARENT = ch("inkjet_ko:p0010:0001", PAGE)
ATOM_W = ch("inkjet_ko:p0010:2001", "일반 사양\n무게\n약 9.5 kg", tag="table_row")
ATOM_P = ch("inkjet_ko:p0010:2002", "일반 사양\n소비 전력\n절전 약 0.8W", tag="table_row")
ATOMS = {
    a.chunk_id: {"fact_metadata": {"item": it}, "source_refs": {"line_idxs": []}}
    for a, it in ((ATOM_W, "무게"), (ATOM_P, "소비 전력"))
}
PAR = {ATOM_W.chunk_id: PARENT.chunk_id, ATOM_P.chunk_id: PARENT.chunk_id}


class TestText(unittest.TestCase):
    def test_range_and_model_digits(self):
        a = T.fact_atoms("DCP-T730DW 210 - 355.6mm")
        self.assertIn("210mm", a)
        self.assertIn("355.6mm", a)
        self.assertFalse(any("730" in x for x in a))


class TestRules(unittest.TestCase):
    def test_types(self):
        self.assertEqual(rules.classify("DCP-T830DW의 무게는 몇 kg인가요?")["type"], "spec")
        self.assertEqual(
            rules.classify("HL-L2464DW와 MFC-L2805DW의 소비 전력은 각각 얼마인가요?")["type"],
            "compare",
        )
        self.assertEqual(rules.classify("프린트 헤드를 청소하려면 어떻게 하나요?")["type"], "howto")

    def test_formats_only_from_question(self):
        self.assertEqual(rules.output_formats("표로 정리해 주세요"), ["table"])
        self.assertEqual(rules.output_formats("무게는?"), [])


class TestVerify(unittest.TestCase):
    def test_context_checks(self):
        u = [(["DCP-T830DW"], "document", "설명 텍스트")]
        self.assertIn(
            "no_numeric_evidence", verify.verify_context("DCP-T830DW의 무게는 몇 kg?", u)["issues"]
        )
        self.assertTrue(
            any(
                i.startswith("model_not_covered")
                for i in verify.verify_context(
                    "MFC-T930DW의 무게는 몇 kg?", [(["DCP-T830DW"], "document", "9.5 kg")]
                )["issues"]
            )
        )
        self.assertIn(
            "no_step_evidence", verify.verify_context("청소하려면 어떻게 하나요?", u)["issues"]
        )

    def test_answer_checks(self):
        r = verify.verify_answer(
            "DCP-T830DW와 DCP-T730DW의 무게를 표로", "DCP-T830DW는 9.5 kg [1]", ["무게 약 9.5 kg"]
        )
        self.assertIn("requested_model_missing_in_answer", r["issues"])
        self.assertIn("format_not_followed", r["issues"])
        self.assertIn(
            "number_unit_not_in_evidence",
            verify.verify_answer("무게는?", "약 12 kg [1]", ["약 9.5 kg"])["issues"],
        )
        self.assertEqual(
            verify.verify_answer("무게는?", "약 9.5 kg [1]", ["약 9.5 kg"])["issues"], []
        )  # 인용 번호 [1] 은 사실이 아님

    def test_normalize_keeps_facts(self):
        a = "1) 전원을 켭니다 2) 뚜껑을 엽니다"
        out = verify.normalize_format("단계별로 번호 목록으로 알려줘", a)
        self.assertEqual(T.fact_atoms(a), T.fact_atoms(out))
        self.assertGreaterEqual(len(re.findall(r"^\d+\)", out, re.M)), 2)
        self.assertEqual(verify.normalize_format("무게는?", "답 [1]"), "답 [1]")


class TestAssembler(unittest.TestCase):
    def mk(self, flags, preset="balanced", **kw):
        return Assembler(
            FakeRel([PARENT, ATOM_W, ATOM_P], atoms=ATOMS, parent=PAR, **kw), flags, preset
        )

    def test_no_flags_identity(self):
        r = self.mk(set()).assemble("무게는 몇 kg?", ["DCP-T830DW"], [PARENT, ATOM_W])
        self.assertEqual([u.id for u in r.units], [PARENT.chunk_id, ATOM_W.chunk_id])

    def test_f10_subsumed_atom_dropped_with_source_kept(self):
        r = self.mk({"F10"}).assemble("무게는?", ["DCP-T830DW"], [ATOM_W, PARENT])
        ids = [u.id for u in r.units]
        self.assertNotIn(ATOM_W.chunk_id, ids) or self.assertTrue(
            any(d["id"] == ATOM_W.chunk_id for u in r.units for d in u.dropped)
        )

    def test_f10_no_fact_loss(self):
        base = [PARENT, ATOM_W]
        r = self.mk({"F10"}).assemble("무게는?", ["DCP-T830DW"], base)
        before = set().union(*[T.fact_atoms(c.text) for c in base])
        after = set().union(*[T.fact_atoms(u.chunk.text) for u in r.units])
        self.assertTrue(before <= after)

    def test_f10_keeps_other_facts_on_same_page(
        self,
    ):  # 같은 쪽의 다른 사실은 중복으로 제거하지 않는다
        r = self.mk({"F10"}).assemble("무게는?", ["DCP-T830DW"], [ATOM_W, PARENT])
        txt = "\n".join(u.chunk.text for u in r.units)
        self.assertIn("0.8W", txt)
        self.assertIn("420 mm", txt)

    def test_f12_multi_ask_not_cut(self):
        many = [
            ch(f"inkjet_ko:p{p:04d}:0001", f"본문 {p} 값 {p} kg", page=p) for p in range(20, 28)
        ]
        r = self.mk({"F12"}).assemble("무게는 몇 kg이고 크기는 얼마인가요?", ["DCP-T830DW"], many)
        self.assertEqual(len(r.units), 8)

    def test_f12_confident_cuts_but_keeps_top_and_protected(self):
        many = [ATOM_W] + [
            ch(f"inkjet_ko:p{p:04d}:0001", f"본문 {p} 값 {p} kg", page=p) for p in range(20, 27)
        ]
        r = self.mk({"F12"}, "lite").assemble("무게는 몇 kg인가요?", ["DCP-T830DW"], many)
        ids = [u.id for u in r.units]
        self.assertIn(ATOM_W.chunk_id, ids)
        self.assertEqual(ids[0], ATOM_W.chunk_id)
        self.assertLess(len(ids), 8)
        self.assertGreaterEqual(len(ids), PRESETS["lite"]["spec"][0])

    def test_f08_footnote_only_for_spec_like(self):
        fn = ch("inkjet_ko:p0011:91001", "2\n측정 조건 설명", page=11)
        spec = self.mk({"F08"}, fn={ATOM_P.chunk_id: [fn]}).assemble(
            "소비 전력은 얼마인가요?", ["DCP-T830DW"], [ATOM_P]
        )
        how = self.mk({"F08"}, fn={ATOM_P.chunk_id: [fn]}).assemble(
            "청소하려면 어떻게 하나요?", ["DCP-T830DW"], [ATOM_P]
        )
        self.assertIn(fn.chunk_id, [u.id for u in spec.units])
        self.assertNotIn(fn.chunk_id, [u.id for u in how.units])
        self.assertEqual(
            [u for u in spec.units if u.id == fn.chunk_id][0].chunk.page_start, 11
        )  # 인용 쪽 = 각주 본문 쪽

    def test_f09_adds_only_requested_model_partner(self):
        other = ch(
            "inkjet_ko:p0010:2003",
            "일반 사양\n무게\n약 11 kg",
            models=("MFC-T930DW",),
            tag="table_row",
        )
        noise = ch(
            "inkjet_ko:p0010:2004",
            "일반 사양\n무게\n약 12 kg",
            models=("DCP-T530DW",),
            tag="table_row",
        )
        rel = FakeRel(
            [ATOM_W, other, noise],
            atoms=ATOMS,
            same_row={ATOM_W.chunk_id: [other.chunk_id, noise.chunk_id]},
        )
        r = Assembler(rel, {"F09"}).assemble(
            "DCP-T830DW와 MFC-T930DW의 무게는 각각 몇 kg인가요?",
            ["DCP-T830DW", "MFC-T930DW"],
            [ATOM_W],
        )
        ids = [u.id for u in r.units]
        self.assertIn(other.chunk_id, ids)
        self.assertNotIn(noise.chunk_id, ids)  # 질문에 없는 모델 사양 유입 금지

    def test_f11_only_for_howto(self):
        step = ch("inkjet_ko:p0009:94001", "1. 전원을 끕니다\n2. 커버를 엽니다", page=9)
        cur = ch("inkjet_ko:p0010:0001", "3. 카트리지를 뺍니다", page=10)
        rel = FakeRel([cur], prev={cur.chunk_id: step}, proc={cur.chunk_id})
        how = Assembler(rel, {"F11"}).assemble(
            "카트리지를 교체하려면 어떻게 하나요?", ["DCP-T830DW"], [cur]
        )
        spec = Assembler(rel, {"F11"}).assemble("무게는 몇 kg인가요?", ["DCP-T830DW"], [cur])
        self.assertEqual([u.id for u in how.units], [step.chunk_id, cur.chunk_id])
        self.assertEqual([u.id for u in spec.units], [cur.chunk_id])  # 순서: 선행 단계가 앞

    def test_f13_fallback_when_compression_breaks_coverage(self):
        cur = [
            ch("inkjet_ko:p0010:2001", "값 1", models=("DCP-T830DW",), tag="table_row"),
            ch(
                "inkjet_ko:p0011:0001",
                "9.5 kg MFC-T930DW 값",
                models=("DCP-T830DW", "MFC-T930DW"),
                page=11,
            ),
        ]
        a = Assembler(FakeRel(cur), {"F13"})
        r = a.assemble("MFC-T930DW의 무게는 몇 kg인가요?", ["MFC-T930DW"], cur)
        self.assertFalse(r.log["fallback"])

    def test_signature_has_no_gold_inputs(self):
        names = set(inspect.signature(Assembler.assemble).parameters)
        self.assertFalse({"gold", "qid", "answer", "key_facts", "gold_evidence"} & names)


class TestNoHardcoding(unittest.TestCase):
    def test_no_qid_or_question_literals_in_source(self):
        for p in (REPO / "af_ultimate").glob("*.py"):
            if p.name in ("ablate.py", "capture.py"):
                continue  # 평가 하니스(문항 로딩)는 운영 코드가 아니다
            src = p.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"\b(T-0\d\d|P-0\d\d|TG-\d\d|HB-\d\d|OH-\d\d|DEV-\d\d)\b", src), p.name
            )


@unittest.skipUnless((WORK / "af/p2/data/AF-07d/chunks.jsonl").is_file(), "AF-07d 데이터 없음")
class TestRealData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from af_ultimate.relidx import RelIndex

        cls.rel = RelIndex(WORK, REPO)

    def test_footnote_units_verbatim_and_unique_ids(self):
        ids = {}
        n = 0
        for a in self.rel.fn:
            for u in self.rel.footnote_units(a):
                tgt = [
                    c
                    for c in self.rel.ev.values()
                    if c.document_id == u.document_id
                    and c.page_start == u.page_start
                    and c.chunk_id.endswith(":0001")
                ][0]
                self.assertTrue(T.is_subsequence_lines(u.text, tgt.text), u.chunk_id)
                ids.setdefault(u.chunk_id, u.text)
                self.assertEqual(ids[u.chunk_id], u.text)
                n += 1
        self.assertGreater(n, 20)

    def test_relations_acyclic_and_valid(self):
        from collections import defaultdict

        adj = defaultdict(list)
        for e in self.rel.rel:
            self.assertNotEqual(e["from"], e["to"])
            if e["type"] in (
                "continued_topic",
                "derived_from",
                "footnote_body",
                "table_heading_on_previous_page",
            ):
                adj[e["from"]].append(e["to"])
        color = {}

        def dfs(u):
            color[u] = 1
            for v in adj.get(u, []):
                self.assertNotEqual(color.get(v), 1, f"cycle {u}->{v}")
                if not color.get(v):
                    dfs(v)
            color[u] = 2

        sys.setrecursionlimit(10000)
        for u in list(adj):
            if not color.get(u):
                dfs(u)

    def test_conflict_pairs_overlap_models(self):
        for a, lst in self.rel.conflicts.items():
            for b, _ in lst:
                self.assertTrue(
                    set(self.rel.atoms[a]["fact_metadata"]["target_models"])
                    & set(self.rel.atoms[b]["fact_metadata"]["target_models"])
                )

    def test_prev_tail_is_verbatim_lines(self):
        n = 0
        for pid in self.rel.prv:
            u = self.rel.prev_tail(pid)
            if u is None:
                continue
            src = self.rel.ev[self.rel.prv[pid]]
            self.assertTrue(T.is_subsequence_lines(u.text, src.text))
            n += 1
        self.assertGreater(n, 10)


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
