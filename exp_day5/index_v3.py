"""v3 증분 색인: 기존 청크 벡터는 그대로 재사용하고 신규 브로슈어 청크만 임베딩한다 (기존 build_index 코드 사용).

    python -m exp_day5.index_v3 --chunks <chunks_v3_d1.jsonl> --reuse-index <기존 index> --reuse-chunks <기존 청크> \
        --index-dir <새 index> [--dry-run]

- --dry-run: 임베딩할 청크 수·추정 토큰만 출력(API 0).
- 새 색인 경로는 비어 있거나 없어야 하며, 기존 색인 폴더는 읽기만 한다(불변).
- 키는 환경변수 OPENAI_API_KEY (없으면 --env-file 의 값). 키는 출력하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--reuse-index", type=Path, required=True)
    ap.add_argument("--reuse-chunks", type=Path, required=True)
    ap.add_argument("--index-dir", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)

    from brag.retrieve import build_index as bi

    chunks = bi.load_chunks(a.chunks)
    old = {(c.chunk_id, bi.text_hash(c.text)) for c in bi.load_chunks(a.reuse_chunks)}
    new = [c for c in chunks if (c.chunk_id, bi.text_hash(c.text)) not in old]
    est = sum(int(len(c.text) / 1.6) + 8 for c in new)  # 한국어 혼합 대략치(보수적)
    print(json.dumps({"total_chunks": len(chunks), "reused_expected": len(chunks) - len(new), "to_embed": len(new),
                      "est_tokens": est, "est_cost_usd": round(est / 1e6 * 0.02, 6)}, ensure_ascii=False))  # fmt: skip
    if a.dry_run:
        return 0
    model = "text-embedding-3-small"
    bi.build_incremental_index(
        chunks,
        bi.sha256_file(a.chunks),
        model,
        a.index_dir,
        a.reuse_index,
        a.reuse_chunks,
        embed=bi.openai_embedder(),
    )
    meta = json.loads((a.index_dir / "index_meta.json").read_text(encoding="utf-8"))
    print(
        json.dumps(
            {
                k: meta[k]
                for k in ("chunk_count", "embedding_model", "dimension", "chunks_sha256", "reused")
                if k in meta
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
