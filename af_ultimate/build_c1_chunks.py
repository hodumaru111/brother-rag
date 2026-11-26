"""C1 청크 파일 생성(API·임베딩 0): C0 조각 청크(표 사실 제외) + AF 표 사실 청크(tablefacts_af). 사용: python -m af_ultimate.build_c1_chunks <C0 청크 jsonl> <AF 표 사실 jsonl> <출력 jsonl>
이후 임베딩은 기존 벡터 재사용: python -m brag.retrieve.build_index --config configs/experiments/AF_C1_aftf.yaml --reuse-index <C0 색인> --reuse-chunks <C0 청크> --index-dir <C1 색인> (신규 72청크만 임베딩)"""

import hashlib
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]
from brag.generate.store import ChunkStore


def main(c0, aftf, out):
    rows = [json.loads(x) for x in Path(c0).read_text(encoding="utf-8").splitlines() if x.strip()]
    sub = [c for c in rows if c["chunk_type"] != "table_row"]
    new = [json.loads(x) for x in Path(aftf).read_text(encoding="utf-8").splitlines() if x.strip()]
    ids = [c["chunk_id"] for c in sub + new]
    assert len(ids) == len(set(ids)), "chunk_id 중복"
    data = "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in sub + new).encode()
    Path(out).write_bytes(data)
    ChunkStore.from_jsonl(out)
    print(
        {
            "chunks": len(ids),
            "reused_from_c0": len(sub),
            "new_to_embed": len(new),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    )


if __name__ == "__main__":
    main(*sys.argv[1:4])

# ruff: noqa: E402  (sys.path 설정 뒤 import)
