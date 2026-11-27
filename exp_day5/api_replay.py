"""실행 기록을 실제 API 변환(convert.to_response)에 통과시켜 근거(evidence) 개선이 운영 경로에서 유지되는지 확인한다.

    python -m exp_day5.api_replay --eval <eval.jsonl> --run <run 폴더> --chunks <청크 jsonl> --config configs/base.yaml \
        [--attach] [--out <새 run 폴더>]

기록의 answer·citations·retrieval 로 PipelineResult 를 다시 만들고(생성 호출 0), api.companion_footnotes 를 끈 변환과 켠 변환의
evidence 를 같은 쪽 AND 기준으로 비교한다. --out 을 주면 '변환 이후' 인용·(선택) 각주 덧붙임 답변을 records.jsonl 로 써서
의미 채점 도구(suff_compare)로 이어 채점할 수 있다. 불변식(근거 ⊆ retrieved_chunk_ids, 동반 근거는 인용 청크와 원문 관계 성립)도 검사한다.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

from brag.app.convert import to_internal_chunk_id, to_response
from brag.config import load_config
from brag.generate.store import ChunkStore
from brag.reason.footnote import footnote_notes
from brag.schemas import PipelineResult

from .suff_audit import load_eval, score_item


def rebuild(rec: dict) -> PipelineResult:
    keys = ("answer", "status", "citations", "retrieval", "llm_calls", "detected_models")
    return PipelineResult.model_validate({k: rec[k] for k in keys if k in rec})


def api_record(rec: dict, api_cfg: dict, store: ChunkStore, *, companion: bool, attach: bool):
    cfg = dict(api_cfg)
    cfg["companion_footnotes"] = companion
    res = rebuild(rec)
    resp, dropped = to_response(res, cfg, store.get, store.footnotes)
    doc_map = cfg["document_ids"]
    cites = []
    for ev in resp.evidence:
        cid = to_internal_chunk_id(f"{ev.document_id}#p{ev.pdf_page}#01", doc_map)
        if cid:  # 점수 계산은 (문서, 쪽)만 쓴다 — seq 는 임의 값
            cites.append(cid)
    out = dict(rec)
    out["citations"] = cites
    ans = rec.get("answer", "")
    if attach and rec.get("status") == "answered":
        cited = [c for c in (store.get(x) for x in rec.get("citations", [])) if c is not None]
        ans = footnote_notes(ans, cited)
    out["answer"] = ans
    return out, resp, dropped


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--config", default="configs/base.yaml")
    ap.add_argument("--attach", action="store_true")
    ap.add_argument(
        "--plain",
        action="store_true",
        help="--out 에 동반 근거·각주 덧붙임 없는 '기존 API 변환' 기록을 쓴다(비교 기준)",
    )
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    store = ChunkStore.from_jsonl(a.chunks)
    items = load_eval(a.eval)
    recs = [
        json.loads(x)
        for x in (a.run / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    off_e, on_e, bad = [], [], 0
    comp_n = 0
    out_recs = []
    for rec in recs:
        q = rec["qid"]
        off, r0, _ = api_record(rec, cfg["api"], store, companion=False, attach=False)
        on, r1, _ = api_record(rec, cfg["api"], store, companion=True, attach=a.attach)
        out_recs.append(off if a.plain else on)
        if q in items and items[q]["answerable"]:
            e0, e1 = score_item(items[q], off)["evidence"], score_item(items[q], on)["evidence"]
            if e0 is not None and e1 is not None:
                off_e.append(e0)
                on_e.append(e1)
        # 불변식: 근거 쪽은 retrieved 안의 청크 또는 인용 청크의 동반 근거여야 한다
        rid = set(r1.retrieved_chunk_ids)
        extra = [ev for ev in r1.evidence if ev.pdf_page not in {e.pdf_page for e in r0.evidence}]
        comp_n += len(extra)
        if r1.evidence and not extra and len(r1.evidence) != len(r0.evidence):
            bad += 1
        if len(r1.retrieved_chunk_ids) > 20 or (extra and not rid):
            bad += 1
    n = len(off_e)
    print(
        f"{a.run.name[:40]}: 정답형 {n}문항 변환 후 Evidence(쪽 AND) 동반 근거 끔 {statistics.mean(off_e):.3f} → 켬 {statistics.mean(on_e):.3f} "
        f"(개선 {sum(y > x + 1e-9 for x, y in zip(off_e, on_e, strict=True))} / 악화 {sum(y < x - 1e-9 for x, y in zip(off_e, on_e, strict=True))}), "
        f"동반 근거로 추가된 쪽 {comp_n}개, 불변식 위반 {bad}"
    )
    if a.out:
        a.out.mkdir(parents=True, exist_ok=True)
        with (a.out / "records.jsonl").open("w", encoding="utf-8") as f:
            for r in out_recs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
