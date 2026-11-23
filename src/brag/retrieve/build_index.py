"""청크를 임베딩해 로컬 Vector 색인을 만든다."""

from __future__ import annotations

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

import yaml
from openai import OpenAI

from brag.schemas import Chunk
from brag.settings import require

BATCH_SIZE = 32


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


def build_index(
    chunks: list[Chunk],
    chunks_hash: str,
    model: str,
    index_dir: Path,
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

    client = OpenAI(api_key=require("OPENAI_API_KEY"))
    dimension: int | None = None
    total_tokens = 0
    batch_files: list[str] = []

    for start in range(0, len(chunks), BATCH_SIZE):
        batch = chunks[start : start + BATCH_SIZE]
        batch_number = start // BATCH_SIZE
        batch_path = index_dir / f"vector_batch_{batch_number:04d}.json"
        expected_ids = [chunk.chunk_id for chunk in batch]

        if batch_path.exists():
            saved = json.loads(batch_path.read_text(encoding="utf-8"))
        else:
            response = client.embeddings.create(
                model=model,
                input=[chunk.text for chunk in batch],
                encoding_format="float",
            )

            ordered = sorted(response.data, key=lambda item: item.index)
            if [item.index for item in ordered] != list(range(len(batch))):
                raise RuntimeError(f"{batch_number}번 묶음의 임베딩 순서가 올바르지 않습니다")

            saved = {
                "chunk_ids": expected_ids,
                "vectors": [item.embedding for item in ordered],
                "usage_tokens": response.usage.total_tokens,
            }

            temporary_path = batch_path.with_suffix(".tmp")
            temporary_path.write_text(
                json.dumps(saved, ensure_ascii=False),
                encoding="utf-8",
            )
            temporary_path.replace(batch_path)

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

        dimension = batch_dimension
        total_tokens += saved["usage_tokens"]
        batch_files.append(batch_path.name)
        print(f"진행: {min(start + BATCH_SIZE, len(chunks))}/{len(chunks)}")

    metadata = {
        **build_info,
        "dimension": dimension,
        "batch_files": batch_files,
        "total_embedding_tokens": total_tokens,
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
    print(f"저장 위치: {index_dir}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("configs/base.yaml"))
    parser.add_argument("--check-one", action="store_true")
    args = parser.parse_args()

    with args.config.open("r", encoding="utf-8") as file:
        config = yaml.safe_load(file)

    chunks_path = Path(config["data"]["chunks"])
    index_dir = Path(config["data"]["index_dir"])
    chunks = load_chunks(chunks_path)
    chunks_hash = sha256_file(chunks_path)
    model = config["retrieval"]["vector"]["embedding_model"]

    print(f"청크 수: {len(chunks)}")
    print(f"SHA-256: {chunks_hash}")
    print(f"임베딩 모델: {model}")

    if args.check_one:
        client = OpenAI(api_key=require("OPENAI_API_KEY"))
        response = client.embeddings.create(
            model=model,
            input=chunks[0].text,
            encoding_format="float",
        )
        print(f"청크 1개 임베딩 성공, 벡터 차원: {len(response.data[0].embedding)}")
        print(f"사용 토큰: {response.usage.total_tokens}")
        return

    build_index(chunks, chunks_hash, model, index_dir)


if __name__ == "__main__":
    main()
