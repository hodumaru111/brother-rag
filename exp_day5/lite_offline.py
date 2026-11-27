"""AF-ULT-LITE(F10·F12 lite·F13) 조립기를 기존 실행 기록(trace)에 오프라인으로 적용해 현재 데이터 구성에서 실제로 동작하는지 본다(API 0).

    python -m exp_day5.lite_offline --eval <eval.jsonl> --run <run 폴더> --chunks <청크 jsonl> [--preset lite]

af_ultimate.assembler.Assembler 를 그대로 쓰고, 관계 색인(RelIndex: AF-07d 원자·관계)은 쓸 수 없는 현재 데이터(sub400o3p_tf_af + 브로슈어 D1)용으로
빈 관계(LiteRel)를 준다. 출력: 질문 유형 분포, F12 확신(confident) 문항 수, 컨텍스트 개수·글자 수 변화, 사실 행(table_row) 탈락, F13 fallback 수.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

from af_ultimate.assembler import Assembler, Unit
from af_ultimate.c1c2 import dedupe_overlap
from brag.generate.store import ChunkStore


class LiteRel:
    """AF 관계 색인 없이 F10·F12·F13 만 돌리기 위한 빈 관계(원자·부모·충돌·구조 없음)."""

    def __init__(self, store: ChunkStore) -> None:
        self.ev = store._by_id
        self.atoms: dict = {}
        self.parent: dict = {}
        self.conflicts: dict = {}
        self.same_row: dict = {}
        self.structure = None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--preset", default="lite")
    a = ap.parse_args(argv)
    store = ChunkStore.from_jsonl(a.chunks)
    rel = LiteRel(store)
    items = {
        json.loads(x)["qid"]: json.loads(x)
        for x in a.eval.read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    sub = (
        next(p for p in a.run.iterdir() if p.is_dir())
        if not (a.run / "trace.jsonl").exists()
        else a.run
    )
    trace = {
        json.loads(x)["qid"]: json.loads(x)
        for x in (sub / "trace.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    recs = {
        json.loads(x)["qid"]: json.loads(x)
        for x in (sub / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    asm = Assembler(rel, {"F10", "F12", "F13"}, a.preset)
    types, conf, fb = Counter(), 0, 0
    n_before, n_after, ch_before, ch_after, rows_lost = [], [], [], [], 0
    ch_dedupe, rows_dedupe_lost = [], 0
    for qid, it in items.items():
        t = trace.get(qid)
        if not t or qid not in recs:
            continue
        ids = list(dict.fromkeys(t.get("context", []) + t.get("extra_rows", [])))
        chunks = [store.get(i) for i in ids if store.get(i) is not None]
        models = recs[qid].get("detected_models", [])
        res = asm.assemble(
            it["question"], models, chunks, [], ranked_ids=t.get("search_ranked", [])
        )
        types[res.log["type"]] += 1
        conf += bool(res.log.get("dyn", {}).get("confident"))
        fb += bool(res.log.get("fallback"))
        kept = {u.id for u in res.units}
        dd = dedupe_overlap(
            [Unit(c) for c in chunks]
        )  # C2: 같은 쪽 조각의 겹친 줄 제거(정보 손실 없음)
        ch_dedupe.append(sum(len(u.chunk.text) for u in dd))
        rows_dedupe_lost += sum(
            1
            for c in chunks
            if c.chunk_type == "table_row" and c.chunk_id not in {u.id for u in dd}
        )
        n_before.append(len(chunks))
        n_after.append(len(res.units))
        ch_before.append(sum(len(c.text) for c in chunks))
        ch_after.append(sum(len(u.chunk.text) for u in res.units))
        rows_lost += sum(
            1 for c in chunks if c.chunk_type == "table_row" and c.chunk_id not in kept
        )
    n = len(n_before)
    print(
        f"{a.run.name[:36]}: {n}문항 유형 {dict(types)} | F12 확신 {conf}/{n} | F13 fallback {fb} | "
        f"컨텍스트 개수 {statistics.mean(n_before):.1f}→{statistics.mean(n_after):.1f}, "
        f"글자 {statistics.mean(ch_before):.0f}→{statistics.mean(ch_after):.0f} "
        f"({statistics.mean(ch_after) / statistics.mean(ch_before) - 1:+.1%}), 사실 행(table_row) 탈락 {rows_lost} | "
        f"겹친 줄 제거(C2)만: 글자 {statistics.mean(ch_dedupe):.0f} ({statistics.mean(ch_dedupe) / statistics.mean(ch_before) - 1:+.1%}), 사실 행 탈락 {rows_dedupe_lost}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
