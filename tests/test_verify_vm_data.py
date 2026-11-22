"""scripts/verify_vm_data.py 테스트 (가짜 청크·색인 메타, 실데이터 없음)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

from test_store import SECRET_TEXT, A, B, _chunk

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "verify_vm_data", ROOT / "scripts" / "verify_vm_data.py"
)
verify_vm_data = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_vm_data)

CONFIG = ROOT / "configs" / "experiments" / "smoke.yaml"
MODEL = "text-embedding-3-small"


def _setup(tmp_path, *, chunks=(A, B), meta=None):
    chunks_path = tmp_path / "chunks.jsonl"
    chunks_path.write_text("".join(c.model_dump_json() + "\n" for c in chunks), encoding="utf-8")
    sha = hashlib.sha256(chunks_path.read_bytes()).hexdigest()
    index = tmp_path / "index"
    index.mkdir()
    meta = {"chunks_sha256": sha, "embedding_model": MODEL} if meta is None else meta
    (index / "index_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return chunks_path, index, sha


def _run(capsys, chunks, index, sha):
    code = verify_vm_data.main(
        [
            "--chunks",
            str(chunks),
            "--index-dir",
            str(index),
            "--config",
            str(CONFIG),
            "--expect-sha",
            sha,
        ]
    )
    out = capsys.readouterr()
    return code, out.out + out.err


def test_consistent_set_passes(tmp_path, capsys):
    chunks, index, sha = _setup(tmp_path)
    code, out = _run(capsys, chunks, index, sha)
    assert code == 0
    assert "chunk count = 2" in out and "OK" in out


def test_local_hash_mismatch_fails(tmp_path, capsys):
    chunks, index, _ = _setup(tmp_path)
    code, out = _run(capsys, chunks, index, "0" * 64)
    assert code == 1 and "로컬 값과 다름" in out


def test_meta_chunk_hash_mismatch_fails(tmp_path, capsys):
    chunks, index, sha = _setup(
        tmp_path, meta={"chunks_sha256": "0" * 64, "embedding_model": MODEL}
    )
    code, out = _run(capsys, chunks, index, sha)
    assert code == 1 and "chunks_sha256 불일치" in out


def test_embedding_model_mismatch_or_missing_fails(tmp_path, capsys):
    chunks, index, sha = _setup(tmp_path)
    (index / "index_meta.json").write_text(json.dumps({"chunks_sha256": sha}), encoding="utf-8")
    code, out = _run(capsys, chunks, index, sha)
    assert code == 1 and "embedding_model" in out


def test_missing_meta_fails(tmp_path, capsys):
    chunks, index, sha = _setup(tmp_path)
    (index / "index_meta.json").unlink()
    code, out = _run(capsys, chunks, index, sha)
    assert code == 1 and "색인 메타 없음" in out


def test_invalid_chunks_fail_without_leaking_text(tmp_path, capsys):
    dup = _chunk(A.chunk_id, SECRET_TEXT)
    chunks, index, sha = _setup(tmp_path, chunks=(A, dup))
    code, out = _run(capsys, chunks, index, sha)
    assert code == 1 and "ChunkStore 로딩 실패" in out
    assert SECRET_TEXT not in out


def test_paths_default_to_config(tmp_path, capsys, monkeypatch):
    """경로를 생략하면 설정의 data.chunks / data.index_dir (서비스가 읽는 파일)를 대조한다."""
    data = tmp_path / "data"
    (data / "processed").mkdir(parents=True)
    chunks, index, sha = _setup(data / "processed")
    index.rename(data / "index")
    monkeypatch.chdir(tmp_path)
    code = verify_vm_data.main(["--config", str(CONFIG), "--expect-sha", sha])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "data/processed/chunks.jsonl" in out and "data/index" in out
