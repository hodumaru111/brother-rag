"""질문 1개 -> PipelineResult. 러너(run.py)는 이 인터페이스만 안다.

- DummyPipeline : 외부 의존성 없이 하네스 흐름 점검용 (CI)
- RagPipeline   : 실제 구현. 검색은 역할 B, 생성은 역할 C가 채운다.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Protocol

from brag.generate.generator import generate_answer
from brag.generate.llm import MAX_ERROR_CHARS, LLMClient
from brag.generate.prompt import load_template
from brag.generate.store import ChunkStore
from brag.models import extract_models, in_scope_codes
from brag.retrieve.base import Retriever
from brag.runtime import Deadline
from brag.schemas import FINAL_STAGE_ORDER, Chunk, PipelineResult, RetrievalHit, Stage, Status


class Pipeline(Protocol):
    def answer(self, question: str, deadline: Deadline) -> PipelineResult: ...


class DummyPipeline:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        return PipelineResult(
            answer="[dummy] 하네스 점검용 응답",
            status=Status.INSUFFICIENT_EVIDENCE,
            detected_models=in_scope_codes(question),
        )


def final_stage(stages: list[str]) -> Stage:
    """설정한 검색 단계 중 마지막 단계 (FINAL_STAGE_ORDER 기준). 응답 retrieved_chunk_ids 의 출처."""
    configured = {Stage(s) for s in stages}
    for s in FINAL_STAGE_ORDER:
        if s in configured:
            return s
    raise ValueError(f"retrieval.stages 에 검색 단계가 없습니다: {stages}")


def manifest_pages(path: str | Path) -> dict[str, int]:
    """data/manifest.json -> {내부 document_id: PDF 총 페이지 수}."""
    docs = json.loads(Path(path).read_text(encoding="utf-8"))["documents"]
    return {d["document_id"]: int(d["pages"]) for d in docs}


class RagPipeline:
    """질문 -> 모델 판정 -> 검색(B) -> 본문 조회(ChunkStore) -> 근거 기반 생성(C).

    1. detected_models: 질문 속 대상 모델. 모델 언급이 있는데 대상 모델이 없으면 검색 전에 거부
    2. 검색: 검색기의 search_stages(단계별 결과) 또는 search(최종 hits) -> retrieval 에 단계별 기록.
       생성·응답에는 최종 단계(FINAL_STAGE_ORDER)만 쓴다 (_search 참고)
    3. 본문 조회: 상위 top_k_final 개. model_filter 가 켜져 있으면 질문 모델과 맞지 않는 청크는
       프롬프트에 넣지 않는다 (응답 evidence 는 설정과 무관하게 app/convert.py 에서 한 번 더 거른다)
    4. 생성: generate_answer (인용 검증·거부 포함)
    캐시를 켜면 같은 파이프라인에서 마지막으로 성공한 질문과 정확히 일치할 때 결과를 재사용한다.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        retriever: Retriever | None = None,
        store: ChunkStore | None = None,
        llm: LLMClient | None = None,
    ) -> None:
        self.cfg = cfg
        rcfg = cfg["retrieval"]
        self.stage = final_stage(rcfg["stages"])
        self.configured_stages = {Stage(s) for s in rcfg["stages"]}
        key = "top_n" if self.stage == Stage.RERANK else "top_k"  # configs: rerank 만 top_n
        try:
            self.search_top_k = int(rcfg[self.stage.value][key])
        except (KeyError, TypeError) as e:
            raise ValueError(f"configs retrieval.{self.stage.value}.{key} 가 필요합니다") from e
        if self.search_top_k < 1:
            raise ValueError(f"retrieval.{self.stage.value}.{key} 는 1 이상: {self.search_top_k}")
        self.model_filter = bool(rcfg.get("model_filter", True))
        self.top_k_final = int(cfg["top_k_final"])
        self.prompt_version = str(cfg["generation"]["prompt_version"])
        self.cache_enabled = cfg.get("optimization", {}).get("cache", {}).get("enabled", False)
        self._last_answer: tuple[bytes, PipelineResult] | None = None

        # 데이터·설정 오류는 서버를 켤 때 바로 드러나게 한다 (Runner 호출 중에 발견하지 않도록)
        load_template(self.prompt_version)  # 없는 프롬프트 버전이면 여기서 FileNotFoundError
        self.store = store if store is not None else ChunkStore.from_jsonl(cfg["data"]["chunks"])
        if len(self.store) == 0:  # 빈 청크 파일이면 모든 질문이 조용히 거부된다
            raise ValueError("청크가 0개입니다 (data.chunks 확인)")
        answerable = cfg["api"]["document_ids"]
        pages = manifest_pages(cfg["data"]["manifest"])
        self.store.check_documents({d: n for d, n in pages.items() if d in answerable})
        self.llm = llm if llm is not None else LLMClient(cfg)
        self.retriever = retriever  # 역할 B 구현 전에는 None -> answer 에서 retrieval_error

    def _search(self, question: str, models: list[str]) -> dict[Stage, list[RetrievalHit]]:
        """검색 1회 -> {단계: hits}. 요청마다 새 결과를 돌려받는다 (검색기 인스턴스 상태를 읽지 않음).

        - 검색기에 `search_stages(query, models, top_k) -> {Stage: list[RetrievalHit]}` 가 있으면
          단계별 결과(Vector·BM25·Hybrid·Rerank)를 그대로 retrieval 에 저장한다 (#32 B 협의).
          생성·응답에는 FINAL_STAGE_ORDER 상 마지막 단계만 쓴다.
        - 없으면 `search()` 의 최종 hits 를 설정의 최종 단계 이름으로 저장한다 (첫 Vector 연결용).
        - 설정(retrieval.stages)과 실제 결과가 다르면 오류 -> retrieval_error (B 요청):
          설정한 최종 단계가 결과에 없거나, 설정에 없는 단계가 결과에 있으면 실험 조건이 어긋난 것이다.
        """
        search_stages = getattr(self.retriever, "search_stages", None)
        if not callable(search_stages):
            return {self.stage: self.retriever.search(question, models, self.search_top_k)}
        stages = search_stages(question, models, self.search_top_k)
        retrieval = {Stage(stage): list(hits) for stage, hits in stages.items()}
        extra = set(retrieval) - self.configured_stages
        if extra:
            raise ValueError(f"설정에 없는 검색 단계 결과: {sorted(s.value for s in extra)}")
        if self.stage not in retrieval:
            raise ValueError(f"설정한 최종 단계 '{self.stage.value}' 결과가 없습니다")
        return retrieval

    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        if not self.cache_enabled:
            return self._answer_uncached(question, deadline)
        # 설정·청크·색인이 고정된 인스턴스에만 보관한다. 질문 원문은 보관하지 않는다.
        key = hashlib.sha256(question.encode("utf-8")).digest()
        cached = self._last_answer
        if cached is not None and cached[0] == key and not deadline.expired():
            return cached[1].model_copy(deep=True)

        result = self._answer_uncached(question, deadline)
        result.cache_hit = False
        if result.status == Status.ANSWERED and result.citations and not deadline.expired():
            saved = result.model_copy(deep=True, update={"cache_hit": True, "llm_calls": []})
            self._last_answer = (key, saved)
        return result

    def _answer_uncached(self, question: str, deadline: Deadline) -> PipelineResult:
        mentions = extract_models(question)
        models = [m.code for m in mentions if m.code]
        if mentions and not models:
            return PipelineResult(
                status=Status.INSUFFICIENT_EVIDENCE,
                error_stage="out_of_scope",
                error_message="질문의 모델이 대상 10개 모델이 아님",
            )

        if self.retriever is None:
            raise NotImplementedError("검색기 미연결 (역할 B)")
        try:
            retrieval = self._search(question, models if self.model_filter else [])
        except Exception as e:  # noqa: BLE001 - 검색 실패는 문항 단위 오류로 기록
            return PipelineResult(
                status=Status.RETRIEVAL_ERROR,
                detected_models=models,
                error_stage="retrieve",
                error_message=f"{type(e).__name__}: {e}"[:MAX_ERROR_CHARS],
            )
        hits = next((retrieval[s] for s in FINAL_STAGE_ORDER if s in retrieval), [])
        if deadline.expired():  # 검색이 시간을 다 쓰면 생성 단계 탓으로 기록되지 않게 여기서 끊는다
            return PipelineResult(
                status=Status.TIMEOUT,
                retrieval=retrieval,
                detected_models=models,
                error_stage="retrieve",
                error_message="검색 후 남은 시간 없음",
            )

        if hits and not any(h.chunk_id in self.store for h in hits):
            # 색인이 다른 청크 파일로 만들어진 경우. 정상 거부로 세면 데이터 불일치가 숨겨진다
            return PipelineResult(
                status=Status.RETRIEVAL_ERROR,
                retrieval=retrieval,
                detected_models=models,
                error_stage="store_mismatch",
                error_message=f"검색 결과 {len(hits)}개가 모두 청크 파일에 없음 (색인·청크 버전 확인)",
            )

        chunks: list[Chunk] = []
        seen: set[str] = set()
        for h in hits:
            c = self.store.get(h.chunk_id)
            if c is None or c.chunk_id in seen:
                continue  # 일부 청크만 없음(색인 일부 불일치), 또는 같은 청크 중복
            if self.model_filter and models and not set(models) & set(c.applicable_models):
                continue  # 다른 모델 청크 -> 근거로 쓰지 않음 (model_filter 실험에서 끄면 그대로 둔다)
            seen.add(c.chunk_id)
            chunks.append(c)
            if len(chunks) == self.top_k_final:
                break

        gen = generate_answer(question, chunks, models, deadline, self.llm, self.prompt_version)
        return PipelineResult(
            answer=gen.answer,
            status=gen.status,
            citations=gen.citations,
            retrieval=retrieval,
            llm_calls=gen.llm_calls,
            detected_models=models,
            error_stage=gen.error_stage,
            error_message=gen.error_message,
        )


def answer_with_timeout(
    pipeline: Pipeline, question: str, timeout_s: float
) -> tuple[PipelineResult, float]:
    """질문 1개를 시간 한도 안에서 실행. (결과, 지연 ms) 반환. 예외를 밖으로 던지지 않는다.

    평가 러너(run.py)와 API 서버(app/server.py)가 같은 규칙으로 실패·타임아웃을 기록한다.
    한도를 넘긴 작업 스레드는 강제 종료할 수 없어 백그라운드에서 끝날 때까지 남는다.
    """
    t0 = time.perf_counter()
    deadline = Deadline(timeout_s)
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(pipeline.answer, question, deadline)
    try:
        result = fut.result(timeout=timeout_s)
    except FutureTimeout:
        result = PipelineResult(
            status=Status.TIMEOUT, error_stage="runner", error_message=f">{timeout_s}s"
        )
    except NotImplementedError as e:
        result = PipelineResult(
            status=Status.RETRIEVAL_ERROR, error_stage="not_implemented", error_message=str(e)
        )
    except Exception as e:  # noqa: BLE001
        result = PipelineResult(
            status=Status.GENERATION_ERROR,
            error_stage="runner",
            error_message=f"{type(e).__name__}: {e}",
        )
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    latency_ms = (time.perf_counter() - t0) * 1000
    if latency_ms > timeout_s * 1000 and result.status != Status.TIMEOUT:
        result.status = Status.TIMEOUT
    return result, latency_ms


def build_retriever(cfg: dict[str, Any]) -> Retriever | None:
    """configs retrieval.factory("모듈:함수")의 함수로 검색기를 만든다. 비어 있으면 None.

    서버·평가 러너가 파이프라인을 만들 때 한 번만 부른다 (색인 로드는 여기서). 경로가 틀렸거나
    생성이 실패하면 예외를 그대로 올려 시작 단계에서 멈춘다 — Runner 호출 중에 발견하지 않도록.
    """
    spec = (cfg.get("retrieval") or {}).get("factory")
    if not spec:
        return None
    module_name, sep, func_name = str(spec).partition(":")
    if not sep or not module_name or not func_name:
        raise ValueError(f"retrieval.factory 는 '모듈:함수' 형식이어야 합니다: {spec!r}")
    factory = getattr(importlib.import_module(module_name), func_name, None)
    if not callable(factory):
        raise ValueError(f"retrieval.factory 함수를 찾을 수 없습니다: {spec!r}")
    retriever = factory(cfg)
    if not (
        callable(getattr(retriever, "search", None))
        or callable(getattr(retriever, "search_stages", None))
    ):
        raise ValueError(f"{spec!r} 가 돌려준 객체에 search/search_stages 가 없습니다")
    return retriever


def build_pipeline(cfg: dict[str, Any]) -> Pipeline:
    name = cfg["pipeline"]["name"]
    if name == "dummy":
        return DummyPipeline(cfg)  # 검색기·청크·LLM 없이 하네스 점검 (retrieval.factory 무시)
    if name == "rag":
        # 청크·manifest·프롬프트·LLM 설정을 먼저 검사한 뒤 (빠름) 검색기를 만든다 (색인 로드 등 느림)
        pipe = RagPipeline(cfg)
        pipe.retriever = build_retriever(cfg)
        return pipe
    raise ValueError(f"unknown pipeline: {name}")
