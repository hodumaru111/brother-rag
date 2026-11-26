"""근거 전용 단위 325개의 인용 계약 검증 (API 0회, 운영 코드 무수정). 사용: python -m af_ultimate.citation_contract <출력 json>
검증: ID 형식, 앵커(색인 청크) 존재, finalize 전/후 convert.py 검증, 쪽 보존, 모델 호환, 같은 쪽 다중 근거, evidence 최대 5, 응답 ID 변환."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
import yaml

from af_ultimate.citation import AnchorIndex, finalize, is_evidence_only
from af_ultimate.relidx import RelIndex
from brag.app import convert as CV
from brag.app.contract import MAX_EVIDENCE
from brag.generate.store import ChunkStore
from brag.schemas import FINAL_STAGE_ORDER, PipelineResult, RetrievalHit, Status

STAGE = FINAL_STAGE_ORDER[0]


def all_units(rel):
    units = {}
    for a in rel.fn:
        for u in rel.footnote_units(a):
            units[u.chunk_id] = u
    for a in rel.head:
        u = rel.heading_unit(a)
        if u:
            units[u.chunk_id] = u
    for pid in set(rel.prv) | set(rel.nxt):
        for u in (
            (rel.prev_tail(pid) if pid in rel.prv else None),
            (rel.next_head(pid) if pid in rel.nxt else None),
        ):
            if u:
                units[u.chunk_id] = u
    return units


def hit(c, rank):
    return RetrievalHit(
        chunk_id=c.chunk_id,
        rank=rank,
        score=1.0,
        document_id=c.document_id,
        page_start=c.page_start,
        page_end=c.page_end,
        applicable_models=list(c.applicable_models),
    )


def result(cites, hits, models):
    return PipelineResult(
        answer="a [1]",
        status=Status.ANSWERED,
        citations=list(cites),
        retrieval={STAGE: [hit(c, i) for i, c in enumerate(hits, 1)]},
        detected_models=list(models),
    )


def main(out):
    rel = RelIndex(WORK, REPO)
    units = all_units(rel)
    anchors = AnchorIndex(rel.ev)
    doc_map = yaml.safe_load(open(REPO / "configs/base.yaml", encoding="utf-8"))["api"][
        "document_ids"
    ]
    store = ChunkStore(rel.ev.values())
    res = {"units": len(units), "kinds": dict(Counter(c.rsplit(":", 1)[1][:2] for c in units))}
    c = Counter()
    fails = []
    for cid, u in units.items():
        c["id_parse_ok"] += CV.parse_internal_id(cid) is not None
        c["response_id_ok"] += CV.to_response_chunk_id(cid, doc_map) is not None
        c["in_store"] += store.get(cid) is not None  # 기대: 0 (색인·저장소에 없음)
        a = anchors.anchor(u)
        if a is None:
            fails.append((cid, "no_anchor"))
            continue
        c["anchor_found"] += 1
        c["anchor_same_doc_page"] += (a.document_id, a.page_start) == (u.document_id, u.page_start)
        c["anchor_in_store"] += store.get(a.chunk_id) is not None
        mdl = u.applicable_models[0]
        # (A) 수정 전: 근거 전용 ID 직접 인용 → convert 가 버림(근거 손실)
        base = rel.ev[a.chunk_id]
        hits0 = [base]
        r0 = result([cid], hits0, [mdl])
        k0, d0 = CV.valid_citation_chunks(r0, store.get)
        c["raw_unit_citation_kept"] += len(k0)
        c["raw_unit_citation_dropped"] += d0
        # (B) finalize 후: 앵커로 치환, 앵커가 최종 hits 에 없는 경우를 시험하기 위해 hits 는 일부러 다른 청크
        other = next(
            x
            for x in rel.ev.values()
            if x.chunk_id != a.chunk_id and not is_evidence_only(x.chunk_id)
        )
        r1 = result([cid], [other], [mdl])
        r2, mp = finalize(r1, [u], anchors)
        kept, dropped = CV.valid_citation_chunks(r2, store.get)
        ok = (
            len(kept) == 1
            and dropped == 0
            and kept[0].page_start == u.page_start
            and kept[0].document_id == u.document_id
        )
        c["finalize_citation_valid_and_page_preserved"] += ok
        if not ok:
            fails.append((cid, "finalize_invalid"))
        ev = CV.build_evidence(kept, doc_map)
        c["evidence_page_equals_unit_page"] += (
            bool(ev)
            and ev[0].pdf_page == u.page_start
            and ev[0].document_id == doc_map[u.document_id]
        )
        c["anchor_in_final_hits_after"] += any(
            h.chunk_id == a.chunk_id for h in CV.final_stage_hits(r2)
        )
        c["retrieved_ids_convertible"] += all(
            CV.to_response_chunk_id(h.chunk_id, doc_map) for h in CV.final_stage_hits(r2)
        )
        # 모델 호환: 단위 모델이 아닌 다른 모델 질문이면 근거에서 제외되어야 함(교차 모델 인용 차단)
        foreign = "HL-L9999ZZ"
        r3 = result([cid], [other], [foreign])
        r3, _ = finalize(r3, [u], anchors)
        k3, d3 = CV.valid_citation_chunks(r3, store.get)
        c["foreign_model_blocked"] += len(k3) == 0
        c["unit_models_nonempty_and_equal_anchor_overlap"] += bool(
            set(u.applicable_models) & set(a.applicable_models)
        )
        # 같은 쪽 다중 근거: 같은 (문서, 쪽)의 다른 청크 + 단위 → evidence 1개
        same = [
            x
            for x in rel.ev.values()
            if (x.document_id, x.page_start) == (u.document_id, u.page_start)
            and not is_evidence_only(x.chunk_id)
        ]
        r4 = result([cid] + [x.chunk_id for x in same], same + [other], [mdl])
        r4, _ = finalize(r4, [u], anchors)
        k4, _ = CV.valid_citation_chunks(r4, store.get)
        c["same_page_evidence_deduped"] += (
            len([e for e in CV.build_evidence(k4, doc_map) if e.pdf_page == u.page_start]) == 1
        )
    # evidence 최대 5: 서로 다른 쪽 8개 인용
    pages = {}
    for x in rel.ev.values():
        if not is_evidence_only(x.chunk_id):
            pages.setdefault((x.document_id, x.page_start), x)
    many = list(pages.values())[:8]
    r5 = result([x.chunk_id for x in many], many, [])
    k5, _ = CV.valid_citation_chunks(r5, store.get)
    res["max5"] = {
        "cited_distinct_pages": len(many),
        "evidence_len": len(CV.build_evidence(k5, doc_map)),
        "limit": MAX_EVIDENCE,
    }
    # 앵커 없을 때 안전 처리: 알 수 없는 근거 전용 ID → 인용 제외
    ghost = "inkjet_ko:p0001:91999"
    base_hit = next(iter(rel.ev.values()))
    r6, _ = finalize(result([ghost, base_hit.chunk_id], [base_hit], []), [], anchors)
    res["unknown_unit_dropped_safely"] = r6.citations == [base_hit.chunk_id]
    res["counts"] = dict(c)
    res["failures"] = fails[:20]
    res["failure_count"] = len(fails)
    n = len(units)
    res["pass"] = (
        not fails
        and c["response_id_ok"] == n
        and c["in_store"] == 0
        and c["raw_unit_citation_kept"] == 0
        and all(
            c[k] == n
            for k in [
                "anchor_found",
                "anchor_same_doc_page",
                "anchor_in_store",
                "finalize_citation_valid_and_page_preserved",
                "evidence_page_equals_unit_page",
                "anchor_in_final_hits_after",
                "retrieved_ids_convertible",
                "foreign_model_blocked",
                "same_page_evidence_deduped",
            ]
        )
        and res["max5"]["evidence_len"] <= MAX_EVIDENCE
        and res["unknown_unit_dropped_safely"]
    )
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(
        main(
            sys.argv[1]
            if len(sys.argv) > 1
            else str(WORK / "af_ultimate" / "preflight" / "citation_contract.json")
        )
    )

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
