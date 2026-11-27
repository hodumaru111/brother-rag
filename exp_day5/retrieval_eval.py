"""D0/D1 오프라인 검색 비교 (BM25+Vector Hybrid minmax, 질문 모델 필터. 재정렬·질문 분해(LLM) 없음).

    python -m exp_day5.retrieval_eval --config configs/experiments/DAY5_v13_bro_v3_d1.yaml --eval eval/day5_dev_v3.jsonl \
        --raw-brochure .cache/day5/raw --raw-manual <data/raw> --out .cache/day5/retr_d1.json --env-file <.env>

운영 구성의 로컬 cross-encoder(bge-reranker) 는 이 PC 에 모델·torch 가 없고 신규 다운로드가 금지라 재현하지 않는다.
이 도구는 재정렬이 받는 입력(Hybrid 후보)의 품질을 본다. 쿼리 임베딩에만 API 를 쓴다(질문당 1회).

지표 (K=5, 20)
- hit/full : 정답 (문서, 쪽) 중 하나/전부를 덮는 청크가 상위 K 안에 있음 (쪽 단위, 청킹 무관)
- fact     : 브로슈어 checks(값·단위·기준 문장) 중 상위 K 청크 본문에 있는 비율
- attrib   : 위 값이 '대상 모델명과 같은 줄(또는 같은 청크의 모델 접두)'에 있는 비율 → 값-모델 연결이 보존됐는가
- oos      : 상위 K 의 브로슈어 청크 중 범위 밖 모델명이 본문에 있는 수 (오귀속 위험)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from brag.models import in_scope_codes

from .build_evalset import BI, BL, ITEMS, compact

BRO = {BI, BL}
OOS = re.compile(r"(?:DCP-T236|DCP-T436W|DCP-T536DW|MFC-T935DW|HL-L2400D)")


def attributed(text: str, sub: str, models: list[str]) -> bool:
    """값(sub)이 있는 줄에 대상 모델명이 같이 있거나, '모델: 값' 접두 형태로 이어진다."""
    s = compact(sub)
    for line in text.split("\n"):
        if s in compact(line) and any(m in line for m in models):
            return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--ks", default="5,20")
    ap.add_argument(
        "--facts",
        type=Path,
        help="관계 사실 저장소(facts.jsonl). 주면 필요 칸 확보율(근거 충분성 하한)을 함께 낸다",
    )
    ap.add_argument(
        "--search-k",
        type=int,
        default=0,
        help="검색기에 요청할 top_k (0이면 max(ks)). extend 배치는 이 값을 넘는 후보를 반환한다",
    )
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    import importlib

    from brag.config import load_config
    from brag.retrieve.build_index import load_chunks

    cfg = load_config(a.config)
    chunks = {c.chunk_id: c for c in load_chunks(Path(cfg["data"]["chunks"]))}
    mod, fn = cfg["retrieval"]["factory"].split(":")
    retr = getattr(importlib.import_module(mod), fn)(cfg)
    rel_index = None
    if a.facts:
        from .relation_retrieval import RelationIndex

        rel_index = RelationIndex(a.facts, chunks)
    checks_by_qid = {it["qid"]: it["checks"] for it in ITEMS}
    rows = [json.loads(ln) for ln in a.eval.read_text(encoding="utf-8").splitlines() if ln.strip()]
    ks = [int(k) for k in a.ks.split(",")]
    per_q, agg = (
        [],
        {
            k: {
                "n": 0,
                "hit": 0,
                "full": 0,
                "fact": 0.0,
                "attrib": 0.0,
                "oos": 0,
                "bro_slots": 0,
                "mrr": 0.0,
            }
            for k in ks
        },
    )
    for r in rows:
        if not r["answerable"]:
            continue
        models = in_scope_codes(r["question"])
        hits = retr.search(r["question"], models, a.search_k or max(ks))
        gold = [(g["document_id"], g["page"]) for g in r["gold_evidence"]]
        bro_checks = [(d, p, s) for d, p, s in checks_by_qid.get(r["qid"], []) if d in BRO]
        rec = {
            "qid": r["qid"],
            "models": models,
            "top": [(h.chunk_id, round(h.score, 3)) for h in hits[:5]],
        }
        for k in ks:
            top = hits[:k]
            tx = [chunks[h.chunk_id].text for h in top]

            def covers(d, p, top=top):
                return any(h.document_id == d and h.page_start <= p <= h.page_end for h in top)

            hit = any(covers(d, p) for d, p in gold)
            full = all(covers(d, p) for d, p in gold)
            fact = sum(any(compact(s) in compact(t) for t in tx) for _, _, s in bro_checks)
            att = sum(
                any(attributed(t, s, r["target_models"]) for t in tx) for _, _, s in bro_checks
            )
            n = len(bro_checks)
            oos = sum(
                1
                for h, t in zip(top, tx, strict=True)
                if h.document_id in BRO and OOS.search(t) and "블랙 1병" not in t
            )
            first = next(
                (
                    i
                    for i, h in enumerate(hits, 1)
                    if any(h.document_id == d and h.page_start <= p <= h.page_end for d, p in gold)
                ),
                None,
            )
            a_ = agg[k]
            a_["n"] += 1
            a_["hit"] += hit
            a_["full"] += full
            a_["oos"] += oos
            a_["bro_slots"] += sum(h.document_id in BRO for h in top)
            a_["mrr"] += (1 / first) if first and first <= k else 0.0
            if n:
                a_["fact"] += fact / n
                a_["attrib"] += att / n
                a_.setdefault("n_fact", 0)
                a_["n_fact"] += 1
            if rel_index is not None:
                from .evidence_matrix import coverage

                cells = rel_index.cells(r["question"], models)
                got, need, miss = coverage(cells, [h.chunk_id for h in top])
                if need:
                    a_["cell_got"] = a_.get("cell_got", 0) + got
                    a_["cell_need"] = a_.get("cell_need", 0) + need
                    a_["cell_all"] = a_.get("cell_all", 0) + (got == need)
                    a_["cell_q"] = a_.get("cell_q", 0) + 1
                rec[f"cells{k}"] = f"{got}/{need}"
            rec[f"k{k}"] = {
                "hit": hit,
                "full": full,
                "fact": f"{fact}/{n}",
                "attrib": f"{att}/{n}",
                "oos": oos,
            }
        per_q.append(rec)
    summary = {}
    for k, a_ in agg.items():
        nf = a_.get("n_fact", 0) or 1
        summary[f"K={k}"] = {
            "questions": a_["n"], "hit": round(a_["hit"] / a_["n"], 3), "full": round(a_["full"] / a_["n"], 3),
            "mrr": round(a_["mrr"] / a_["n"], 3), "fact_recall": round(a_["fact"] / nf, 3),
            "attrib_recall": round(a_["attrib"] / nf, 3), "oos_chunks": a_["oos"], "brochure_slots": a_["bro_slots"],
        }  # fmt: skip
        if a_.get("cell_need"):
            summary[f"K={k}"]["cell_coverage"] = round(a_["cell_got"] / a_["cell_need"], 3)
            summary[f"K={k}"]["all_cells_questions"] = f"{a_['cell_all']}/{a_['cell_q']}"
    out = {
        "config": a.config.name,
        "chunks": cfg["data"]["chunks"],
        "summary": summary,
        "per_question": per_q,
    }
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
