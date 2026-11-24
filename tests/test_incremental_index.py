from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from brag.retrieve import build_index as index
from brag.retrieve import vector
from brag.schemas import Chunk

MODEL = "unit-test-embedding"


def make_chunk(page: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"sample:p{page:04d}:0001",
        document_id="sample",
        document_type="laser_manual",
        applicable_models=["HL-L2464DW"],
        model_tag_source="section",
        title="Synthetic manual",
        page_start=page,
        page_end=page,
        source_url="",
        version="test",
        collected_at=datetime(2026, 1, 1, tzinfo=UTC),
        text=text,
    )


def write_chunks(path: Path, chunks: list[Chunk]) -> str:
    path.write_bytes("".join(chunk.model_dump_json() + "\n" for chunk in chunks).encode("utf-8"))
    return index.sha256_file(path)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def embed_sample(_model: str, texts: list[str]) -> tuple[list[list[float]], int]:
    return [[float(len(text)), 1.0] for text in texts], 7 * len(texts)


@pytest.fixture
def old_index(tmp_path):
    chunks = [
        make_chunk(1, "unchanged first"),
        make_chunk(2, "original"),
        make_chunk(3, "to remove"),
        make_chunk(4, "without a vector"),
        make_chunk(5, "unchanged last"),
    ]
    path = tmp_path / "old-chunks.jsonl"
    output = tmp_path / "old-index"
    index.build_index(chunks, write_chunks(path, chunks), MODEL, output, embed=embed_sample)
    metadata = read_json(output / "index_meta.json")
    for key in ("reused", "embedded"):
        metadata.pop(key)
    write_json(output / "index_meta.json", metadata)
    return chunks, path, output


def test_cli_reuses_legacy_vectors_and_writes_readable_index(
    tmp_path, monkeypatch, old_index, capsys
):
    old, old_chunks, old_dir = old_index
    old_batch = old_dir / "vector_batch_0000.json"
    old_vectors = read_json(old_batch)
    old_vectors["chunk_ids"].pop(3)
    old_vectors["vectors"].pop(3)
    write_json(old_batch, old_vectors)
    original_batch = old_batch.read_bytes()
    new = [old[4], make_chunk(2, "edited"), make_chunk(6, "inserted"), old[0], old[3]]
    chunks_path = tmp_path / "new-chunks.jsonl"
    chunks_hash = write_chunks(chunks_path, new)
    output = tmp_path / "new-index"
    output.mkdir()
    config = tmp_path / "config.yaml"
    cfg = {
        "data": {"chunks": str(chunks_path), "index_dir": str(tmp_path / "unused")},
        "retrieval": {"vector": {"embedding_model": MODEL}},
    }
    write_json(config, cfg)  # JSON is valid YAML.
    calls = []

    def embed(model, texts):
        assert model == MODEL
        calls.extend(texts)
        return embed_sample(model, texts)

    monkeypatch.setattr(index, "BATCH_SIZE", 2)
    monkeypatch.setattr(index, "openai_embedder", lambda: embed)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_index",
            "--config",
            str(config),
            "--reuse-index",
            str(old_dir),
            "--reuse-chunks",
            str(old_chunks),
            "--index-dir",
            str(output),
        ],
    )
    index.main()

    assert calls == ["edited", "inserted", "without a vector"]
    assert old_batch.read_bytes() == original_batch
    meta = read_json(output / "index_meta.json")
    # 재사용 원본 계보 기록, 본문이 같은데 재사용 못 한 청크(벡터 누락) 경고 (#93 B 리뷰)
    assert meta["reused_from_chunks_sha256"] == index.sha256_file(old_chunks)
    assert "재사용하지 못한 청크 1개" in capsys.readouterr().out
    assert (meta["reused"], meta["embedded"], meta["total_embedding_tokens"]) == (2, 3, 21)
    assert len(meta["batch_files"]) == 3
    assert meta["chunks_sha256"] == chunks_hash

    cfg["data"]["index_dir"] = str(output)
    monkeypatch.setattr(vector, "require", lambda _name: "mock-key")
    monkeypatch.setattr(vector, "OpenAI", lambda **_kwargs: SimpleNamespace())
    retriever = vector.build_retriever(cfg)
    assert [chunk.chunk_id for chunk in retriever.chunks] == [chunk.chunk_id for chunk in new]
    assert retriever.vectors[0] == old_vectors["vectors"][-1]
    assert retriever.vectors[3] == old_vectors["vectors"][0]


def test_index_can_be_built_entirely_from_reused_vectors(tmp_path, monkeypatch, old_index):
    old, old_chunks, old_dir = old_index
    output = tmp_path / "new-index"
    monkeypatch.setattr(index, "openai_embedder", lambda: pytest.fail("no embedding needed"))
    index.build_incremental_index(
        old, index.sha256_file(old_chunks), MODEL, output, old_dir, old_chunks
    )
    meta = read_json(output / "index_meta.json")
    assert (meta["reused"], meta["embedded"], meta["total_embedding_tokens"]) == (len(old), 0, 0)
    assert meta["reused_from_chunks_sha256"] == index.sha256_file(old_chunks)


@pytest.mark.parametrize("problem", ["model", "hash", "nonempty"])
def test_rejects_incompatible_inputs_before_embedding(tmp_path, old_index, problem):
    old, old_chunks, old_dir = old_index
    output = tmp_path / "new-index"
    model = "different-model" if problem == "model" else MODEL
    if problem == "hash":
        old_chunks.write_bytes(old_chunks.read_bytes() + b"\n")
    if problem == "nonempty":
        output.mkdir()
        (output / "marker").touch()
    with pytest.raises(
        ValueError, match={"model": "모델", "hash": "SHA-256", "nonempty": "비어"}[problem]
    ):
        index.build_incremental_index(
            old,
            "new",
            model,
            output,
            old_dir,
            old_chunks,
            embed=lambda *_: pytest.fail("invalid inputs must fail before embedding"),
        )
    assert (
        list(output.iterdir()) == [output / "marker"]
        if problem == "nonempty"
        else not output.exists()
    )


def test_failed_incremental_build_leaves_empty_destination_and_can_retry(
    tmp_path, monkeypatch, old_index
):
    old, old_chunks, old_dir = old_index
    new = [old[0], make_chunk(6, "inserted")]
    output = tmp_path / "new-index"
    output.mkdir()
    monkeypatch.setattr(index, "BATCH_SIZE", 1)
    with pytest.raises(ValueError, match="차원"):
        index.build_incremental_index(
            new,
            "new",
            MODEL,
            output,
            old_dir,
            old_chunks,
            embed=lambda *_: ([[1.0]], 1),
        )
    assert list(output.iterdir()) == []
    assert not list(tmp_path.glob(".vector-build-*"))
    index.build_incremental_index(
        new, "new", MODEL, output, old_dir, old_chunks, embed=embed_sample
    )
    assert read_json(output / "index_meta.json")["embedded"] == 1
