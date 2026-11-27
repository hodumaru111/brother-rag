"""내부 PipelineResult -> Runner 응답(InvokeResponse) 변환 (docs/API.md "내부 모델 ↔ 응답 변환").

- 내부 status 는 응답에 노출하지 않는다. 오류·타임아웃도 응답에서는 거부 형식이지만,
  내부 기록(RunRecord.status)은 원래 값을 유지한다 — 변환은 기록이 끝난 뒤 이 모듈에서만 한다.
- 청크 본문은 응답에 넣지 않는다. 위치(문서·PDF 페이지)와 제목·절·URL 만 쓴다.
- 근거(evidence)는 최종 검색 hits·ChunkStore·질문 모델로 검증된 인용만 쓴다 (valid_citation_chunks).
  ChunkStore 가 없는 파이프라인(DummyPipeline)에서는 근거가 항상 [] 이다.
- api.evidence_fill 이 켜져 있으면(기본 꺼짐) 답변 시 인용 뒤에 최종 검색 hits 를 순위대로 채운다
  (같은 검증 조건, 최대 5개). Runner 는 evidence 앞 5개를 채점하므로 정답 쪽이 검색됐지만 인용되지
  않은 경우를 줄이려는 설정이다. 거부 응답의 evidence 는 항상 [] 이다.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from brag.app.contract import (
    MAX_EVIDENCE,
    MAX_RESPONSE_BYTES,
    MAX_RETRIEVED_CHUNK_IDS,
    RESPONSE_BYTES_MARGIN,
    Evidence,
    InvokeResponse,
    Usage,
)
from brag.reason.footnote import companion_chunks
from brag.schemas import FINAL_STAGE_ORDER, Chunk, LLMCall, PipelineResult, RetrievalHit, Status

ChunkLookup = Callable[[str], Chunk | None]
FootnoteLookup = Callable[[str], Sequence[Chunk]]  # 문서 ID → 그 문서의 각주 범례 청크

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


def valid_citation_chunks(
    result: PipelineResult, lookup: ChunkLookup | None
) -> tuple[list[Chunk], int]:
    """근거로 쓸 수 있는 인용만 남긴다. (남은 청크, 버린 개수) 반환.

    다음을 모두 만족해야 근거가 된다 (docs/API.md 인용 구성):
    - 최종 검색 단계 hits 에 있는 chunk_id (검색된 근거만 인용)
    - ChunkStore 에 실재하는 청크 (ID 문자열에서 문서·페이지를 추측하지 않음)
    - 질문에서 모델을 찾았다면 그 모델 중 하나 이상에 적용되는 청크 (교차 모델 인용 차단)
    lookup 이 없으면(ChunkStore 미연결) 근거는 비어 있다.
    """
    if lookup is None:
        return [], len(result.citations)
    final_ids = {h.chunk_id for h in final_stage_hits(result)}
    models = set(result.detected_models)
    kept: list[Chunk] = []
    dropped = 0
    for cid in result.citations:
        chunk = lookup(cid) if cid in final_ids else None
        if chunk is None or (models and not models & set(chunk.applicable_models)):
            dropped += 1
            continue
        kept.append(chunk)
    return kept, dropped


def fill_from_final_hits(
    result: PipelineResult, lookup: ChunkLookup | None, cited: list[Chunk]
) -> list[Chunk]:
    """api.evidence_fill: 검증된 인용 뒤에 최종 검색 hits 를 순위대로 덧붙인다 (인용이 먼저).

    덧붙이는 청크도 인용과 같은 조건(최종 hits·ChunkStore 실재·질문 모델 적용)을 지킨다.
    개수 제한(MAX_EVIDENCE)과 (문서, 페이지) 중복 제거는 build_evidence 가 한다.
    """
    if lookup is None:
        return cited
    models = set(result.detected_models)
    out = list(cited)
    seen = {c.chunk_id for c in cited}
    for hit in final_stage_hits(result):
        if hit.chunk_id in seen:
            continue
        chunk = lookup(hit.chunk_id)
        if chunk is None or (models and not models & set(chunk.applicable_models)):
            continue
        seen.add(hit.chunk_id)
        out.append(chunk)
    return out


def build_evidence(chunks: list[Chunk], doc_map: Mapping[str, str]) -> list[Evidence]:
    """검증된 청크 -> 근거 위치. 문서 ID 대응이 없으면 버리고, (문서, 페이지) 중복은 하나만."""
    out: list[Evidence] = []
    seen: set[tuple[str, int]] = set()
    for chunk in chunks:
        doc, page = chunk.document_id, chunk.page_start
        if doc not in doc_map or (doc, page) in seen:
            continue
        seen.add((doc, page))
        out.append(
            Evidence(
                document_id=doc_map[doc],
                pdf_page=page,  # page_start = PDF 기준 1부터 (manifest page_citation_rule)
                title=chunk.title,
                section=chunk.section,
                url=chunk.source_url or None,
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


def companion_evidence(
    cited: list[Chunk], result: PipelineResult, footnotes: FootnoteLookup | None
) -> list[Chunk]:
    """검증된 인용 청크의 각주 범례 청크(동반 근거). 값 청크↔범례 원문 관계가 성립할 때만 (reason.footnote)."""
    if footnotes is None or not cited:
        return []
    legends: list[Chunk] = []
    for doc in {c.document_id for c in cited}:
        legends.extend(footnotes(doc))
    return companion_chunks(cited, legends, result.detected_models)


def with_companion_ids(
    retrieved: list[str], companions: list[Chunk], doc_map: Mapping[str, str]
) -> list[str]:
    """동반 근거도 retrieved_chunk_ids 에 담는다(근거는 retrieved 안에서만 나온다는 규칙 유지).

    최대 개수(20)를 넘으면 꼬리(낮은 순위)를 덜어 낸다. 상위 순위·Hit@5 는 바뀌지 않는다.
    """
    ids = list(retrieved)
    for c in companions:
        rid = to_response_chunk_id(c.chunk_id, doc_map)
        if rid is None or rid in ids:
            continue
        if len(ids) >= MAX_RETRIEVED_CHUNK_IDS:
            ids.pop()
        ids.append(rid)
    return ids


def to_response(
    result: PipelineResult,
    api_cfg: Mapping[str, Any],
    lookup: ChunkLookup | None = None,
    footnotes: FootnoteLookup | None = None,
) -> tuple[InvokeResponse, int]:
    """(응답, 검증에서 버린 인용 수) 반환. 버린 수는 서버 로그용.

    api.companion_footnotes(기본 꺼짐)가 켜져 있고 footnotes(문서 → 각주 범례 청크)가 있으면, 검증된 인용 청크와
    원문 관계가 성립하는 범례 청크를 동반 근거로 인용 뒤에 더한다(reason.footnote 의 검증). 인용 허용 목록은 넓히지 않는다.
    """
    doc_map: Mapping[str, str] = api_cfg["document_ids"]
    retrieved = build_retrieved_ids(result, doc_map)
    dropped = 0
    if result.status == Status.ANSWERED and result.answer.strip():
        chunks, dropped = valid_citation_chunks(result, lookup)
        if api_cfg.get("companion_footnotes", False):
            comp = companion_evidence(chunks, result, footnotes)
            chunks = chunks + comp
            retrieved = with_companion_ids(retrieved, comp, doc_map)
        if api_cfg.get("evidence_fill", False):
            chunks = fill_from_final_hits(result, lookup, chunks)
        resp = InvokeResponse(
            answer=result.answer.strip(),
            evidence=build_evidence(chunks, doc_map),
            abstained=False,
            retrieved_chunk_ids=retrieved,
        )
    else:
        # insufficient_evidence(정상 거부)와 retrieval/generation_error·timeout 은 응답에서 같은 모양.
        resp = abstain_response(api_cfg)
        resp.retrieved_chunk_ids = retrieved
    return fit_size(resp), dropped


def reported_models(cfg: Mapping[str, Any]) -> tuple[str, str]:
    """응답 usage 에 보고할 (생성 모델, 임베딩 모델). 설정에서 읽는다 (공식: gpt-6-luna / text-embedding-3-small).

    API 가 돌려주는 세부 모델명(날짜 접미사 등)이 아니라 설정한 모델명을 보고한다 — Preflight 는 공식 모델명과 비교한다.
    """
    try:
        return str(cfg["generation"]["model"]), str(cfg["retrieval"]["vector"]["embedding_model"])
    except (KeyError, TypeError) as e:
        raise ValueError(
            "usage 보고용 configs generation.model / retrieval.vector.embedding_model 이 필요합니다"
        ) from e


def build_usage(calls: list[LLMCall], models: tuple[str, str]) -> Usage:
    """실측 토큰 합계 (재시도 포함, 실패한 시도는 토큰 0). 가짜 백엔드의 추정 토큰은 넣지 않는다.

    LLM 을 부르지 않은 문항(검색 전 거부·검색 실패·dummy)은 0.
    알려진 과소 집계 (v2 규격 확인 전까지 유지): 서버 시간 한도에 걸린 문항과 파이프라인 실행 뒤
    서버 예외가 난 문항은 호출 기록(llm_calls)을 받지 못해, 실제로 과금된 호출이 있어도 0 으로 보고된다
    (answer_with_timeout 이 작업 스레드를 기다리지 않고 새 TIMEOUT 결과를 만든다).
    """
    measured = [c for c in calls if c.token_source == "measured" and not c.cached]
    tin = sum(c.input_tokens for c in measured)
    tout = sum(c.output_tokens for c in measured)
    return Usage(
        model=models[0],
        input_tokens=tin,
        output_tokens=tout,
        total_tokens=tin + tout,
        embedding_model=models[1],
        # 호출 기록이 있고 전부 캐시 적중일 때만 true. 호출이 없던 거부·오류는 캐시 답변이 아니다
        cache_hit=bool(calls) and all(c.cached for c in calls),
    )


def usage_is_complete(result: PipelineResult) -> bool:
    """usage 토큰이 실제 사용량을 다 담았는지.

    False: 시간 초과(끊긴 호출은 API 가 사용량을 돌려주지 않음), 또는 파이프라인 예외로 호출 기록을
    잃은 경우(answer_with_timeout 이 error_stage="runner" 결과를 새로 만듦), 실패한 LLM 시도가 있는 경우.
    이때 응답의 0 은
    '호출 없음'이 아니라 '셀 수 없음'일 수 있다 -> 서버 로그·내부 보고서에서 구분한다.
    """
    # 실패한 시도(5xx·연결 끊김 등)도 제공사가 이미 처리했을 수 있어 실제 사용량을 모른다
    failed_attempt = any(c.error for c in result.llm_calls)
    return result.status != Status.TIMEOUT and result.error_stage != "runner" and not failed_attempt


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
