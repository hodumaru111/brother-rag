"""리랭커 교체 계약 시험: 가짜 리랭커(순서만 바꿈)로 185문항 캡처에서 메타데이터 보존·집합 불변·모델 혼입 0·인용 계약을 확인. 데이터 없으면 skip."""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
CAP = WORK / "af_ultimate/capture/capture_AF-07d.json"
HAVE = CAP.is_file() and (WORK / "af/p2/data/AF-02v2/payload.jsonl").is_file()
from af_ultimate.assembler import Assembler
from af_ultimate.citation import AnchorIndex, finalize
from af_ultimate.relidx import RelIndex
from af_ultimate.rerank_contract import IdentityReranker, ReverseReranker, ShuffleReranker
from af_ultimate.text import unit_atoms
from brag.app import convert as CV
from brag.generate.store import ChunkStore
from brag.schemas import FINAL_STAGE_ORDER, PipelineResult, RetrievalHit, Status


@unittest.skipUnless(HAVE, "캡처·AF 데이터 없음")
class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rel = RelIndex(WORK, REPO)
        cls.cap = json.load(open(CAP, encoding="utf-8"))["rows"]
        cls.store = ChunkStore(cls.rel.ev.values())
        cls.anch = AnchorIndex(cls.rel.ev)

    def hits(self, q):
        ids = [i for i in q["ranked"] if i in self.rel.ev]
        return [
            RetrievalHit(
                chunk_id=i,
                rank=n,
                score=1.0 / n,
                document_id=self.rel.ev[i].document_id,
                page_start=self.rel.ev[i].page_start,
                page_end=self.rel.ev[i].page_end,
                applicable_models=list(self.rel.ev[i].applicable_models),
            )
            for n, i in enumerate(ids, 1)
        ]

    def test_contract_over_rerankers(self):
        doc_map = {"inkjet_ko": "A", "laser_ko": "B", "qsg_inkjet_ko": "C", "qsg_laser_ko": "D"}
        checked = 0
        for rr in (IdentityReranker(), ReverseReranker(), ShuffleReranker(1), ShuffleReranker(2)):
            for q in self.cap[:60]:
                hits_all = rr.rerank(
                    q["question"], self.hits(q), 999
                )  # 최종 단계 hits 전체(후보 포함)
                hs = hits_all[:8]
                self.assertEqual([h.rank for h in hs], list(range(1, len(hs) + 1)))
                for h in hs:  # ① 메타데이터 보존
                    c = self.rel.ev[h.chunk_id]
                    self.assertEqual(
                        (h.document_id, h.page_start, h.page_end, h.applicable_models),
                        (c.document_id, c.page_start, c.page_end, c.applicable_models),
                    )
                base = [self.rel.ev[h.chunk_id] for h in hs]
                rest = [
                    self.rel.ev[i]
                    for i in q["ranked"]
                    if i in self.rel.ev and i not in {h.chunk_id for h in hs}
                ]
                full = Assembler(
                    self.rel, {"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced"
                ).assemble(q["question"], q["models"], base, rest)
                for u in full.units:  # ③ 모델 혼입 0
                    if q["models"]:
                        self.assertTrue(
                            set(q["models"]) & set(u.chunk.applicable_models), (q["qid"], u.id)
                        )
                # 인용 계약: 모든 단위를 인용해도 convert 검증 통과(근거 전용 단위는 앵커로 치환)
                res = PipelineResult(
                    answer="a",
                    status=Status.ANSWERED,
                    citations=[u.id for u in full.units],
                    retrieval={FINAL_STAGE_ORDER[0]: hits_all},
                    detected_models=list(q["models"]),
                )
                res, _ = finalize(res, full.units, self.anch)
                kept, dropped = CV.valid_citation_chunks(res, self.store.get)
                self.assertEqual(dropped, 0, q["qid"])
                self.assertLessEqual(len(CV.build_evidence(kept, doc_map)), 5)
                # ② 순서 무관: F08/F09/F10 결과 집합은 같은 근거 집합이면 순서와 무관(F11 은 '최대 2개 선택'이 순위 순이라 순위 의존 — 의도된 동작, 아래에서 상한만 확인)
                a = {
                    u.id
                    for u in Assembler(self.rel, {"F08", "F09", "F10"}, "balanced")
                    .assemble(q["question"], q["models"], base, rest)
                    .units
                }
                b = {
                    u.id
                    for u in Assembler(self.rel, {"F08", "F09", "F10"}, "balanced")
                    .assemble(q["question"], q["models"], list(reversed(base)), rest)
                    .units
                }
                self.assertEqual(a, b, q["qid"])
                self.assertLessEqual(
                    sum(1 for u in full.units if u.id.rsplit(":", 1)[1][:2] in ("94", "95")),
                    4,
                    q["qid"],
                )
                # F10 은 '숫자+단위(화이트리스트)' 사실 원자를 잃지 않음
                f10 = Assembler(self.rel, {"F10", "F13"}, "balanced").assemble(
                    q["question"], q["models"], base, rest
                )
                self.assertTrue(
                    unit_atoms("\n".join(c.text for c in base))
                    <= unit_atoms("\n".join(u.chunk.text for u in f10.units)),
                    q["qid"],
                )
                checked += 1
        self.assertEqual(checked, 240)


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 시험 구조상 의도)
