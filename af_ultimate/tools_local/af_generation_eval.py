# ruff: noqa
# 로컬 실험 도구 사본(.cache/b2-chunk-optimization/tools 에 복사해 사용). 개인 경로는 환경변수로 대체됨
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from datetime import datetime
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
WT = ROOT.parents[1]
HY = ROOT / "hybrid"
P2 = ROOT / "af" / "p2"

sys.path.insert(0, str(WT / "src"))

from brag.config import load_config
from brag.schemas import Chunk, EvalItem
from brag.generate.store import ChunkStore
from brag.generate.llm import FakeBackend, LLMClient
from brag.pipeline import RagPipeline, build_retriever
import brag.run as RUN

BASE = ROOT / "phase3" / "phase3_D0.yaml"

OPS = Path(
    os.environ.get("AF_OPS_INDEX", "brag_ops_1108_index_68b2adc8")
)  # 운영 1,108청크 색인 폴더(커밋 금지)

ARMS = {
    "D0": (ROOT / "D0-baseline/chunks.jsonl", OPS / "index", None),
    "D1c": (ROOT / "D1c-no-note/chunks.jsonl", HY / "index-D1c", None),
    "D2c": (ROOT / "D2c-no-note/chunks.jsonl", HY / "index-D2c", None),
}

for name in ["AF-02v2", "AF-07c", "AF-05", "AF-07d"]:
    payload = {
        "AF-07c": P2 / "data/AF-06b/payload.jsonl",
        "AF-07d": P2 / "data/AF-07d/evidence_payload.jsonl",
    }.get(name)

    ARMS[name] = (HY / f"af_p2/{name}.search.jsonl", HY / f"af_p2/{name}", payload)


def read_jsonl(path):
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_arm(name):
    chunks, index, payload = ARMS[name]

    meta = json.loads((index / "index_meta.json").read_text(encoding="utf-8"))

    rows = read_jsonl(chunks)
    ids = [r["chunk_id"] for r in rows]

    assert len(ids) == len(set(ids))
    assert meta["chunks_sha256"] == sha(chunks)
    assert meta["chunk_count"] == len(rows)
    assert meta["embedding_model"] == "text-embedding-3-small"
    assert meta["dimension"] == 1536

    vector_ids = []

    for filename in meta["batch_files"]:
        assert Path(filename).name == filename

        batch = json.loads((index / filename).read_text(encoding="utf-8"))

        assert len(batch["chunk_ids"]) == len(batch["vectors"])
        assert all(len(v) == 1536 for v in batch["vectors"])

        vector_ids.extend(batch["chunk_ids"])

    assert vector_ids == ids

    evidence = rows

    original = {
        "AF-07c": P2 / "data/AF-02v2/chunks.jsonl",
        "AF-07d": P2 / "data/AF-07d/chunks.jsonl",
    }.get(name)

    if original:
        evidence = read_jsonl(original)

    if payload:
        pay_rows = read_jsonl(payload)
        assert len({r["chunk_id"] for r in pay_rows}) == len(pay_rows)

        pay = {r["chunk_id"]: r["evidence_text"] for r in pay_rows}

        assert set(pay) <= set(ids)

        evidence = [dict(r, text=pay.get(r["chunk_id"], r["text"])) for r in evidence]

    search = [Chunk.model_validate(r) for r in rows]
    ev = [Chunk.model_validate(r) for r in evidence]

    assert [r.chunk_id for r in ev] == ids

    for a, b in zip(search, ev, strict=True):
        assert (
            a.document_id,
            a.page_start,
            a.page_end,
            a.applicable_models,
        ) == (
            b.document_id,
            b.page_start,
            b.page_end,
            b.applicable_models,
        )

    store = ChunkStore(ev)

    print(f"[PASS] {name}: {len(search)} chunks, separate_evidence={bool(payload)}")

    return store


def get_eval(name):
    if name == "pilot20":
        paths = [ROOT / "phase3/eval_pilot20.jsonl"]
    elif name == "dev40":
        paths = [
            WT / "eval/dev_team.jsonl",
            WT / "eval/drafts/dev_team_add10_issue49.draft.jsonl",
        ]
    else:
        raise ValueError(name)

    rows = []

    for path in paths:
        rows.extend(read_jsonl(path))

    items = [EvalItem.model_validate(r) for r in rows]

    ids = [x.qid for x in items]

    assert len(ids) == len(set(ids))
    assert len(items) == (20 if name == "pilot20" else 40)

    return rows


def main():
    ap = argparse.ArgumentParser()

    ap.add_argument("--mode", choices=["check", "mock"], default="check")

    ap.add_argument("--eval", choices=["pilot20", "dev40"], default="dev40")

    ap.add_argument("--arms", nargs="+", default=["all"])

    args = ap.parse_args()

    names = list(ARMS) if args.arms == ["all"] else args.arms

    os.chdir(WT)

    rows = get_eval(args.eval)

    print("EVAL:", args.eval, len(rows))
    print("MODE:", args.mode)

    if args.mode == "check":
        for name in names:
            validate_arm(name)

        print("ALL INDEX AND EVIDENCE CHECKS PASSED")
        return

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    out = ROOT / "af_generation" / f"mock-{stamp}"

    out.mkdir(parents=True, exist_ok=False)

    ef = out / "mock_eval.jsonl"

    ef.write_text(json.dumps(rows[0], ensure_ascii=False) + "\n", encoding="utf-8")

    def blocked(*args, **kwargs):
        raise AssertionError("External API blocked in mock")

    import openai.resources.chat.completions as C
    import openai.resources.embeddings as E
    from brag.retrieve.vector import VectorRetriever

    def fake_vector(self, query, models, top_k):
        eligible = [
            c for c in self.chunks if not models or set(models).intersection(c.applicable_models)
        ]

        from brag.schemas import RetrievalHit

        return [
            RetrievalHit(
                chunk_id=c.chunk_id,
                rank=i,
                score=1.0 / i,
                document_id=c.document_id,
                page_start=c.page_start,
                page_end=c.page_end,
                applicable_models=c.applicable_models,
            )
            for i, c in enumerate(eligible[:top_k], start=1)
        ]

    for name in names:
        store = validate_arm(name)

        chunks, index, _ = ARMS[name]

        cfg = load_config(BASE)
        cfg["data"]["chunks"] = str(chunks)
        cfg["data"]["index_dir"] = str(index)

        config_path = out / f"mock_{name}.yaml"

        config_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

        def factory(config):
            llm = LLMClient(config, backend=FakeBackend(lambda _: "Mock test response [1]."))

            return RagPipeline(config, retriever=build_retriever(config), store=store, llm=llm)

        with (
            patch.object(C.Completions, "create", blocked),
            patch.object(E.Embeddings, "create", blocked),
            patch.object(VectorRetriever, "search", fake_vector),
            patch.object(RUN, "build_pipeline", factory),
            patch.dict(os.environ, {"OPENAI_API_KEY": "offline-dummy-credential"}),
        ):
            run_dir = RUN.run(str(config_path), str(ef), str(out / "runs"))

        records = read_jsonl(run_dir / "records.jsonl")

        assert len(records) == 1

        print("[MOCK]", name, "STATUS:", records[0]["status"], "RECORDS:", len(records))

    print("MOCK COMPLETE")
    print("OUTPUT:", out)
    print("EXTERNAL API CALLS: 0")
    print("NOT A REAL ACCURACY EVALUATION")


if __name__ == "__main__":
    main()
