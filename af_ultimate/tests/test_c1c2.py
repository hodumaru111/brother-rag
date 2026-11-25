"""C0 무결성·C1/C2 기술 시험(개발 사본, #121 소스 위). C0 설치/AF 캐시가 없으면 skip."""

import json
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORK = Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.assembler import Unit
from af_ultimate.c1c2 import dedupe_overlap

C0 = REPO / "data/processed/chunks_sub400o3p_tf.jsonl"
HAVE = C0.is_file() and (WORK / "af_c0/capture_C0.json").is_file()


def mk(cid, text, models=("DCP-T830DW",)):
    from brag.schemas import Chunk

    row = json.loads(next(open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8")))
    return Chunk.model_validate(row).model_copy(
        update={
            "chunk_id": cid,
            "text": text,
            "applicable_models": list(models),
            "document_id": cid.split(":")[0],
            "page_start": int(cid.split(":")[1][1:]),
            "page_end": int(cid.split(":")[1][1:]),
        }
    )


@unittest.skipUnless((WORK / "D0-baseline/chunks.jsonl").is_file(), "D0 청크 없음")
class Dedupe(unittest.TestCase):
    def test_overlap_removed_without_losing_any_line(self):
        a = mk("inkjet_ko:p0010:0001", "제목\n줄1 내용입니다\n줄2 내용입니다\n줄3 내용입니다")
        b = mk("inkjet_ko:p0010:0002", "줄2 내용입니다\n줄3 내용입니다\n줄4 새로운 내용")
        c = mk("inkjet_ko:p0011:0001", "줄2 내용입니다\n다른 쪽")
        out = dedupe_overlap([Unit(chunk=a), Unit(chunk=b), Unit(chunk=c)])
        union = lambda us: {ln for u in us for ln in u.chunk.text.split("\n") if ln.strip()}  # noqa: E731
        self.assertEqual(union(out), union([Unit(chunk=a), Unit(chunk=b), Unit(chunk=c)]))
        self.assertEqual(out[1].chunk.text, "줄4 새로운 내용")
        self.assertIn("줄2 내용입니다", out[2].chunk.text)  # 다른 쪽 줄은 지우지 않음
        self.assertEqual(
            [u.id for u in out],
            ["inkjet_ko:p0010:0001", "inkjet_ko:p0010:0002", "inkjet_ko:p0011:0001"],
        )

    def test_fully_duplicated_chunk_dropped_but_page_remains(self):
        a = mk("inkjet_ko:p0010:0001", "가나다라마바\n사아자차카타")
        b = mk("inkjet_ko:p0010:0002", "가나다라마바")
        out = dedupe_overlap([Unit(chunk=a), Unit(chunk=b)])
        self.assertEqual([u.id for u in out], ["inkjet_ko:p0010:0001"])


@unittest.skipUnless(HAVE, "C0 설치·캡처 없음")
class C0Install(unittest.TestCase):
    def test_c0_install_integrity(self):
        import hashlib

        self.assertEqual(
            hashlib.sha256(C0.read_bytes()).hexdigest(),
            "8c7ddcbae8a1aa1e3b3875efb142982fcd7b6236c0735ba08b15d3851e7e88fc",
        )
        meta = json.loads(
            (REPO / "data/index.sub400o3ptf/index_meta.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            (
                meta["chunk_count"],
                meta["dimension"],
                meta["embedding_model"],
                len(meta["batch_files"]),
            ),
            (2727, 1536, "text-embedding-3-small", 86),
        )

    def test_f08_never_adds_other_model_footnotes(self):
        from af_ultimate.c1c2 import f08_units
        from af_ultimate.relidx import RelIndex

        rel = RelIndex(WORK, REPO)
        cap = json.load(open(WORK / "af_c0/capture_C0.json", encoding="utf-8"))["rows"]
        from brag.generate.store import ChunkStore

        store = ChunkStore.from_jsonl(C0)
        n = 0
        for r in cap[:120]:
            units = [Unit(chunk=store.get(i)) for i in r["context"] if store.get(i)]
            out, _ = f08_units(rel, dedupe_overlap(units), r["question"], r["models"])
            for u in out:
                if u.origin == "footnote" and r["models"]:
                    self.assertTrue(
                        set(r["models"]) & set(u.chunk.applicable_models), (r["qid"], u.id)
                    )
                    n += 1
        self.assertGreater(n, 0)

    def test_c2_citation_contract_on_c0_store(self):
        from af_ultimate.c1c2 import f08_units
        from af_ultimate.citation import AnchorIndex, finalize
        from af_ultimate.relidx import RelIndex
        from brag.app import convert as CV
        from brag.generate.store import ChunkStore
        from brag.schemas import FINAL_STAGE_ORDER, PipelineResult, RetrievalHit, Status

        rel = RelIndex(WORK, REPO)
        store = ChunkStore.from_jsonl(C0)
        anch = AnchorIndex(store._by_id)
        cap = json.load(open(WORK / "af_c0/capture_C0.json", encoding="utf-8"))["rows"]
        doc_map = {"inkjet_ko": "A", "laser_ko": "B", "qsg_inkjet_ko": "C", "qsg_laser_ko": "D"}
        n_fn = 0
        for r in cap[:100]:
            ids = [i for i in r["ranked"] if store.get(i)]
            hits = [
                RetrievalHit(
                    chunk_id=i,
                    rank=k,
                    score=1.0,
                    document_id=store.get(i).document_id,
                    page_start=store.get(i).page_start,
                    page_end=store.get(i).page_end,
                    applicable_models=store.get(i).applicable_models,
                )
                for k, i in enumerate(ids, 1)
            ]
            units = [Unit(chunk=store.get(i)) for i in r["context"] if store.get(i)]
            units, nf = f08_units(rel, dedupe_overlap(units), r["question"], r["models"])
            n_fn += nf
            res = PipelineResult(
                answer="a",
                status=Status.ANSWERED,
                citations=[u.id for u in units],
                retrieval={FINAL_STAGE_ORDER[0]: hits},
                detected_models=list(r["models"]),
            )
            res, _ = finalize(res, units, anch, partial=True)
            kept, dropped = CV.valid_citation_chunks(res, store.get)
            self.assertEqual(dropped, 0, r["qid"])
            self.assertLessEqual(len(CV.build_evidence(kept, doc_map)), 5)
        self.assertGreater(n_fn, 0)

    def test_c1_index_integrity_and_contract(self):
        import hashlib

        from af_ultimate.c1c2 import f08_units
        from af_ultimate.citation import AnchorIndex, finalize
        from af_ultimate.relidx import RelIndex
        from brag.app import convert as CV
        from brag.generate.store import ChunkStore
        from brag.schemas import FINAL_STAGE_ORDER, PipelineResult, RetrievalHit, Status

        c1 = REPO / "data/processed/chunks_c1.jsonl"
        sha = "2a77ee1317632190869de615497ac4af4c985e8887071478995e3513fc7399d6"
        self.assertEqual(hashlib.sha256(c1.read_bytes()).hexdigest(), sha)
        meta = json.loads((REPO / "data/index.c1/index_meta.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (
                meta["chunks_sha256"],
                meta["chunk_count"],
                meta["dimension"],
                meta["reused"],
                meta["embedded"],
            ),
            (sha, 2707, 1536, 2635, 72),
        )
        ids, dims = [], set()
        for fn in meta["batch_files"]:
            b = json.loads((REPO / "data/index.c1" / fn).read_text(encoding="utf-8"))
            ids += b["chunk_ids"]
            dims |= {len(v) for v in b["vectors"]}
        store = ChunkStore.from_jsonl(c1)
        self.assertEqual(
            ids, [json.loads(x)["chunk_id"] for x in c1.read_text(encoding="utf-8").splitlines()]
        )
        self.assertEqual(dims, {1536})
        tf = [c for c in store._by_id.values() if c.chunk_type == "table_row"]
        self.assertEqual((len(tf), {c.model_tag_source for c in tf}), (72, {"table_row"}))
        rel, anch = RelIndex(WORK, REPO), AnchorIndex(store._by_id)
        for r in json.load(open(WORK / "af_c0/capture_C0.json", encoding="utf-8"))["rows"][:80]:
            units = [Unit(chunk=store.get(i)) for i in r["context"] if store.get(i)]
            units, _ = f08_units(rel, dedupe_overlap(units), r["question"], r["models"])
            hits = [
                RetrievalHit(
                    chunk_id=u.id,
                    rank=k,
                    score=1.0,
                    document_id=u.chunk.document_id,
                    page_start=u.chunk.page_start,
                    page_end=u.chunk.page_end,
                    applicable_models=u.chunk.applicable_models,
                )
                for k, u in enumerate(units, 1)
                if u.origin != "footnote"
            ]
            res = PipelineResult(
                answer="a",
                status=Status.ANSWERED,
                citations=[u.id for u in units],
                retrieval={FINAL_STAGE_ORDER[0]: hits},
                detected_models=list(r["models"]),
            )
            res, _ = finalize(res, units, anch, partial=True)
            _, dropped = CV.valid_citation_chunks(res, store.get)
            self.assertEqual(dropped, 0, r["qid"])


if __name__ == "__main__":
    unittest.main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 시험 구조상 의도)
