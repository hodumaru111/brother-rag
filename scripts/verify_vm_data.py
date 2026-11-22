"""VM 으로 옮긴 청크·색인 조합을 서비스에 넣기 전에 대조한다 (역할 C, scripts/sync_vm_data.sh 가 VM 에서 호출).

확인하는 것:
1. 청크 파일 SHA-256 = 로컬에서 계산해 넘긴 값 (--expect-sha, 전송 중 손상·다른 파일 방지)
2. index_meta.json 의 chunks_sha256 = 청크 파일 SHA-256 (색인 입력과 서비스 청크가 같은 파일)
3. index_meta.json 의 embedding_model = 실행 설정의 retrieval.vector.embedding_model (공식 text-embedding-3-small)
4. ChunkStore 로 읽힌다 (형식·ID 검증). 청크 수만 출력한다.

--chunks / --index-dir 를 생략하면 설정의 data.chunks / data.index_dir (서비스가 실제로 읽는 경로)를 쓴다.
sync_vm_data.sh 는 반입 직후(임시 폴더)와 서비스 재시작 후(설정 경로) 두 번 호출한다.

출력에는 해시·개수·모델명만 남기고 청크 본문은 내보내지 않는다. 하나라도 어긋나면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from brag.config import load_config
from brag.generate.store import ChunkStore


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(chunks: Path | None, index_dir: Path | None, config: Path, expect_sha: str) -> list[str]:
    """어긋난 항목 설명 목록을 돌려준다. 빈 목록이면 통과. 경로가 None 이면 설정값을 쓴다."""
    errors: list[str] = []
    cfg = load_config(config)
    chunks = chunks or Path(cfg["data"]["chunks"])
    index_dir = index_dir or Path(cfg["data"]["index_dir"])
    print(f"chunks = {chunks.as_posix()}, index_dir = {index_dir.as_posix()}")
    if not chunks.is_file():
        return [f"청크 파일 없음: {chunks}"]
    meta_path = index_dir / "index_meta.json"
    if not meta_path.is_file():
        return [f"색인 메타 없음: {meta_path}"]

    sha = sha256_file(chunks)
    print(f"chunks sha256 = {sha}")
    if sha != expect_sha.lower():
        errors.append(f"청크 해시가 로컬 값과 다름 (로컬 {expect_sha})")

    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [*errors, f"index_meta.json 을 읽을 수 없음: {type(exc).__name__}"]
    if not isinstance(meta, dict):
        return [*errors, "index_meta.json 이 객체가 아님"]

    if str(meta.get("chunks_sha256", "")).lower() != sha:
        errors.append(f"index_meta.chunks_sha256 불일치: {meta.get('chunks_sha256')!r}")

    expected_model = cfg["retrieval"]["vector"]["embedding_model"]
    got_model = meta.get("embedding_model")
    print(f"embedding_model = {got_model!r} (설정 {expected_model!r})")
    if got_model != expected_model:
        errors.append(
            "index_meta.embedding_model 이 설정과 다름 (키 이름이 다르면 B 색인 메타 형식 확인)"
        )

    try:
        store = ChunkStore.from_jsonl(chunks)
    except ValueError as exc:
        errors.append(f"ChunkStore 로딩 실패: {exc}")
    else:
        print(f"chunk count = {len(store)}")
    return errors


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--chunks", type=Path, help="생략하면 설정의 data.chunks")
    p.add_argument("--index-dir", type=Path, help="생략하면 설정의 data.index_dir")
    p.add_argument("--config", type=Path, required=True, help="서비스 실행 설정 (BRAG_CONFIG)")
    p.add_argument("--expect-sha", required=True, help="로컬에서 계산한 청크 SHA-256")
    args = p.parse_args(argv)
    errors = verify(args.chunks, args.index_dir, args.config, args.expect_sha)
    for e in errors:
        print(f"FAIL: {e}", file=sys.stderr)
    print("OK" if not errors else f"{len(errors)}건 불일치")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
