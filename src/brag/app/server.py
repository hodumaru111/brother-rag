"""주최측 Runner 가 호출하는 Agent API 서버 (Team Agent API 규격 v1, docs/API.md).

    python -m brag.app.server --config configs/experiments/smoke.yaml
    (make serve CONFIG=...)

- GET  /health        : {"status": "ok", ...} — LLM·검색을 호출하지 않는다.
- POST /agent/invoke  : 어떤 경우에도 HTTP 200 + 규격 형식. 예외·타임아웃·잘못된 요청은 거부 형식.
- 인증 없음, 리다이렉트 없음, 문서 화면(/docs) 없음. 청크 본문·파일을 내려주는 경로를 만들지 않는다.
- 요청마다 독립 처리한다 (앞 질문의 정보를 다음 질문에 쓰지 않음). Memory 는 이 경로에서 쓰지 않는다.
- 실행 기록: 이 경로는 RunRecord 를 만들거나 저장하지 않는다 (RunRecord 는 평가 러너 run.py 전용).
  Runner 질문은 비공개 평가 문항이므로, 호출마다 로그 한 줄(JSON)로 request_id·내부 status·
  error_stage·지연·개수·토큰만 남긴다. 팀 전용 응답 보관은 별도 VM 저장 경로를 설정한 경우에만 적용한다.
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
import os
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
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
from brag.app.runner_archive import DEFAULT_MAX_BYTES, RunnerArchive, is_runner_request_id
from brag.config import load_config
from brag.pipeline import Pipeline, RagPipeline, answer_with_timeout, build_pipeline
from brag.run import git_sha as current_git_sha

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
    runner_archive: RunnerArchive | None = None,
) -> FastAPI:
    """서버 시작 시 파이프라인을 한 번만 만든다 (색인·모델 로드는 파이프라인 생성 시점)."""
    api_cfg = cfg["api"]
    timeout_s = float(api_cfg["server_timeout_s"])
    # 응답을 직렬화·전송할 여유(api.response_margin_s, 기본 0 = 기존 동작): 파이프라인 한도를 그만큼 앞당긴다
    margin_s = float(api_cfg.get("response_margin_s", 0.0))
    if not 0.0 <= margin_s < timeout_s:
        raise ValueError("api.response_margin_s 는 0 이상 server_timeout_s 미만이어야 합니다")
    pipeline_timeout_s = timeout_s - margin_s
    # 시간 초과 응답 usage 에 그때까지 끝난 호출의 토큰을 넣을지(api.report_partial_usage_on_timeout, 기본 꺼짐 = 기존 0 보고).
    # 끝나지 않은 호출은 어느 쪽이든 사용량을 알 수 없고 usage_complete=false 로만 남는다
    report_partial = bool(api_cfg.get("report_partial_usage_on_timeout", False))
    max_active = int(
        api_cfg.get("max_active_workers", 0)
    )  # 끝나지 않은 작업이 이 수 이상이면 새 요청을 바로 거부(0=끔)
    stage_trace = bool(
        api_cfg.get("stage_trace", True)
    )  # 요청별 단계 소요 진단 로그 한 줄(질문·답변 원문 없음)
    pipe = pipeline if pipeline is not None else build_pipeline(cfg)
    footnotes = None
    if lookup is None and isinstance(pipe, RagPipeline):
        lookup = pipe.store.get
        footnotes = (
            pipe.store.footnotes
        )  # api.companion_footnotes(기본 꺼짐)일 때만 convert 가 쓴다
    sha = git_sha if git_sha is not None else current_git_sha()
    config_name = cfg.get("name")
    models = reported_models(cfg)

    def abstain_json(calls: list | None = None) -> Response:
        # 요청 오류: LLM 미호출이므로 토큰 0. 서버 예외: 파이프라인 결과가 있으면 그 호출 토큰을 보고
        resp = abstain_response(api_cfg)
        resp.usage = build_usage(calls or [], models)
        return _json(resp)

    async def archive_response(
        req: InvokeRequest | None, received_at: datetime, response: Response
    ) -> Response:
        if runner_archive and req and req.request_id and is_runner_request_id(req.request_id):
            try:
                await run_in_threadpool(
                    runner_archive.append, received_at, req.request_id, req.question, response.body
                )
            except (OSError, ValueError) as exc:
                _log_event(
                    event="runner_archive_error",
                    request_id=req.request_id,
                    error=type(exc).__name__,
                )
        return response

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
        received_at = datetime.now(UTC)
        t_recv = time.perf_counter()  # 한도·지연의 기준: 요청 수신 시각(큐 대기 포함)
        req: InvokeRequest | None = None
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

            diag: dict[str, Any] = {}
            result, latency_ms = await run_in_threadpool(
                partial(
                    answer_with_timeout,
                    pipe,
                    req.question,
                    pipeline_timeout_s,
                    diag=diag,
                    started_at=t_recv,
                    partial_calls_on_timeout=report_partial,
                    max_active_workers=max_active,
                )
            )
            if stage_trace:
                _log_event(
                    event="invoke_stages",
                    request_id=request_id,
                    deadline_s=pipeline_timeout_s,
                    **diag,
                )
            resp, dropped = to_response(result, api_cfg, lookup, footnotes)
            resp.usage = build_usage(result.llm_calls, models)
            _log_event(
                event="invoke",
                request_id=request_id,
                status=str(result.status),  # 내부 status 원래 값 (응답에는 노출 안 함)
                error_stage=result.error_stage,
                latency_ms=round(latency_ms, 1),
                abstained=resp.abstained,
                n_evidence=len(resp.evidence),
                n_citations_dropped=dropped,
                n_retrieved=len(resp.retrieved_chunk_ids),
                n_llm_calls=len(result.llm_calls),
                total_tokens=resp.usage.total_tokens,
                usage_complete=usage_is_complete(result),
            )
            response = _json(resp)
        except Exception as e:  # noqa: BLE001 — Runner 에는 항상 200 + 형식으로 응답
            _log_event(
                event="invoke",
                request_id=request_id,
                status="server_error",
                error=type(e).__name__,
                usage_complete=result is None or usage_is_complete(result),
            )
            response = abstain_json(result.llm_calls if result is not None else None)
        return await archive_response(req, received_at, response)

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
    runner_archive = None
    archive_dir = os.environ.get("BRAG_RUNNER_ARCHIVE_DIR")
    if archive_dir:
        try:
            max_bytes = int(os.environ.get("BRAG_RUNNER_ARCHIVE_MAX_BYTES", DEFAULT_MAX_BYTES))
            runner_archive = RunnerArchive(Path(archive_dir), max_bytes=max_bytes)
        except (OSError, ValueError) as exc:
            _log_event(event="runner_archive_disabled", error=type(exc).__name__)
    app = create_app(cfg, runner_archive=runner_archive)
    uvicorn.run(
        app,
        host=a.host or cfg["api"]["host"],
        port=a.port or int(cfg["api"]["port"]),
        log_level="info",
    )


if __name__ == "__main__":
    main()
