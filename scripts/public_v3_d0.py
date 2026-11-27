"""PUBLIC-v3 D0 reproduction and read-only integrity checks. No API calls.

D0 page/subchunk logic selected from e50417c exp_day5.chunks.page_chunks.
Model/spec misattribution is a known limitation; development baseline only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

from brag.config import load_config
from brag.ingest.pipeline import create_chunks
from brag.models import in_scope_codes
from brag.retrieve.build_index import load_chunks as read_chunks
from brag.retrieve.build_index import load_reusable_vectors
from brag.retrieve.build_index import sha256_file as sha
from brag.schemas import Chunk

ROOT = Path(__file__).resolve().parents[1]


def pdf_entries(manifest: Path, raw: Path, cfg: dict) -> list[dict]:
    docs = {
        d["document_id"]: d for d in json.loads(manifest.read_text(encoding="utf-8"))["documents"]
    }
    entries = [docs[d] for d in cfg["public_v3"]["documents"]]
    for entry in entries:
        if set(in_scope_codes(" ".join(entry["models"]))) != set(entry["models"]):
            raise ValueError("out-of-scope manifest models")
    return entries


def reproduce(entries: list[dict], raw: Path, cfg: dict) -> bytes:
    spec = importlib.util.spec_from_file_location("subchunks", ROOT / "scripts/build_subchunks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = []
    for entry in entries:
        pages, _ = create_chunks(entry, raw)  # Existing SHA/page/schema checks.
        for page in pages:
            data = page.model_dump(mode="json")
            fields = "chunk_id document_id document_type applicable_models model_tag_source title section section_path page_start page_end source_url version collected_at chunk_type text".split()
            row = {key: data[key] for key in fields}
            row["collected_at"] = entry["collected_at"]  # Preserve e50417c serialization.
            for sub in module.subchunk(
                row, cfg["public_v3"]["target_chars"], cfg["public_v3"]["overlap_lines"]
            ):
                Chunk.model_validate(sub)
                rows.append(sub)
    if len(rows) != cfg["public_v3"]["new_count"]:
        raise ValueError("unexpected D0 chunk count")
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")


def load_vectors(index: Path, chunks: Path, model: str) -> tuple[dict, dict, dict]:
    meta = json.loads((index / "index_meta.json").read_text(encoding="utf-8"))
    reusable, _ = load_reusable_vectors(index, chunks, model)
    vectors = {cid: vector for (cid, _), vector in reusable.items()}
    if list(vectors) != [c.chunk_id for c in read_chunks(chunks)]:
        raise ValueError("missing vectors or incorrect order")
    names = ["index_meta.json", *meta["batch_files"]]
    hashes = {name: sha(index / name) for name in names}
    fingerprint = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    return meta, vectors, {"sha256": fingerprint, "files": hashes}


def verify(base: Path, base_index: Path, chunks: Path, index: Path, cfg: dict) -> dict:
    expected = cfg["public_v3"]
    if sha(base) != expected["base_sha256"] or sha(chunks) != expected["chunks_sha256"]:
        raise ValueError("chunk SHA mismatch")
    if not base.read_bytes().endswith(b"\n") or not chunks.read_bytes().startswith(
        base.read_bytes()
    ):
        raise ValueError("base chunk bytes changed")
    old, rows = read_chunks(base), read_chunks(chunks)
    if len(old) != expected["base_count"] or len(rows) != len(old) + expected["new_count"]:
        raise ValueError("chunk count mismatch")
    model = cfg["retrieval"]["vector"]["embedding_model"]
    bm, bv, bh = load_vectors(base_index, base, model)
    vm, vv, vh = load_vectors(index, chunks, model)
    if bm["dimension"] != vm["dimension"] or any(vv[cid] != v for cid, v in bv.items()):
        raise ValueError("base vectors changed")
    if (
        vm.get("reused") != len(old)
        or vm.get("embedded") != expected["new_count"]
        or vm.get("reused_from_chunks_sha256") != sha(base)
    ):
        raise ValueError("incorrect incremental index lineage")
    return dict(
        base_chunks=len(old),
        new_chunks=len(rows) - len(old),
        total_chunks=len(rows),
        vectors=len(vv),
        base_vectors_identical=True,
        embedding_model=model,
        dimension=vm["dimension"],
        base_sha256=sha(base),
        chunks_sha256=sha(chunks),
        base_index=bh,
        v3_index=vh,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path("configs/experiments/DAY5_v13_bro_v3_d0.yaml")
    )
    parser.add_argument("--manifest", type=Path, default=Path("data/manifest.json"))
    parser.add_argument("--raw", type=Path, default=Path("data/raw"))
    parser.add_argument("--base-chunks", type=Path, required=True)
    parser.add_argument("--base-index", type=Path, required=True)
    parser.add_argument(
        "--out", type=Path, help="Create reproduced chunks at a NEW path, never overwrite"
    )
    args = parser.parse_args()
    cfg = load_config(args.config)
    entries = pdf_entries(args.manifest, args.raw, cfg)
    body = args.base_chunks.read_bytes() + reproduce(entries, args.raw, cfg)
    if hashlib.sha256(body).hexdigest() != cfg["public_v3"]["chunks_sha256"]:
        raise ValueError("reproduction differs from verified D0")
    if (
        sha(args.base_chunks) != cfg["public_v3"]["base_sha256"]
        or len(read_chunks(args.base_chunks)) != cfg["public_v3"]["base_count"]
    ):
        raise ValueError("incorrect base chunks")
    if args.out:
        with args.out.open("xb") as stream:
            stream.write(body)
        print(json.dumps({"chunks_sha256": sha(args.out), "output": str(args.out.resolve())}))
        return
    chunks = Path(cfg["data"]["chunks"])
    if chunks.read_bytes() != body:
        raise ValueError("configured chunks differ from reproduction")
    report = verify(args.base_chunks, args.base_index, chunks, Path(cfg["data"]["index_dir"]), cfg)
    report["pdfs"] = [
        {"document_id": e["document_id"], "pages": e["pages"], "sha256": e["sha256"]}
        for e in entries
    ]
    report["paths"] = {
        "chunks": str(chunks.resolve()),
        "index": str(Path(cfg["data"]["index_dir"]).resolve()),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
