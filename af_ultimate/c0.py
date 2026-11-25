"""C0(#121 운영 구성 6b4fa98: 조각 청크 400자 + 표 사실 보충 칸, 근거 9, v10) 무결성 검증과 오프라인 재현(질의 임베딩·질문 분해 캐시 replay, API 0회).
사용: python -m af_ultimate.c0 check <출력 json>   /   python -m af_ultimate.c0 capture <출력 json>"""

import hashlib
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
os.chdir(REPO)
CHUNKS = REPO / "data/processed/chunks_sub400o3p_tf.jsonl"
INDEX = REPO / "data/index.sub400o3ptf"
CFG = REPO / "configs/experiments/B_hybrid_minmax_rerank_v10_sub400o3p_tf_k9.yaml"
EXPECT_SHA = "8c7ddcbae8a1aa1e3b3875efb142982fcd7b6236c0735ba08b15d3851e7e88fc"


def check(out):
    from brag.generate.store import ChunkStore

    res = {}
    b = CHUNKS.read_bytes()
    res["sha256_ok"] = hashlib.sha256(b).hexdigest() == EXPECT_SHA
    store = ChunkStore.from_jsonl(CHUNKS)  # 스키마·ID 규칙 검증(실패 시 예외)
    chunks = [json.loads(x) for x in b.decode("utf-8").splitlines()]
    ids = [c["chunk_id"] for c in chunks]
    meta = json.loads((INDEX / "index_meta.json").read_text(encoding="utf-8"))
    vec_ids, dims, tokens = [], set(), 0
    for fn in meta["batch_files"]:
        bt = json.loads((INDEX / fn).read_text(encoding="utf-8"))
        vec_ids += bt["chunk_ids"]
        dims |= {len(v) for v in bt["vectors"]}
        tokens += bt.get("usage_tokens", 0)
    res.update(
        {
            "chunks": len(chunks),
            "unique_ids": len(set(ids)) == len(ids),
            "meta_chunks_sha_ok": meta["chunks_sha256"] == EXPECT_SHA,
            "meta_count_ok": meta["chunk_count"] == len(chunks),
            "batches": len(meta["batch_files"]),
            "vector_ids_equal_chunk_ids_in_order": vec_ids == ids,
            "dims": sorted(dims),
            "meta_model": meta["embedding_model"],
            "meta_dim": meta["dimension"],
            "reused": meta["reused"],
            "embedded": meta["embedded"],
            "usage_tokens_sum": tokens,
            "store_len": len(store._by_id),
        }
    )
    types = Counter(c["chunk_type"] for c in chunks)
    res["chunk_types"] = dict(types)
    tf = [c for c in chunks if c["chunk_type"] == "table_row"]
    res["tablefact_chunks"] = len(tf)
    res["tablefact_tag_sources"] = dict(Counter(c["model_tag_source"] for c in tf))
    d0 = {
        (json.loads(x)["document_id"], json.loads(x)["page_start"])
        for x in (WORK / "D0-baseline/chunks.jsonl").read_text(encoding="utf-8").splitlines()
    }
    res["pages_with_chunks_cover_all_D0_pages"] = d0 <= {
        (c["document_id"], c["page_start"]) for c in chunks
    }
    ids_regen = {
        json.loads(x)["chunk_id"]
        for x in (WORK / "af_ultimate/integ121/chunks_sub400o3p.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    }
    res["sub_ids_equal_regenerated_sub_ids"] = {
        c["chunk_id"] for c in chunks if c["chunk_type"] != "table_row"
    } == ids_regen
    res["pass"] = all(
        res[k]
        for k in (
            "sha256_ok",
            "unique_ids",
            "meta_chunks_sha_ok",
            "meta_count_ok",
            "vector_ids_equal_chunk_ids_in_order",
        )
    ) and res["dims"] == [1536]
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res["pass"] else 1


def build_pipe():
    from brag.config import load_config
    from brag.generate.llm import FakeBackend, LLMClient
    from brag.generate.store import ChunkStore
    from brag.pipeline import RagPipeline, build_retriever

    cfg = load_config(CFG)
    store = ChunkStore.from_jsonl(CHUNKS)
    pipe = RagPipeline(
        cfg,
        retriever=build_retriever(cfg),
        store=store,
        llm=LLMClient(cfg, backend=FakeBackend(lambda u: "mock 답변 [1].")),
    )
    return pipe, cfg, store


def capture(out):
    os.environ.setdefault("OPENAI_API_KEY", "offline-dummy-credential")
    from af_ultimate import capture as CP
    from brag.runtime import Deadline

    miss = CP.install_replay()
    items, kind = CP.load_items()
    pipe, cfg, store = build_pipe()
    rows, skipped, t0 = [], [], time.time()
    for it in items:
        tr = {}
        try:
            res = pipe.answer(it["question"], Deadline(600), tr)
        except KeyError as e:  # 캐시에 없는 질문/질의는 API 호출 대신 건너뜀(원인 기록)
            skipped.append({"qid": it["qid"], "set": it["set"], "why": str(e)[:60]})
            continue
        final = None
        for s in ("rerank", "hybrid", "vector", "bm25"):
            from brag.schemas import Stage

            if Stage(s) in res.retrieval:
                final = res.retrieval[Stage(s)]
                break
        rows.append(
            {
                "set": it["set"],
                "qid": it["qid"],
                "kind": kind[it["set"]],
                "question": it["question"],
                "groups": it["groups"],
                "models": list(res.detected_models),
                "status": str(getattr(res.status, "value", res.status)),
                "context": tr.get("context", []),
                "extra_rows": tr.get("extra_rows", []),
                "coverage_added": tr.get("coverage_added", []),
                "k_final": tr.get("k_final"),
                "search_ranked": tr.get("search_ranked", []),
                "ranked": [h.chunk_id for h in sorted(final or [], key=lambda h: h.rank)],
                "subqueries": res.rewritten_query,
            }
        )
    Path(out).write_text(
        json.dumps(
            {
                "arm": "C0-121",
                "n": len(rows),
                "skipped": skipped,
                "rows": rows,
                "secs": round(time.time() - t0),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print("captured", len(rows), "skipped", len(skipped), "cache_miss_count", len(miss))


if __name__ == "__main__":
    {"check": check, "capture": capture}[sys.argv[1]](sys.argv[2])
