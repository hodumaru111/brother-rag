"""JSONL 파일이 팀 데이터 계약(brag.schemas)을 지키는지 검사.

python scripts/validate_jsonl.py --type eval eval/*.jsonl
python scripts/validate_jsonl.py --type chunk data/processed/chunks.jsonl
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter

from pydantic import ValidationError

from brag.io import read_jsonl
from brag.schemas import Chunk, EvalItem, Grade, RunRecord

TYPES = {"chunk": Chunk, "eval": EvalItem, "run": RunRecord, "grade": Grade}
ID_FIELD = {"chunk": "chunk_id", "eval": "qid"}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--type", required=True, choices=TYPES)
    p.add_argument("files", nargs="+")
    a = p.parse_args()
    model, bad = TYPES[a.type], 0
    for fp in a.files:
        rows = list(read_jsonl(fp))
        ids = Counter()
        for i, r in enumerate(rows, 1):
            try:
                obj = model.model_validate(r)
            except ValidationError as e:
                bad += 1
                print(f"✗ {fp}#{i}: {e.errors()[0]['msg']} @ {e.errors()[0]['loc']}")
                continue
            if a.type in ID_FIELD:
                ids[getattr(obj, ID_FIELD[a.type])] += 1
        dups = [k for k, v in ids.items() if v > 1]
        if dups:
            bad += len(dups)
            print(f"✗ {fp}: 중복 ID {dups[:10]}")
        if a.type == "eval":
            cats = Counter(r.get("category") for r in rows)
            print(f"  {fp}: {len(rows)}문항 / 유형별 {dict(cats)}")
        if a.type == "chunk":
            models = Counter(m for r in rows for m in r.get("applicable_models", []))
            print(f"  {fp}: {len(rows)}청크 / 모델별 {dict(models)}")
    print("✓ 통과" if not bad else f"✗ 오류 {bad}건")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
