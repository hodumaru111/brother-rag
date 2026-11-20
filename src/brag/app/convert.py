"""내부 PipelineResult -> Runner 응답(InvokeResponse) 변환 (docs/API.md "내부 모델 ↔ 응답 변환").

- 내부 status 는 응답에 노출하지 않는다. 오류·타임아웃도 응답에서는 거부 형식이지만,
  내부 기록(RunRecord.status)은 원래 값을 유지한다 — 변환은 기록이 끝난 뒤 이 모듈에서만 한다.
- 청크 본문은 응답에 넣지 않는다. 위치(문서·PDF 페이지)와 제목·절·URL 만 쓴다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from brag.app.contract import (
    MAX_EVIDENCE,
    MAX_RESPONSE_BYTES,
    MAX_RETRIEVED_CHUNK_IDS,
    RESPONSE_BYTES_MARGIN,
    Evidence,
    InvokeResponse,
)
from brag.schemas import FINAL_STAGE_ORDER, Chunk, PipelineResult, RetrievalHit, Status

ChunkLookup = Callable[[str], Chunk | None]

# 내부 chunk_id: '{document_id}:p{page_start:04d}:{seq:04d}' (schemas.Chunk)
_INTERNAL_ID = re.compile(r"^(?P<doc>.+):p(?P<page>\d+):(?P<seq>\d+)$")
# 응답용 chunk id: '{응답 document_id}#p{page}#{seq:02d}' (규격 예시 'MAN-LASER-CVL2508#p622#01')
_RESPONSE_ID = re.compile(r"^(?P<doc>.+)#p(?P<page>\d+)#(?P<seq>\d+)$")


def parse_internal_id(chunk_id: str) -> tuple[str, int, int] | None:
    m = _INTERNAL_ID.match(chunk_id)
    if not m:
        return None
    return m["doc"], int(m["page"]), int(m["seq"])


def to_response_chunk_id(chunk_id: str, doc_map: Mapping[str, str]) -> str | None:
    parsed = parse_internal_id(chunk_id)
    if parsed is None or parsed[0] not in doc_map:
        return None
    doc, page, seq = parsed
    return f"{doc_map[doc]}#p{page}#{seq:02d}"


def to_internal_chunk_id(response_id: str, doc_map: Mapping[str, str]) -> str | None:
    m = _RESPONSE_ID.match(response_id)
    if not m:
        return None
    reverse = {v: k for k, v in doc_map.items()}
    if m["doc"] not in reverse:
        return None
    return f"{reverse[m['doc']]}:p{int(m['page']):04d}:{int(m['seq']):04d}"


def final_stage_hits(result: PipelineResult) -> list[RetrievalHit]:
    """최종 검색 단계(FINAL_STAGE_ORDER 에서 처음 나오는 단계)의 hits 를 순위순으로."""
    for stage in FINAL_STAGE_ORDER:
        if stage in result.retrieval:
            return sorted(result.retrieval[stage], key=lambda h: h.rank)
    return []


def build_evidence(
    citations: list[str], doc_map: Mapping[str, str], lookup: ChunkLookup | None = None
) -> list[Evidence]:
    """인용 chunk_id -> 근거 위치. 문서 ID 대응이 없으면 버리고, (문서, 페이지) 중복은 하나만."""
    out: list[Evidence] = []
    seen: set[tuple[str, int]] = set()
    for cid in citations:
        chunk = lookup(cid) if lookup else None
        if chunk is not None:
            doc, page = chunk.document_id, chunk.page_start
        else:
            parsed = parse_internal_id(cid)
            if parsed is None:
                continue
            doc, page, _ = parsed
        if doc not in doc_map or (doc, page) in seen:
            continue
        seen.add((doc, page))
        out.append(
            Evidence(
                document_id=doc_map[doc],
                pdf_page=page,  # page_start = PDF 기준 1부터 (manifest page_citation_rule)
                title=chunk.title if chunk else None,
                section=chunk.section if chunk else None,
                url=(chunk.source_url or None) if chunk else None,
            )
        )
        if len(out) >= MAX_EVIDENCE:
            break
    return out


def build_retrieved_ids(result: PipelineResult, doc_map: Mapping[str, str]) -> list[str]:
    """검색이 실행됐으면 거부 시에도 최종 단계 hits 를 담는다. 검색 실패면 []."""
    if result.status == Status.RETRIEVAL_ERROR:
        return []
    ids: list[str] = []
    for hit in final_stage_hits(result):
        rid = to_response_chunk_id(hit.chunk_id, doc_map)
        if rid is not None:
            ids.append(rid)
        if len(ids) >= MAX_RETRIEVED_CHUNK_IDS:
            break
    return ids


def abstain_response(api_cfg: Mapping[str, Any]) -> InvokeResponse:
    return InvokeResponse(answer=api_cfg["abstain_message"], evidence=[], abstained=True)


def to_response(
    result: PipelineResult, api_cfg: Mapping[str, Any], lookup: ChunkLookup | None = None
) -> InvokeResponse:
    doc_map: Mapping[str, str] = api_cfg["document_ids"]
    retrieved = build_retrieved_ids(result, doc_map)
    if result.status == Status.ANSWERED and result.answer.strip():
        resp = InvokeResponse(
            answer=result.answer.strip(),
            evidence=build_evidence(result.citations, doc_map, lookup),
            abstained=False,
            retrieved_chunk_ids=retrieved,
        )
    else:
        # insufficient_evidence(정상 거부)와 retrieval/generation_error·timeout 은 응답에서 같은 모양.
        resp = abstain_response(api_cfg)
        resp.retrieved_chunk_ids = retrieved
    return fit_size(resp)


def to_json_bytes(resp: InvokeResponse) -> bytes:
    return resp.model_dump_json().encode("utf-8")


def fit_size(resp: InvokeResponse) -> InvokeResponse:
    """64KB 제한을 넘으면 답변을 줄인다 (근거·ID 는 개수 상한이 있어 작음)."""
    limit = MAX_RESPONSE_BYTES - RESPONSE_BYTES_MARGIN
    while len(to_json_bytes(resp)) > limit and len(resp.answer) > 1:
        over = len(to_json_bytes(resp)) - limit
        # JSON 이스케이프·멀티바이트를 감안해 넘친 바이트 수만큼 글자를 넉넉히 자른다
        cut = max(over, 1)
        resp.answer = resp.answer[: max(1, len(resp.answer) - cut)]
    return resp
