"""F14 근거 보존 단위 시험(합성 fixture, 데이터·API 0회) + 데이터가 있으면 185문항 불변식(조립 단계 진단)."""

import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
from af_ultimate.assembler import Assembler  # noqa: E402
from brag.schemas import Chunk  # noqa: E402

Q1 = "DCP-T830DW의 기본 메모리 용량은 몇 MB인가요?"
Q2 = "DCP-T830DW와 MFC-T930DW의 메모리 용량은 각각 몇 MB인가요?"


def mk(cid, text="가" * 100, models=("DCP-T830DW",), src="document", doc="inkjet_ko", page=1):
    return Chunk(
        chunk_id=f"{doc}:p{page:04d}:{cid}",
        document_id=doc,
        document_type="inkjet_manual",
        applicable_models=list(models),
        model_tag_source=src,
        title="t",
        page_start=page,
        page_end=page,
        source_url="x",
        version="1",
        collected_at=datetime(2026, 1, 1),
        text=text,
    )


def ids(units):
    return [u.chunk.chunk_id.rsplit(":", 1)[1] for u in units]


def run(flags, q, base, cands, ranked):
    return Assembler(None, flags, "lite").assemble(q, [], base, cands, ranked)


class F14(unittest.TestCase):
    def setUp(self):
        self.core = [mk(f"000{i}", page=10 + i) for i in range(1, 5)]
        self.inj = mk(
            "0001", "나" * 100, doc="qsg_inkjet_ko", page=5
        )  # 문서 보장 슬롯(검색 상위 K 밖)
        self.disp = mk("0001", "다" * 100, page=20)  # 검색 5위에서 밀려난 근거
        self.ranked = [c.chunk_id for c in self.core] + [self.disp.chunk_id]
        self.base = self.core + [self.inj]

    def test_disabled_is_identity(self):
        r = run(set(), Q1, self.base, [self.disp], self.ranked)
        self.assertEqual([u.id for u in r.units], [c.chunk_id for c in self.base])
        self.assertNotIn("f14", r.log)

    def test_swaps_displaced_core_for_injected_slot_same_budget(self):
        r = run({"F14"}, Q1, self.base, [self.disp], self.ranked)
        got = [u.id for u in r.units]
        self.assertIn(self.disp.chunk_id, got)
        self.assertNotIn(self.inj.chunk_id, got)
        self.assertLessEqual(
            sum(len(u.chunk.text) for u in r.units), sum(len(c.text) for c in self.base)
        )
        self.assertEqual(len(got), len(self.base))
        self.assertEqual(r.log["f14"]["swapped"][0]["out"], self.inj.chunk_id)

    def test_budget_never_exceeded(self):
        big = mk("0001", "라" * 300, page=21)
        r = run({"F14"}, Q1, self.base, [big], self.ranked[:4] + [big.chunk_id])
        self.assertEqual([u.id for u in r.units], [c.chunk_id for c in self.base])
        self.assertEqual(r.log["f14"]["skipped"][0]["why"], "budget")

    def test_other_model_not_restored(self):  # 같은 수치라도 다른 모델 근거는 되돌리지 않는다
        other = mk("0001", "다" * 100, models=("MFC-T930DW",), page=22)
        r = run({"F14"}, Q1, self.base, [other], self.ranked[:4] + [other.chunk_id])
        self.assertNotIn(other.chunk_id, [u.id for u in r.units])
        self.assertEqual(r.log["f14"]["skipped"][0]["why"], "model_mismatch")

    def test_model_coverage_protected(self):  # 슬롯이 질문 모델 하나의 유일한 근거면 유지
        core = [
            mk(f"000{i}", "DCP-T830DW 메모리 " + "가" * 80, page=10 + i, src="table_row")
            for i in range(1, 5)
        ]
        inj = mk(
            "0001",
            "MFC-T930DW 메모리 " + "나" * 80,
            models=("MFC-T930DW",),
            doc="qsg_inkjet_ko",
            page=5,
        )
        disp = mk("0001", "DCP-T830DW 메모리 " + "다" * 80, page=20, src="table_row")
        ranked = [c.chunk_id for c in core] + [disp.chunk_id]
        r = run({"F14"}, Q2, core + [inj], [disp], ranked)
        self.assertIn(inj.chunk_id, [u.id for u in r.units])
        self.assertEqual(r.log["f14"]["kept"][0]["why"], "model_coverage")

    def test_no_injected_or_no_ranking_is_noop(self):
        r = run({"F14"}, Q1, self.core, [self.disp], self.ranked)
        self.assertEqual(len(r.units), 4)
        r = run({"F14"}, Q1, self.base, [self.disp], None)
        self.assertEqual([u.id for u in r.units], [c.chunk_id for c in self.base])
        self.assertEqual(r.log["f14"]["skipped"], ["no_ranked_ids_or_cands"])

    def test_no_state_between_requests(self):
        a = Assembler(None, {"F14"}, "lite")
        first = [
            u.id for u in a.assemble(Q1, ["DCP-T830DW"], self.base, [self.disp], self.ranked).units
        ]
        other = mk("0001", "다" * 90, page=30)
        a.assemble(
            Q1, ["DCP-T830DW"], self.core + [self.inj], [other], self.ranked[:4] + [other.chunk_id]
        )
        again = [
            u.id for u in a.assemble(Q1, ["DCP-T830DW"], self.base, [self.disp], self.ranked).units
        ]
        self.assertEqual(first, again)


RUN_DIR = Path(
    os.environ.get("AF_R_HYBRID_DIR") or WORK / "af_r_hybrid"
)  # r_study --hybrid-only 출력 폴더(현재 프로필)
HAVE = (WORK / "af_ultimate/capture/capture_AF-07d.json").is_file() and (
    RUN_DIR / "run_AF_nr_k5.json"
).is_file()


class KnownRisks(unittest.TestCase):
    """특성화 시험: 현재 F14 가 '모델 커버리지'만 보고 판단하기 때문에 생기는 한계를 기록한다(좋은 동작이라는 뜻이 아님). 규칙을 바꾸면 이 시험도 함께 검토한다."""

    def setUp(self):
        self.core = [mk(f"000{i}", page=10 + i) for i in range(1, 5)]
        self.disp = mk("0001", "다" * 100, page=20)
        self.ranked = [c.chunk_id for c in self.core] + [self.disp.chunk_id]

    def test_document_coverage_slot_removed_when_model_still_covered(self):
        qsg = mk(
            "0001", "나" * 100, doc="qsg_inkjet_ko", page=5
        )  # 빠른 설정 가이드 슬롯(문서 커버리지 목적)
        r = run({"F14"}, Q1, self.core + [qsg], [self.disp], self.ranked)
        self.assertNotIn(
            qsg.chunk_id, [u.id for u in r.units]
        )  # 문서 커버리지(QSG)는 보존되지 않는다 → 위험

    def test_footnote_or_condition_slot_not_recognized(self):
        fn = mk("0001", "※ 단, 조건: " + "나" * 90, doc="qsg_inkjet_ko", page=5)
        self.disp = mk("0001", "다" * 40, page=20)  # 예산 안(더 짧음)
        self.ranked[-1] = self.disp.chunk_id
        r = run({"F14"}, Q1, self.core + [fn], [self.disp], self.ranked)
        self.assertNotIn(
            fn.chunk_id, [u.id for u in r.units]
        )  # 각주·조건 슬롯도 보호하지 않는다 → 위험

    def test_compound_question_single_model_requirements_not_tracked(self):
        q = "DCP-T830DW의 메모리 용량과 인쇄 속도는 각각 얼마인가요?"
        sp = mk("0001", "인쇄 속도 " + "나" * 90, doc="qsg_inkjet_ko", page=5)
        self.disp = mk("0001", "다" * 40, page=20)  # 예산 안(더 짧음)
        self.ranked[-1] = self.disp.chunk_id
        r = run({"F14"}, q, self.core + [sp], [self.disp], self.ranked)
        self.assertNotIn(
            sp.chunk_id, [u.id for u in r.units]
        )  # 질문 요구사항(슬롯) 단위 보호 없음 → 위험

    def test_displaced_duplicate_or_irrelevant_still_restored(self):
        dup = mk("0001", self.core[0].text, page=11)  # 기존 근거와 같은 본문(중복)
        qsg = mk("0001", "나" * 100, doc="qsg_inkjet_ko", page=5)
        r = run(
            {"F14"},
            Q1,
            self.core + [qsg],
            [dup],
            self.core and [c.chunk_id for c in self.core] + [dup.chunk_id],
        )
        self.assertIn(
            dup.chunk_id, [u.id for u in r.units]
        )  # 관련성·중복 판단 없음(F10 이 뒤에서 정리) → 위험


@unittest.skipUnless(HAVE, "하이브리드 실행 결과(AF_R_HYBRID_DIR)·AF 데이터 없음")
class Invariants(unittest.TestCase):
    def test_lite_f14_invariants_on_recorded_contexts(self):
        # 사용 범위: 팀 DEV30(정답 근거 있는 문항)만. 미승인·출처 불명 문항은 열지 않는다
        from af_ultimate import e_trace as T
        from af_ultimate.relidx import RelIndex

        rows, byq, d0, meta = T.load(RUN_DIR)
        rel = RelIndex(WORK, REPO)
        T.REL = rel
        a = T.stage_table(rel, d0, meta, byq, rows, *T.EP["EP0"])
        b = T.stage_table(rel, d0, meta, byq, rows, *T.EP["EP1"])
        c = T.compare(a, b)
        self.assertEqual(c["hit_any_worse"], 0)
        self.assertEqual(c["full_any_worse"], 0)
        self.assertEqual(c["steps_hit_worse"], 0)
        self.assertEqual(c["anchor_bad_B"], 0)
        self.assertEqual(c["leak_B"], c["leak_A"])
        # 예산: F14 단계는 입력(기준) 컨텍스트 글자 수를 늘리지 않는다
        for v in b.values():
            self.assertLessEqual(
                v["m"]["f14"]["tok_est"] if "f14" in v["m"] else 0, v["m"]["base"]["tok_est"]
            )


if __name__ == "__main__":
    unittest.main()
