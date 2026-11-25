"""B review: full-pipeline row serialization and content/source identity."""

import copy
import json

import pytest

from brag.ingest.universal.chunker import ChunkPolicy
from brag.ingest.universal.pipeline import PipelineConfig, process_paths
from brag.ingest.universal.validator import validate_batch_uids


@pytest.mark.parametrize("extension,separator", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize("header", ["auto", "yes", "no"])
def test_headerless_rows_survive_pipeline(tmp_path, extension, separator, header):
    source = tmp_path / f"rows.{extension}"
    source.write_text(
        separator.join(["모델", "기능"])
        + "\n"
        + separator.join(["Alpha", "양면 인쇄"])
        + "\n"
        + separator.join(["Beta", "스캔"])
        + "\n",
        encoding="utf-8",
    )
    result = process_paths(
        [source], PipelineConfig(csv_header=header, allow_unknown_permission=True), tmp_path / "out"
    )
    doc = result.results[0]
    assert doc.status.value == "OK"
    assert doc.document.validation_status != "FAIL"
    assert doc.chunks and all(c.indexable for c in doc.chunks)
    assert all(c.strategy == "row_group" for c in doc.chunks)


def test_identical_sources_emit_unique_chunks_and_preserve_origins(tmp_path):
    paths = [tmp_path / name for name in ["b.md", "b_copy.md", "third.md"]]
    for path in paths:
        path.write_text("# Heading\n\nShared paragraph.\n", encoding="utf-8")
    outputs = []
    for index, order in enumerate([paths, list(reversed(paths))]):
        result = process_paths(
            order, PipelineConfig(allow_unknown_permission=True), tmp_path / f"out{index}"
        )
        rows = [
            json.loads(s)
            for s in (result.artifacts_dir / "chunks.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert len(rows) == len({r["chunk_uid"] for r in rows}) == 1
        assert len(result.results) == 3
        assert sum(r.document.duplicate_of is not None for r in result.results) == 2
        outputs.append((result.artifacts_dir / "chunks.jsonl").read_bytes())
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize(
    "body",
    [
        "name,count\nAlpha,12\nBeta,3\n",
        'name,feature\n"multi\nline","quote ""inside"""\nBeta,scan\n',
        "name,feature\nAlpha,\n,scan\n",
        "name,feature\r\nAlpha,duplex\r\nBeta,scan\r\n",
        "name,feature\nAlpha,cafe\u0301\nBeta,scan\n",
    ],
)
@pytest.mark.parametrize("header", ["auto", "yes", "no"])
def test_csv_edge_cases_use_same_serialization_for_validation(tmp_path, body, header):
    source = tmp_path / "rows.csv"
    source.write_bytes(body.encode("utf-8"))
    result = process_paths([source], PipelineConfig(csv_header=header), tmp_path / "out")
    doc = result.results[0]
    assert doc.status.value == "OK"
    assert doc.document.validation_status != "FAIL"
    assert not any(p["code"] == "CHUNK_TEXT_MISMATCH" for p in doc.document.problems)


@pytest.mark.parametrize("permission", ["restricted", "unknown", "permitted"])
@pytest.mark.parametrize("reverse", [False, True])
def test_duplicate_policies_and_sources_are_not_merged(tmp_path, permission, reverse):
    paths = [tmp_path / "a.md", tmp_path / "z.md"]
    for p in paths:
        p.write_text("# Shared\n\nBody.\n", encoding="utf-8")
    manifest = {
        "by_sha": {},
        "by_name": {
            "a.md": {"permission": "permitted"},
            "z.md": {"permission": permission},
        },
    }
    result = process_paths(
        paths[::-1] if reverse else paths, PipelineConfig(manifest=manifest), tmp_path / "out"
    )
    first, alias = result.results
    assert first.document.permission["status"] == "permitted"
    assert alias.document.permission["status"] == permission
    assert first.document.source_instance_id != alias.document.source_instance_id
    assert alias.document.duplicate_of_instance_id == first.document.source_instance_id
    assert not alias.chunks and len(first.chunks) == 1
    assert first.chunks[0].indexable is (permission == "permitted")
    if permission != "permitted":
        assert "duplicate_policy_blocked" in first.document.exclusion_reasons


def test_same_basename_different_directories_keep_source_identity(tmp_path):
    paths = []
    for directory in ["one", "two", "three"]:
        p = tmp_path / directory / "same.md"
        p.parent.mkdir()
        p.write_text("# Title\n\nBody.\n", encoding="utf-8")
        paths.append(p)
    results = [
        process_paths(order, PipelineConfig(), tmp_path / f"out{i}")
        for i, order in enumerate([paths, paths[::-1]])
    ]
    assert (results[0].artifacts_dir / "documents.jsonl").read_bytes() == (
        results[1].artifacts_dir / "documents.jsonl"
    ).read_bytes()
    assert len({r.document.source_instance_id for r in results[0].results}) == 3
    assert sum(len(r.chunks) for r in results[0].results) == 1


def test_parent_child_duplicates_preserve_unique_graph_and_exclude_parents(tmp_path):
    paths = [tmp_path / name for name in ["first.md", "second.md"]]
    for p in paths:
        p.write_text("# Heading\n\n" + "Body text. " * 50, encoding="utf-8")
    cfg = PipelineConfig(
        allow_unknown_permission=True,
        policy=ChunkPolicy(parent_child=True, target_chars=80, max_chars=120),
    )
    result = process_paths(paths, cfg, tmp_path / "out")
    chunks = [c for r in result.results for c in r.chunks]
    validate_batch_uids(chunks)
    assert all(not c.indexable for c in chunks if c.role == "parent")
    assert all(c.indexable for c in chunks if c.role == "child")
    assert all(
        c.parent_uid in {p.chunk_uid for p in chunks if p.role == "parent"}
        for c in chunks
        if c.role == "child"
    )
    with pytest.raises(ValueError, match="DUPLICATE_CHUNK_ID"):
        validate_batch_uids([*chunks, copy.deepcopy(chunks[0])])
