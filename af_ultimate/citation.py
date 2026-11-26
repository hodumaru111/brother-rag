"""근거 전용 단위(F08/F09/F11)의 인용 계약 처리 (docs/API.md '근거의 출처는 최종 검색 결과뿐', convert.py 검증 규칙 준수).
근거 전용 단위는 색인·ChunkStore 에 없으므로 그 ID 를 그대로 인용하면 convert.valid_citation_chunks 가 버린다.
따라서 인용은 같은 문서·같은 쪽에 있는 색인 청크(앵커: 단위 줄을 모두 포함, 모델 겹침)로 바꾼다. 쪽 번호는 보존된다.
앵커가 최종 단계 hits 에 없으면 파이프라인의 coverage 보강과 같은 방식으로 hits 끝에 덧붙인다(색인 실재 ID 만). 운영 코드는 수정하지 않는다."""

from __future__ import annotations

import re

from .text import is_subsequence_lines, nlines

EVIDENCE_ONLY = re.compile(r":p\d+:9[12456]\d{3}$")


def is_evidence_only(cid: str) -> bool:
    return bool(EVIDENCE_ONLY.search(cid))


class AnchorIndex:
    def __init__(self, ev: dict):
        self.by_page: dict[tuple[str, int], list] = {}
        for c in ev.values():
            if is_evidence_only(c.chunk_id):
                continue
            self.by_page.setdefault((c.document_id, c.page_start), []).append(c)

    def anchor(self, unit, partial=False):
        """단위 줄을 모두 포함하고 모델이 겹치는 같은 쪽 색인 청크. 우선순위: 모델 겹침 많은 것 → 짧은 것 → ID 순(결정적)."""
        ums = set(unit.applicable_models)
        if re.search(r":96\d{3}$", unit.chunk_id):
            # 구조 단위(FST)는 제목 목록이라 줄이 청크와 일치하지 않는다 → 같은 문서·첫 쪽에서 모델이 겹치는 청크 중 ID 가 가장 앞선 것(결정적)
            cand = [
                c
                for c in self.by_page.get((unit.document_id, unit.page_start), [])
                if ums & set(c.applicable_models)
            ]
            return min(
                cand, key=lambda c: (-len(ums & set(c.applicable_models)), c.chunk_id), default=None
            )
        best = None
        for c in self.by_page.get((unit.document_id, unit.page_start), []):
            if not (ums & set(c.applicable_models)) or not is_subsequence_lines(unit.text, c.text):
                continue
            key = (-len(ums & set(c.applicable_models)), len(c.text), c.chunk_id)
            if best is None or key < best[0]:
                best = (key, c)
        if (
            best is None and partial
        ):  # 조각 청크(#121) 색인처럼 단위 줄이 한 청크에 다 들어가지 않을 때: 같은 문서·쪽·모델 겹침인 청크 중 단위 줄을 가장 많이 담은 것(근거는 (문서, 쪽) 단위라 쪽 보존은 동일)
            ul = set(nlines(unit.text))
            cand = [
                (-len(ul & set(nlines(c.text))), len(c.text), c.chunk_id, c)
                for c in self.by_page.get((unit.document_id, unit.page_start), [])
                if ums & set(c.applicable_models)
            ]
            cand = [x for x in cand if x[0] < 0]
            return min(cand, key=lambda x: x[:3])[3] if cand else None
        return best[1] if best else None


def finalize(result, units, anchors: AnchorIndex, partial=False):
    """PipelineResult 후처리: 근거 전용 단위 인용 → 앵커 청크 ID, 앵커가 최종 hits 에 없으면 hits 끝에 덧붙임.
    반환: (새 result, 매핑 목록[{unit, anchor, page, appended}]). 근거 전용 인용이 없으면 result 를 그대로 반환."""
    from brag.schemas import FINAL_STAGE_ORDER, RetrievalHit

    by_id = {
        u.chunk.chunk_id if hasattr(u, "chunk") else u.chunk_id: (
            u.chunk if hasattr(u, "chunk") else u
        )
        for u in units
    }
    mapping, new, seen = [], [], set()
    stage = next((s for s in FINAL_STAGE_ORDER if s in result.retrieval), None)
    hits = (
        sorted(result.retrieval.get(stage, []), key=lambda h: h.rank) if stage is not None else []
    )
    have = {h.chunk_id for h in hits}
    if not any(is_evidence_only(c) for c in result.citations) and all(
        c in have or c not in by_id for c in result.citations
    ):
        return result, []
    extra = []
    for cid in result.citations:
        tgt = cid
        info = None
        if is_evidence_only(cid):
            u = by_id.get(cid)
            a = anchors.anchor(u, partial) if u is not None else None
            if a is None:
                continue  # 앵커 없음 → 인용 제외(검증 불가 근거는 인용하지 않음)
            tgt = a.chunk_id
            info = {"unit": cid, "anchor": tgt, "page": a.page_start, "appended": tgt not in have}
            if tgt not in have and stage is not None:
                have.add(tgt)
                extra.append(
                    RetrievalHit(
                        chunk_id=tgt,
                        rank=len(hits) + len(extra) + 1,
                        score=0.0,
                        document_id=a.document_id,
                        page_start=a.page_start,
                        page_end=a.page_end,
                        applicable_models=list(a.applicable_models),
                    )
                )
            mapping.append(info)
        elif cid not in have and cid in by_id and stage is not None:
            # 관계(F09 같은 행 다른 모델 원자·잔여 부모)로 들어온 색인 청크: 최종 hits 에 없으면 convert 가 인용을 버리므로 같은 방식으로 hits 끝에 덧붙임
            c = by_id[cid]
            have.add(cid)
            extra.append(
                RetrievalHit(
                    chunk_id=cid,
                    rank=len(hits) + len(extra) + 1,
                    score=0.0,
                    document_id=c.document_id,
                    page_start=c.page_start,
                    page_end=c.page_end,
                    applicable_models=list(c.applicable_models),
                )
            )
            mapping.append(
                {
                    "unit": cid,
                    "anchor": cid,
                    "page": c.page_start,
                    "appended": True,
                    "reason": "relation_added_not_in_final_hits",
                }
            )
        if tgt not in seen:
            seen.add(tgt)
            new.append(tgt)
    retr = dict(result.retrieval)
    if extra:
        retr[stage] = hits + extra
    return result.model_copy(update={"citations": new, "retrieval": retr}), mapping
