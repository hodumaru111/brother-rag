"""청크를 임베딩해 로컬 Vector 색인을 만든다."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from importlib.metadata import version
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from openai import OpenAI

from brag.config import load_config
from brag.schemas import Chunk
from brag.settings import require

BATCH_SIZE = 32
EmbedBatch = Callable[[str, list[str]], tuple[list[list[float]], int]]


def load_chunks(path: Path) -> list[Chunk]:
    if not path.is_file():
        raise FileNotFoundError(f"청크 파일이 없습니다: {path}")

    chunks: list[Chunk] = []
    seen_ids: set[str] = set()

    with path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):
            if not line.strip():
                continue

            chunk = Chunk.model_validate_json(line)
            if chunk.chunk_id in seen_ids:
                raise ValueError(f"{line_number}번째 줄의 chunk_id가 중복됩니다: {chunk.chunk_id}")

            seen_ids.add(chunk.chunk_id)
            chunks.append(chunk)

    if not chunks:
        raise ValueError(f"청크 파일이 비어 있습니다: {path}")

    return chunks


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def openai_embedder() -> EmbedBatch:
    client = OpenAI(api_key=require("OPENAI_API_KEY"))

    def embed(model: str, texts: list[str]) -> tuple[list[list[float]], int]:
        response = client.embeddings.create(model=model, input=texts, encoding_format="float")
        ordered = sorted(response.data, key=lambda item: item.index)
        if [item.index for item in ordered] != list(range(len(texts))):
            raise RuntimeError("임베딩 응답의 인덱스가 입력 순서와 일치하지 않습니다")
        return [item.embedding for item in ordered], response.usage.total_tokens

    return embed


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_reusable_vectors(
    index_dir: Path, chunks_path: Path, model: str
) -> tuple[dict[tuple[str, str], list[float]], int]:
    meta = json.loads((index_dir / "index_meta.json").read_text(encoding="utf-8"))
    if meta["embedding_model"] != model:
        raise ValueError("재사용 색인의 임베딩 모델이 설정과 다릅니다")
    if meta["chunks_sha256"] != sha256_file(chunks_path):
        raise ValueError("재사용 색인의 청크 SHA-256이 --reuse-chunks 파일과 다릅니다")

    old_chunks = load_chunks(chunks_path)
    dimension = meta["dimension"]
    if meta["chunk_count"] != len(old_chunks) or type(dimension) is not int or dimension < 1:
        raise ValueError("재사용 색인의 청크 수 또는 벡터 차원이 올바르지 않습니다")
    old_hashes = {chunk.chunk_id: text_hash(chunk.text) for chunk in old_chunks}
    vectors = {}
    for filename in meta["batch_files"]:
        if not filename.startswith("vector_batch_") or Path(filename).name != filename:
            raise ValueError("재사용 색인의 배치 파일 이름이 올바르지 않습니다")
        batch = json.loads((index_dir / filename).read_text(encoding="utf-8"))
        for chunk_id, vector in zip(batch["chunk_ids"], batch["vectors"], strict=True):
            if chunk_id not in old_hashes:
                raise ValueError("재사용 색인에 알 수 없는 청크 ID가 있습니다")
            key = (chunk_id, old_hashes[chunk_id])
            if key in vectors:
                raise ValueError("재사용 색인에 중복된 청크 ID가 있습니다")
            if len(vector) != dimension or not all(isfinite(value) for value in vector):
                raise ValueError(f"{filename}의 재사용 벡터가 올바르지 않습니다")
            vectors[key] = vector
    return vectors, dimension


def build_incremental_index(
    chunks: list[Chunk],
    chunks_hash: str,
    model: str,
    index_dir: Path,
    reuse_index: Path,
    reuse_chunks: Path,
    *,
    embed: EmbedBatch | None = None,
) -> None:
    if index_dir.resolve().is_relative_to(reuse_index.resolve()):
        raise ValueError("새 색인 경로는 재사용 원본 색인 외부에 있어야 합니다")
    if index_dir.exists() and (not index_dir.is_dir() or any(index_dir.iterdir())):
        raise ValueError("새 색인 경로는 없거나 비어 있는 디렉터리여야 합니다")

    reused, dimension = load_reusable_vectors(reuse_index, reuse_chunks, model)
    # 본문이 같은 청크 수 (= 재사용 기대치). 실제 재사용이 이보다 적으면 원본 배치 누락 등으로 다시 임베딩한 것
    old_keys = {(c.chunk_id, text_hash(c.text)) for c in load_chunks(reuse_chunks)}
    expected_reuse = sum((c.chunk_id, text_hash(c.text)) in old_keys for c in chunks)
    index_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".vector-build-", dir=index_dir.parent) as scratch:
        staged = Path(scratch) / "index"
        build_index(
            chunks,
            chunks_hash,
            model,
            staged,
            embed=embed,
            reusable=reused,
            expected_dimension=dimension,
            reused_from=sha256_file(reuse_chunks),
        )
        actual = json.loads((staged / "index_meta.json").read_text(encoding="utf-8"))["reused"]
        if actual < expected_reuse:
            print(
                f"경고: 본문이 같은데 재사용하지 못한 청크 {expected_reuse - actual}개 "
                "(재사용 원본 색인의 배치 누락 가능, 다시 임베딩했음)"
            )
        if index_dir.exists():
            index_dir.rmdir()
        staged.rename(index_dir)
    print(f"저장 위치: {index_dir}")


def build_index(
    chunks: list[Chunk],
    chunks_hash: str,
    model: str,
    index_dir: Path,
    *,
    embed: EmbedBatch | None = None,
    reusable: dict[tuple[str, str], list[float]] | None = None,
    expected_dimension: int | None = None,
    reused_from: str | None = None,
) -> None:
    index_dir.mkdir(parents=True, exist_ok=True)

    build_info = {
        "chunks_sha256": chunks_hash,
        "chunk_count": len(chunks),
        "embedding_model": model,
        "batch_size": BATCH_SIZE,
    }
    state_path = index_dir / "vector_build_state.json"
    meta_path = index_dir / "index_meta.json"

    if meta_path.exists():
        old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if all(old_meta.get(key) == value for key, value in build_info.items()):
            print("같은 청크와 모델로 만든 색인이 이미 있습니다.")
            return
        raise ValueError("기존 색인의 청크 또는 모델이 다릅니다. 색인 경로를 확인하세요.")

    if state_path.exists():
        old_state = json.loads(state_path.read_text(encoding="utf-8"))
        if old_state != build_info:
            raise ValueError("진행 중인 색인의 청크 또는 모델이 다릅니다.")
        print("이전 작업에서 완료한 묶음부터 이어서 진행합니다.")
    else:
        if list(index_dir.glob("vector_batch_*.json")):
            raise ValueError(
                "기존 배치 파일이 있지만 작업 정보가 없습니다. 색인 경로를 확인하세요."
            )
        state_path.write_text(
            json.dumps(build_info, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    dimension = expected_dimension
    total_tokens = 0
    total_reused = 0
    batch_files: list[str] = []

    for start in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[start : start + BATCH_SIZE]
        batch_number = start // BATCH_SIZE
        batch_path = index_dir / f"vector_batch_{batch_number:04d}.json"
        expected_ids = [chunk.chunk_id for chunk in batch]

        saved_batch = batch_path.exists()
        if saved_batch:
            saved = json.loads(batch_path.read_text(encoding="utf-8"))
        else:
            old_vectors = [
                reusable.get((chunk.chunk_id, text_hash(chunk.text))) if reusable else None
                for chunk in batch
            ]
            missing = [
                chunk.text
                for chunk, vector in zip(batch, old_vectors, strict=True)
                if vector is None
            ]
            new_vectors, usage_tokens = [], 0
            if missing:
                if embed is None:
                    embed = openai_embedder()
                new_vectors, usage_tokens = embed(model, missing)
                if len(new_vectors) != len(missing) or any(
                    not all(isfinite(value) for value in vector) for vector in new_vectors
                ):
                    raise ValueError(f"{batch_path.name}의 임베딩 응답이 올바르지 않습니다")
            new = iter(new_vectors)
            saved = {
                "chunk_ids": expected_ids,
                "vectors": [next(new) if vector is None else vector for vector in old_vectors],
                "usage_tokens": usage_tokens,
            }
            total_reused += len(batch) - len(missing)

        if saved["chunk_ids"] != expected_ids:
            raise ValueError(f"{batch_path.name}의 청크 순서가 원본과 다릅니다")

        vectors = saved["vectors"]
        if len(vectors) != len(batch) or any(not vector for vector in vectors):
            raise ValueError(f"{batch_path.name}의 벡터 수가 올바르지 않습니다")

        batch_dimension = len(vectors[0])
        if any(len(vector) != batch_dimension for vector in vectors):
            raise ValueError(f"{batch_path.name} 안에 차원이 다른 벡터가 있습니다")
        if dimension is not None and batch_dimension != dimension:
            raise ValueError(f"{batch_path.name}의 벡터 차원이 이전 묶음과 다릅니다")

        if not saved_batch:
            temporary_path = batch_path.with_suffix(".tmp")
            temporary_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
            temporary_path.replace(batch_path)

        dimension = batch_dimension
        total_tokens += saved["usage_tokens"]
        batch_files.append(batch_path.name)
        print(f"진행: {min(start + BATCH_SIZE, len(chunks))}/{len(chunks)}")

    metadata = {
        **build_info,
        "dimension": dimension,
        "batch_files": batch_files,
        "total_embedding_tokens": total_tokens,
        "reused": total_reused,
        "embedded": len(chunks) - total_reused,
        # 재사용 원본 청크 SHA (색인 계보 추적, #93 B 리뷰). 처음부터 만든 색인은 null
        "reused_from_chunks_sha256": reused_from,
        "openai_sdk_version": version("openai"),
    }
    temporary_meta = meta_path.with_suffix(".tmp")
    temporary_meta.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary_meta.replace(meta_path)
    state_path.unlink(missing_ok=True)

    print(f"색인 완료: {len(chunks)}개 청크, {dimension}차원")
    print(
        f"벡터 재사용: {total_reused}, 임베딩: {len(chunks) - total_reused}, 사용 토큰: {total_tokens}"
    )
    if reusable is None:
        print(f"저장 위치: {index_dir}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("configs/base.yaml"))
    parser.add_argument("--check-one", action="store_true")
    parser.add_argument("--reuse-index", type=Path)
    parser.add_argument("--reuse-chunks", type=Path)
    parser.add_argument("--index-dir", type=Path)
    args = parser.parse_args()
    if (args.reuse_index is None) != (args.reuse_chunks is None):
        parser.error("--reuse-index와 --reuse-chunks는 함께 지정해야 합니다")
    if args.reuse_index is not None and (args.index_dir is None or args.check_one):
        parser.error("증분 작업은 --index-dir가 필요하며 --check-one과 함께 쓸 수 없습니다")

    config = load_config(args.config)
    chunks_path = Path(config["data"]["chunks"])
    index_dir = args.index_dir or Path(config["data"]["index_dir"])
    chunks = load_chunks(chunks_path)
    chunks_hash = sha256_file(chunks_path)
    model = config["retrieval"]["vector"]["embedding_model"]

    print(f"청크 수: {len(chunks)}")
    print(f"SHA-256: {chunks_hash}")
    print(f"임베딩 모델: {model}")

    if args.check_one:
        vectors, tokens = openai_embedder()(model, [chunks[0].text])
        print(f"청크 1개 임베딩 성공, 벡터 차원: {len(vectors[0])}")
        print(f"사용 토큰: {tokens}")
        return

    if args.reuse_index is not None:
        build_incremental_index(
            chunks, chunks_hash, model, index_dir, args.reuse_index, args.reuse_chunks
        )
    else:
        build_index(chunks, chunks_hash, model, index_dir)


if __name__ == "__main__":
    main()
