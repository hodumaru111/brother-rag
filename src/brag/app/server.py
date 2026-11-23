"""주최측 Runner 가 호출하는 Agent API 서버 (Team Agent API 규격 v2, docs/API.md).

    python -m brag.app.server --config configs/experiments/smoke.yaml
    (make serve CONFIG=...)

- GET  /health        : {"status": "ok", ...} — LLM·검색을 호출하지 않는다.
- POST /agent/invoke  : 답변·거부는 HTTP 200. 생성 SDK 응답에서 사용량이 누락되면 502.
- 인증 없음, 리다이렉트 없음, 문서 화면(/docs) 없음. 청크 본문·파일을 내려주는 경로를 만들지 않는다.
- 요청마다 독립 처리한다 (앞 질문의 정보를 다음 질문에 쓰지 않음). Memory 는 이 경로에서 쓰지 않는다.
- 실행 기록: 이 경로는 RunRecord 를 만들거나 저장하지 않는다 (RunRecord 는 평가 러너 run.py 전용).
  Runner 질문은 비공개 평가 문항이므로, 호출마다 로그 한 줄(JSON)로 request_id·내부 status·
  error_stage·지연·개수·토큰만 남기고 질문 원문·답변·청크 본문은 남기지 않는다.
- usage (API v2, 공지 11/22): 모든 응답에 보고 모델(설정의 생성·임베딩 모델)과 실측 토큰 합계를 넣는다.
  거부·오류·잘못된 요청 응답도 형식을 지키도록 채운다. 토큰을 다 셀 수 없었던 요청(시간 초과 등)은
  응답에는 아는 만큼만 넣고, 서버 로그에 usage_complete=false 로 남겨 '실측 0' 과 구분한다.
- 근거(evidence): 파이프라인이 RagPipeline 이면 그 ChunkStore 로 인용 청크를 찾는다.
  dummy 파이프라인은 ChunkStore 가 없어 evidence 가 항상 [] 이다 (응답 형식 점검용).
"""

from __future__ import annotations

import argparse
import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from brag.app.contract import HealthResponse, InvokeRequest, InvokeResponse
from brag.app.convert import (
    ChunkLookup,
    abstain_response,
    build_usage,
    reported_models,
    to_json_bytes,
    to_response,
    usage_is_complete,
)
from brag.config import load_config
from brag.pipeline import Pipeline, RagPipeline, answer_with_timeout, build_pipeline
from brag.run import git_sha as current_git_sha
from brag.schemas import Status

log = logging.getLogger("brag.app")

JSON_MEDIA_TYPE = "application/json; charset=utf-8"
MAX_LOGGED_REQUEST_ID = 64


def _json(resp: InvokeResponse) -> Response:
    # usage 누락(null)은 11/24 09:00 부터 Preflight FAIL. 빠뜨린 경로는 예외 -> invoke 의 except 가
    # usage 를 채운 거부 응답으로 바꾼다 (abstain_json).
    if resp.usage is None:
        raise ValueError("응답에 usage 가 없습니다")
    return Response(content=to_json_bytes(resp), status_code=200, media_type=JSON_MEDIA_TYPE)


def _log_event(**fields: Any) -> None:
    log.info(json.dumps(fields, ensure_ascii=False))


def create_app(
    cfg: dict[str, Any],
    pipeline: Pipeline | None = None,
    lookup: ChunkLookup | None = None,
    git_sha: str | None = None,
) -> FastAPI:
    """서버 시작 시 파이프라인을 한 번만 만든다 (색인·모델 로드는 파이프라인 생성 시점)."""
    api_cfg = cfg["api"]
    timeout_s = float(api_cfg["server_timeout_s"])
    pipe = pipeline if pipeline is not None else build_pipeline(cfg)
    if lookup is None and isinstance(pipe, RagPipeline):
        lookup = pipe.store.get
    sha = git_sha if git_sha is not None else current_git_sha()
    config_name = cfg.get("name")
    models = reported_models(cfg)

    def abstain_json(calls: list | None = None) -> Response:
        # 요청 오류: LLM 미호출이므로 토큰 0. 서버 예외: 파이프라인 결과가 있으면 그 호출 토큰을 보고
        resp = abstain_response(api_cfg)
        resp.usage = build_usage(calls or [], models)
        return _json(resp)

    app = FastAPI(
        title="brag agent",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
    )

    @app.get("/health")
    def health() -> Response:
        body = HealthResponse(git_sha=sha, config_name=config_name)
        return Response(content=body.model_dump_json(), media_type=JSON_MEDIA_TYPE)

    @app.post("/agent/invoke")
    async def invoke(request: Request) -> Response:
        request_id: str | None = None
        result = None
        try:
            raw = await request.body()
            try:
                req = InvokeRequest.model_validate(json.loads(raw))
            except (ValueError, ValidationError, TypeError):
                _log_event(
                    event="invoke", request_id=None, status="bad_request", usage_complete=True
                )
                return abstain_json()
            request_id = (req.request_id or "")[:MAX_LOGGED_REQUEST_ID] or None

            result, latency_ms = await run_in_threadpool(
                answer_with_timeout, pipe, req.question, timeout_s
            )
            if result.status == Status.GENERATION_ERROR and result.error_stage == "usage":
                _log_event(
                    event="invoke",
                    request_id=request_id,
                    status=str(result.status),
                    error_stage="usage",
                    latency_ms=round(latency_ms, 1),
                    n_llm_calls=len(result.llm_calls),
                    usage_complete=False,
                )
                return Response(status_code=502)
            resp, dropped = to_response(result, api_cfg, lookup)
            resp.usage = build_usage(result.llm_calls, models, result.cache_hit is True)
            citation_error = result.status == Status.ANSWERED and resp.abstained
            _log_event(
                event="invoke",
                request_id=request_id,
                status=str(Status.GENERATION_ERROR if citation_error else result.status),
                error_stage="citation" if citation_error else result.error_stage,
                latency_ms=round(latency_ms, 1),
                abstained=resp.abstained,
                n_evidence=len(resp.evidence),
                n_citations_dropped=dropped,
                n_retrieved=len(resp.retrieved_chunk_ids),
                n_llm_calls=len(result.llm_calls),
                total_tokens=resp.usage.total_tokens,
                usage_complete=usage_is_complete(result),
            )
            return _json(resp)
        except Exception as e:  # noqa: BLE001 — Runner 에는 항상 200 + 형식으로 응답
            _log_event(
                event="invoke",
                request_id=request_id,
                status="server_error",
                error=type(e).__name__,
                usage_complete=result is None or usage_is_complete(result),
            )
            return abstain_json(result.llm_calls if result is not None else None)

    return app


def main() -> None:
    p = argparse.ArgumentParser(description="Runner 용 Agent API 서버")
    p.add_argument("--config", required=True)
    p.add_argument("--host", help="기본값: config api.host")
    p.add_argument("--port", type=int, help="기본값: config api.port")
    a = p.parse_args()

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cfg = load_config(a.config)
    app = create_app(cfg)
    uvicorn.run(
        app,
        host=a.host or cfg["api"]["host"],
        port=a.port or int(cfg["api"]["port"]),
        log_level="info",
    )


if __name__ == "__main__":
    main()
