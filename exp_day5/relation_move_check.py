"""D2 관계 검색 이전(exp_day5 → src/brag/retrieve/relation.py) 전후 동치 검증 (API 0, 실제 facts·청크·질문 사용).

    python -m exp_day5.relation_move_check --facts <facts.jsonl> --chunks <D1 청크 jsonl> --eval <jsonl> [--eval ...] [--legacy-ref 043d766]

기준(이전 전) 구현은 git 에서 `exp_day5/relation_retrieval.py` 를 `--legacy-ref` 시점 그대로 읽어 온다. 같은 질문·모델에 대해
`RelationIndex.parse/cells/lookup`, `terms`, 그리고 가짜 기반 검색기로 `RelationalRetriever._apply`(prepend·after3·extend·front) 결과가 모두 같아야 한다.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from brag.models import in_scope_codes
from brag.retrieve import relation as new
from brag.retrieve.build_index import load_chunks
from brag.schemas import RetrievalHit


def load_legacy(ref: str):
    root = Path(__file__).resolve().parents[1]
    src = subprocess.run(
        ["git", "show", f"{ref}:exp_day5/relation_retrieval.py"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=root,
        check=True,
    ).stdout
    spec = importlib.util.spec_from_loader("legacy_relation_retrieval", loader=None)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(src, f"<{ref}:relation_retrieval>", "exec"), mod.__dict__)  # noqa: S102
    return mod


class FakeBase:
    """고정 후보 20개를 돌려주는 가짜 기반 검색기(관계 주입 전후 순서만 비교한다)."""

    def __init__(self, ids: list[str], chunks: dict) -> None:
        self.hits = [
            RetrievalHit(
                chunk_id=i,
                rank=n,
                score=1.0 / n,
                document_id=chunks[i].document_id,
                page_start=chunks[i].page_start,
                page_end=chunks[i].page_end,
                applicable_models=chunks[i].applicable_models,
            )
            for n, i in enumerate(ids, 1)
        ]

    def search(self, query, models, top_k):
        return self.hits[:top_k]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--eval", type=Path, action="append", required=True)
    ap.add_argument("--legacy-ref", default="043d766")
    a = ap.parse_args(argv)
    old = load_legacy(a.legacy_ref)
    chunks = {c.chunk_id: c for c in load_chunks(a.chunks)}
    ids = [i for i in chunks if chunks[i].document_id in ("inkjet_ko", "laser_ko")][:20]
    o_idx, n_idx = old.RelationIndex(a.facts, chunks), new.RelationIndex(a.facts, chunks)
    n = bad = 0
    for path in a.eval:
        for ln in path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            q = json.loads(ln)["question"]
            models = in_scope_codes(q)
            n += 1
            same = (
                o_idx.parse(q) == n_idx.parse(q)
                and o_idx.terms(q) == n_idx.terms(q)
                and o_idx.cells(q, models) == n_idx.cells(q, models)
                and o_idx.lookup(q, models) == n_idx.lookup(q, models)
            )
            for place in ("prepend", "after3", "extend", "front"):
                ob = old.RelationalRetriever(FakeBase(ids, chunks), o_idx, 6, place)
                nb = new.RelationalRetriever(FakeBase(ids, chunks), n_idx, 6, place)
                same = same and [h.chunk_id for h in ob.search(q, models, 20)] == [
                    h.chunk_id for h in nb.search(q, models, 20)
                ]
            if not same:
                bad += 1
                print("불일치:", q[:80])
    print(f"질문 {n}개 × (parse·terms·cells·lookup + 배치 4종) 비교: 불일치 {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
