"""질문 1개 -> PipelineResult. 러너(run.py)는 이 인터페이스만 안다.

- DummyPipeline : 외부 의존성 없이 하네스 흐름 점검용 (CI)
- RagPipeline   : 실제 구현. 검색은 역할 B, 생성은 역할 C가 채운다.
"""

from __future__ import annotations

import importlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Protocol

from brag.completeness import CompletenessConfig
from brag.completeness.relation import append_conditions
from brag.completeness.relation import check as gc_check
from brag.completeness.selective import accept_verified, risk_signals, should_verify
from brag.completeness.spec import analyze_question, render_checklist
from brag.generate import llm_steps
from brag.generate.generator import generate_answer
from brag.generate.llm import MAX_ERROR_CHARS, LLMClient
from brag.generate.prompt import load_template
from brag.generate.select import select_lines, simple_tokenize
from brag.generate.store import ChunkStore
from brag.generate.units import UnitIndex
from brag.models import extract_models, in_scope_codes
from brag.reason.constraints import constraint_block
from brag.reason.dedupe import dedupe_overlap
from brag.reason.footnote import footnote_notes
from brag.reason.hook import Reasoner
from brag.reason.select import Selector, row_text_limit
from brag.retrieve.base import Retriever
from brag.retrieve.cross_rerank import ensure_models, expand_neighbors, next_subchunks
from brag.retrieve.llm_rerank import LLMReranker, RerankError
from brag.runtime import Deadline, DeadlineExceeded, bind_deadline, current_deadline
from brag.schemas import (
    FINAL_STAGE_ORDER,
    Chunk,
    LLMCall,
    PipelineResult,
    RetrievalHit,
    Stage,
    Status,
)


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


def order_first_last(chunks: list[Chunk]) -> list[Chunk]:
    """1등 근거는 맨 앞, 2등 근거는 맨 뒤에 둔다 (긴 입력 중간의 근거를 덜 쓰는 경향 대응). 3개 미만이면 그대로."""
    if len(chunks) < 3:
        return list(chunks)
    return [chunks[0], *chunks[2:], chunks[1]]


def _replace_keeping_docs(chunks: list[Chunk], added: list[Chunk], limit: int) -> list[Chunk]:
    """보강 근거(added)를 넣고 limit 개로 맞춘다. 빼는 근거는 순위가 낮은 것부터, 같은 문서 근거가 2개 이상
    남는 문서의 것만 뺀다. 문서별 보강의 목적(문서 다양성)이 하나뿐인 다른 문서 근거를 밀어내지 않게 한다.
    뺄 근거가 모자라면 기존처럼 순위가 가장 낮은 근거부터 뺀다.
    """
    kept = list(chunks)
    over = len(kept) + len(added) - limit
    for i in range(len(kept) - 1, -1, -1):
        if over <= 0:
            break
        doc = kept[i].document_id
        if sum(c.document_id == doc for c in kept) >= 2:
            del kept[i]
            over -= 1
    if over > 0:
        kept = kept[: max(len(kept) - over, 0)]
    return kept + added


def find_tokenizer(retriever: Any) -> Any | None:
    """검색기 안의 BM25 토큰화 함수(Kiwi)를 찾는다. 없으면 None (context_select 는 대체 토큰화를 쓴다).

    Kiwi 를 새로 만들지 않고 검색 단계 인스턴스를 재사용한다 (1GB VM 메모리). B 의 BM25Retriever 비공개
    메서드(_tokenize)를 쓰므로, 이름이 바뀌면 대체 토큰화(simple_tokenize)로 넘어간다.
    """
    todo, seen = [retriever], set()
    while todo:
        obj = todo.pop(0)
        if obj is None or id(obj) in seen:
            continue
        seen.add(id(obj))
        fn = getattr(obj, "_tokenize", None)
        if callable(fn) and hasattr(obj, "kiwi"):
            return fn
        todo += [getattr(obj, n, None) for n in ("bm25", "hybrid", "base", "retriever")]
    return None


def find_vector_index(retriever: Any) -> Any | None:
    """검색기 안의 벡터 검색기(chunks·vectors·search 를 가진 객체)를 찾는다. 없으면 None.

    B 의 검색기 구성(벡터 단독, Hybrid, Hybrid 를 감싼 규칙 재정렬)을 고치지 않고 doc_coverage 에서 쓴다.
    """
    seen: list[Any] = []
    todo = [retriever]
    while todo:
        obj = todo.pop(0)
        if obj is None or any(obj is s for s in seen):
            continue
        seen.append(obj)
        if all(hasattr(obj, a) for a in ("chunks", "vectors", "search")):
            return obj
        todo += [getattr(obj, name, None) for name in ("vector", "hybrid", "base", "retriever")]
    return None


class RagPipeline:
    """질문 -> 모델 판정 -> 검색(B) -> 본문 조회(ChunkStore) -> 근거 기반 생성(C).

    1. detected_models: 질문 속 대상 모델. 모델 언급이 있는데 대상 모델이 없으면 검색 전에 거부
    2. 검색: 검색기의 search_stages(단계별 결과) 또는 search(최종 hits) -> retrieval 에 단계별 기록.
       생성·응답에는 최종 단계(FINAL_STAGE_ORDER)만 쓴다 (_search 참고)
    3. 본문 조회: 상위 top_k_final 개. model_filter 가 켜져 있으면 질문 모델과 맞지 않는 청크는
       프롬프트에 넣지 않는다 (응답 evidence 는 설정과 무관하게 app/convert.py 에서 한 번 더 거른다)
    4. 생성: generate_answer (인용 검증·거부 포함)
    리라이트·캐시(B)는 설정이 켜질 때 붙인다. 지금은 rewritten_query·cache_hit 을 기록하지 않는다.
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
        # 질문 임베딩 호출 1회 상한(runtime.embed_call_timeout_s, 기본 15초 = vector.EMBED_CALL_TIMEOUT_S). 실측 근거 없는 값이라 설정으로 분리
        ect = (cfg.get("runtime") or {}).get("embed_call_timeout_s")
        self.embed_call_timeout_s: float | None = float(ect) if ect else None

        # 데이터·설정 오류는 서버를 켤 때 바로 드러나게 한다 (Runner 호출 중에 발견하지 않도록)
        load_template(self.prompt_version)  # 없는 프롬프트 버전이면 여기서 FileNotFoundError
        self.store = store if store is not None else ChunkStore.from_jsonl(cfg["data"]["chunks"])
        if len(self.store) == 0:  # 빈 청크 파일이면 모든 질문이 조용히 거부된다
            raise ValueError("청크가 0개입니다 (data.chunks 확인)")
        answerable = cfg["api"]["document_ids"]
        pages = manifest_pages(cfg["data"]["manifest"])
        self.store.check_documents({d: n for d, n in pages.items() if d in answerable})
        self.llm = llm if llm is not None else LLMClient(cfg)
        # 역할 B 구현 전에는 None -> answer 에서 retrieval_error. build_pipeline 은 생성 뒤에 연결한다
        self._retriever = retriever
        self._tokenizer: Any | None = None  # context_select 용 BM25 토큰화 (retriever 연결 때 찾음)

        # 추가 LLM 단계 (optimization.*, 기본 꺼짐). 프롬프트 파일이 없으면 시작할 때 실패한다
        opt = cfg.get("optimization") or {}
        rw = opt.get("rewrite") or {}
        self.rewrite = rw if rw.get("enabled") and rw.get("method") == "llm" else None
        lr = opt.get("llm_rerank") or {}
        self.llm_rerank = lr if lr.get("enabled") else None
        # LLM 리랭킹은 B 의 LLMReranker(#74)를 쓴다. 후보 수·발췌 길이·최소 남은 시간이 맞지 않으면 시작할 때 실패
        self.reranker = (
            LLMReranker(
                candidate_k=int(lr.get("candidates", 20)),
                top_n=self.top_k_final,
                snippet_chars=int(lr.get("max_chars", 1500)),
                min_remaining_s=float(lr.get("min_remaining_s", 15)),
            )
            if self.llm_rerank
            else None
        )
        # 로컬 cross-encoder 재정렬 (optimization.local_rerank): LLM 호출 없이 후보 candidates 개를 다시 줄 세운다.
        # LLM 리랭킹과 함께 켜지 않는다 (둘 다 최종 근거를 고르는 단계)
        lc = opt.get("local_rerank") or {}
        self.local_reranker = None
        if lc.get("enabled"):
            if self.llm_rerank:
                raise ValueError("optimization.local_rerank 와 llm_rerank 는 함께 켤 수 없습니다")
            # 모듈 속성으로 찾는다 (테스트에서 가짜 재정렬기로 바꿈)
            from brag.retrieve import cross_rerank

            self.local_reranker = cross_rerank.CrossEncoderReranker(
                str(lc["model"]),
                candidate_k=int(lc.get("candidates", 20)),
                max_chars=int(lc.get("max_chars", 1200)),
                batch_size=int(lc.get("batch_size", 8)),
                device=str(lc.get("device", "cpu")),
                max_length=int(lc.get("max_length", 512)),
                search_weight=float(lc.get("search_weight", 0.0)),
                cache_dir=lc.get("cache_dir"),
                quantize=lc.get("quantize"),
            )
            # 질문 모델이 2개 이상이면 모델마다 본문에 그 모델 이름이 나오는 근거를 per_model 개 남긴다 (0=끔)
            self.local_per_model = int(lc.get("per_model", 0))
            # 같은 쪽 이웃 조각 넣기 (small-to-big): 질문당 최대 neighbors 개 (0=끔)
            self.local_neighbors = int(lc.get("neighbors", 0))
            # 하위 검색어마다 그 검색 최상위 근거 1개를 근거에 보장 (근거 수 밖, 최대 per_query 개, 0=끔)
            self.local_per_query = int(lc.get("per_query", 0))
            if self.local_per_query < 0:
                raise ValueError("optimization.local_rerank.per_query 는 0 이상이어야 합니다")
            # 뽑힌 조각의 같은 쪽 다음 조각 보장: 질문당 최대 next_chunks 개 (0=끔, 쪽당 1개만 뽑혀도 작동)
            self.local_next = int(lc.get("next_chunks", 0))
            if self.local_next < 0:
                raise ValueError("optimization.local_rerank.next_chunks 는 0 이상이어야 합니다")
            if self.local_per_model < 0 or self.local_neighbors < 0:
                raise ValueError(
                    "optimization.local_rerank.per_model·neighbors 는 0 이상이어야 합니다"
                )
        # 문서별 후보 보장 (optimization.doc_coverage): 질문 모델에 맞는 문서마다 벡터 상위 per_doc 개를
        # LLM 리랭킹 후보에 넣는다. 빠른 설정 가이드처럼 쪽수가 적은 문서가 큰 설명서에 밀려 후보에서
        # 빠지지 않게 하려는 것이다. 질문 의도·문구로 분기하지 않고 모든 질문·문서에 같은 규칙을 쓴다.
        dc = opt.get("doc_coverage") or {}
        self.doc_coverage = int(dc.get("per_doc", 2)) if dc.get("enabled") else 0
        self.coverage_index = None
        # into_context: LLM 리랭킹 없이 생성 근거(top_k_final)에 직접 넣는다. 근거 수는 늘리지 않고 순위가
        # 가장 낮은 근거 자리와 바꾼다 (저비용 구성, #98). 관련 없는 쪽은 생성 단계가 인용하지 않아야 한다
        self.coverage_into_context = bool(dc.get("into_context"))
        if dc.get("enabled"):
            if self.doc_coverage < 1:
                raise ValueError("optimization.doc_coverage.per_doc 는 1 이상이어야 합니다")
            if (
                self.reranker is None
                and self.local_reranker is None
                and not self.coverage_into_context
            ):
                raise ValueError(
                    "optimization.doc_coverage 는 llm_rerank 가 켜져 있거나 into_context 일 때만 쓸 수 있습니다"
                )
        # 검색 전용 맥락 줄 빼기 (optimization.context_strip_prefix): 색인할 때 조각 본문 첫 줄에 붙인 맥락 문장
        # (예: "⟦맥락⟧ ...", Contextual Retrieval)은 검색에만 쓰고 답변 생성 입력에서는 뺀다 (평가 토큰 증가 없음)
        self.context_strip_prefix = str(opt.get("context_strip_prefix") or "")
        # 임베딩 기반 줄 묶음 선택 (optimization.unit_select): 후보 조각 candidates 개를 모은 뒤, 질문과 의미가 가까운
        # 줄 묶음만 max_chars 안에서 고른다. 묶음 벡터 파일은 색인할 때 만든다 (없으면 시작 실패)
        us = opt.get("unit_select") or {}
        self.unit_select = (
            (UnitIndex(us["path"]), int(us.get("candidates", 14)), int(us.get("max_chars", 2400)))
            if us.get("enabled")
            else None
        )
        # 사양 행 보충 칸 (optimization.extra_rows): chunk_type=table_row 청크(모델·항목·값 행)는 근거 자리를
        # 차지하지 않게 따로 모으고, 생성 근거 뒤에 max_chunks 개까지 질문 관련 행만 max_chars 안에서 덧붙인다
        er = opt.get("extra_rows") or {}
        self.extra_rows = (
            (int(er.get("max_chunks", 1)), int(er.get("max_chars", 200)))
            if er.get("enabled")
            else None
        )
        # 줄 단위 추출 선택 (optimization.context_select): 근거 쪽마다 질문 관련 줄만 max_chars 안에서 넣는다
        cs = opt.get("context_select") or {}
        self.context_select = (
            {
                "max_chars": int(cs.get("max_chars", 600)),
                "window": int(cs.get("window", 1)),
                "head_lines": int(cs.get("head_lines", 2)),
                # 순위별 글자 예산 (앞 근거일수록 크게). 비우면 모든 근거에 max_chars
                "by_rank": [int(n) for n in (cs.get("max_chars_by_rank") or [])],
            }
            if cs.get("enabled")
            else None
        )
        if self.context_select and self.context_select["max_chars"] < 1:
            raise ValueError("optimization.context_select.max_chars 는 1 이상이어야 합니다")
        # 질문별 근거 수 (optimization.adaptive_k): 하위 검색어 수 x per_query 를 [min, max] 로 (Adaptive-RAG 방식).
        # LLM 리랭킹이 없는 구성용 (리랭커는 top_k_final 개를 고른 뒤 이 값으로 자른다)
        ak = opt.get("adaptive_k") or {}
        self.adaptive_k = (
            (
                int(ak.get("per_query", 2)),
                int(ak.get("min", 2)),
                int(ak.get("max", self.top_k_final)),
            )
            if ak.get("enabled")
            else None
        )
        if self.adaptive_k and not 1 <= self.adaptive_k[1] <= self.adaptive_k[2]:
            raise ValueError("optimization.adaptive_k 는 1 <= min <= max 여야 합니다")
        vf = opt.get("verify") or {}
        self.verify_prompt = str(vf.get("prompt", "verify_v1")) if vf.get("enabled") else None
        cr = opt.get("citation_repair") or {}
        self.repair_prompt = str(cr.get("prompt", "cite_repair_v1")) if cr.get("enabled") else None
        self.repair_min_remaining_s = float(cr.get("min_remaining_s", 8))
        # 결정론 추론(optimization.reasoning, 기본 꺼짐): 구조화 사실로 코드 판단 → 생성 질문에 판단 블록 + 근거 청크 보충
        rs = opt.get("reasoning") or {}
        self.reasoner = Reasoner(rs) if rs.get("enabled") else None
        # 각주 덧붙임(optimization.footnote_attach, 기본 꺼짐): 답변에 쓴 값의 측정 기준 각주를 인용 청크 원문 그대로 덧붙임
        self.footnote_attach = bool((opt.get("footnote_attach") or {}).get("enabled"))
        # 겹친 줄 제거(optimization.dedupe_overlap, 기본 꺼짐): 같은 쪽 조각 청크의 반복 줄을 생성 입력에서 지운다(정보 손실 없음)
        self.dedupe_overlap = bool((opt.get("dedupe_overlap") or {}).get("enabled"))
        # 예외·금지·제한 조건 강조(optimization.constraint_hint, 기본 꺼짐): 컨텍스트의 예외 문장을 일반 값보다 우선하는 조건으로 생성 질문 뒤에 덧붙인다
        self.constraint_hint = bool((opt.get("constraint_hint") or {}).get("enabled"))
        # 요구사항 단위 근거 선택(optimization.selector, 기본 꺼짐): coverage / dynamic_k / rows_quota 를 각각 독립 옵션으로 켠다
        sl = opt.get("selector") or {}
        # rows_quota 가 켜지면 순위 상위 사양 행을 n_rows 개로 자르기 전에 더 넓은 풀(n_rows × 3)에서 요구사항·질문 관련도로 고른다
        self.rows_pool_factor = 3 if sl.get("rows_quota") else 1
        self.selector = (
            Selector(sl)
            if (
                sl.get("coverage")
                or sl.get("dynamic_k")
                or sl.get("rows_quota")
                or sl.get("term_coverage")
            )
            else None
        )
        # 부분 답변 유지(generation.keep_partial_answer, 기본 꺼짐): 확인된 서술 뒤 '못 찾음'이 붙은 답을 거부로 바꾸지 않는다
        self.keep_partial_answer = bool(cfg["generation"].get("keep_partial_answer", False))
        # 근거 순서(optimization.context_order, 기본 그대로): first_last = 1등 근거 맨 앞·2등 근거 맨 뒤 (Lost in the Middle)
        self.context_order = str(opt.get("context_order") or "")
        if self.context_order not in ("", "first_last"):
            raise ValueError("optimization.context_order 는 first_last 만 지원합니다")
        # 생성 완결성 후보(optimization.generation_completeness, 기본 모두 꺼짐): F1 점검표 / F2 관계 점검 / F3 선택 검증을 각각 독립 플래그로
        self.gc = CompletenessConfig.from_opt(opt)
        if self.gc.selective_verify:
            load_template(self.gc.verify_prompt)  # 없는 프롬프트면 시작할 때 실패
        for step, name in (
            (self.rewrite, "rewrite_v1"),
            (self.verify_prompt and {"prompt": self.verify_prompt}, "verify_v1"),
            (self.repair_prompt and {"prompt": self.repair_prompt}, "cite_repair_v1"),
        ):
            if step:
                load_template(str(step.get("prompt", name)))
        if retriever is not None:
            self.retriever = (
                retriever  # doc_coverage 면 여기서 벡터 검색기를 찾는다 (없으면 시작 실패)
            )

    @property
    def retriever(self) -> Retriever | None:
        return self._retriever

    @retriever.setter
    def retriever(self, retriever: Retriever | None) -> None:
        """검색기를 연결한다. doc_coverage 가 켜져 있으면 그 안의 벡터 검색기를 찾고, 없으면 시작 실패."""
        self._retriever = retriever
        self._tokenizer = find_tokenizer(retriever) if retriever is not None else None
        if self.unit_select and retriever is not None and find_vector_index(retriever) is None:
            raise ValueError(
                "optimization.unit_select 에 쓸 벡터 검색기(질문 임베딩)를 찾지 못했습니다"
            )
        if self.doc_coverage and retriever is not None:
            index = find_vector_index(retriever)
            if index is None:
                raise ValueError("optimization.doc_coverage 에 쓸 벡터 검색기를 찾지 못했습니다")
            self.coverage_index = index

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

    def _search_queries(
        self, queries: list[str], models: list[str], tr: dict[str, Any] | None = None
    ) -> dict[Stage, list[RetrievalHit]]:
        """원 질문과 하위 검색어로 각각 검색해 최종 단계 후보를 순위대로 번갈아 합친다.

        - 다른 단계(vector·bm25·hybrid)는 원 질문 결과를 그대로 둔다. 하위 검색어 검색이 실패하면 건너뛴다.
        - rewrite.vector_extra > 0 이면 검색어마다 벡터 단계 상위 N개도 후보에 넣는다. 질문 표현이 설명서
          사양표 표현과 달라 BM25 가 놓치고 결합 점수에서 밀린 쪽을 LLM 리랭킹이 고를 수 있게 한다.
        - 합친 최종 hits 는 rewrite.max_hits(기본 20)개까지, 순위를 1부터 다시 매긴다.
        """
        retrieval = self._search(queries[0], models)
        extra = int(self.rewrite.get("vector_extra", 0)) if self.rewrite else 0
        if len(queries) == 1 and not extra:
            return retrieval
        results = [retrieval]
        for q in queries[1:]:
            dl = current_deadline()
            if dl is not None and dl.expired():
                break  # 한도를 넘겼으면 남은 하위 검색을 하지 않는다
            try:
                results.append(self._search(q, models))
            except Exception:  # noqa: BLE001 - 하위 검색어 실패는 원 질문 결과로 대신한다
                continue
        lists = [r[self.stage] for r in results]
        if tr is not None:  # 하위 검색어별 최종 단계 순위 (근거 보장용, chunk_id 만)
            tr["subquery_ranked"] = [[h.chunk_id for h in x[:20]] for x in lists[1:]]
        if extra:
            lists += [r[Stage.VECTOR][:extra] for r in results if Stage.VECTOR in r]
        cap = int(self.rewrite.get("max_hits", 20))
        merged: list[RetrievalHit] = []
        seen: set[str] = set()
        for i in range(max(len(x) for x in lists)):
            for hits in lists:
                if i < len(hits) and hits[i].chunk_id not in seen and len(merged) < cap:
                    seen.add(hits[i].chunk_id)
                    merged.append(hits[i].model_copy(update={"rank": len(merged) + 1}))
        retrieval[self.stage] = merged
        return retrieval

    def _coverage_hits(
        self, question: str, models: list[str], present: set[str]
    ) -> list[RetrievalHit]:
        """문서마다 벡터 상위 per_doc 개 중 아직 후보에 없는 hits (검색 순위순).

        청크 파일에 있는 응답 가능 문서의 청크만 쓴다. 질문 모델 필터는 벡터 검색기와 같은 규칙.
        """
        index = self.coverage_index
        assert index is not None
        ranked = index.search(question, models, len(index.chunks))
        taken: dict[str, int] = {}
        out: list[RetrievalHit] = []
        for h in ranked:
            if h.chunk_id not in self.store:
                continue
            n = taken.get(h.document_id, 0)
            if n >= self.doc_coverage:
                continue
            taken[h.document_id] = n + 1
            if h.chunk_id not in present:
                out.append(h)
        return out

    def _llm_rerank(
        self, question: str, hits: list[RetrievalHit], chunks: list[Chunk], deadline: Deadline
    ) -> tuple[list[Chunk], list[LLMCall], bool]:
        """모델 필터를 거친 후보(chunks, 검색 순서)를 B 의 LLMReranker 로 재정렬한다.

        (재정렬한 청크 최대 top_k_final 개, 모든 LLM 시도 기록, 성공 여부). 호출 실패·형식 오류·
        시간 부족이면 RerankError 의 호출 기록을 남기고 원래 순서를 쓴다 (질문 단위 오류를 만들지 않음).
        """
        assert self.reranker is not None
        by_hit = {h.chunk_id: h for h in hits}
        candidates = [by_hit[c.chunk_id] for c in chunks]
        try:
            ranked, calls = self.reranker.rerank(question, candidates, chunks, deadline, self.llm)
        except RerankError as e:
            return chunks, e.calls, False
        by_chunk = {c.chunk_id: c for c in chunks}
        return [by_chunk[h.chunk_id] for h in ranked], calls, True

    def _completeness(
        self,
        question: str,
        gen_question: str,
        models: list[str],
        queries: list[str],
        tr: dict[str, Any],
    ):
        """F1 점검표를 질문 뒤에 붙이고, F2·F3 가 초안마다 부를 gate 를 만든다. 전부 결정론(LLM 호출 없음, F3 검증 호출은 generate_answer 가 한다).

        (생성 질문, gate 또는 None, F2 finding 목록(attach 용 — gate 가 채운다)). 질문 문자열·모델·하위 검색어·기존 요구사항만 쓴다.
        """
        reqs = self.selector.requirements(question, models, queries[1:])[0] if self.selector else []
        spec = analyze_question(question, models, reqs)
        gc: dict[str, Any] = {
            "needs_checklist": spec.needs_checklist,
            "compound": spec.compound,
            "flags": [
                k
                for k in ("multi_model", "multi_item", "comparison", "confirmation", "negative_set")
                if getattr(spec, k)
            ],
            "items": list(spec.items),
        }
        if self.gc.requirement_aware:
            block = render_checklist(spec)
            if block:
                gen_question += "\n\n" + block
            gc["checklist_chars"] = len(block)
        tr["gc"] = gc
        findings: list = []
        if not (self.gc.relation_check or self.gc.selective_verify):
            return gen_question, None, findings

        def gate(text: str, ctx: list[Chunk]) -> dict[str, Any]:
            found = gc_check(
                spec,
                text,
                ctx,
                question,
                [q.status for q in Selector.assess(reqs, {c.chunk_id for c in ctx})],
            )
            findings[:] = found
            sig = (
                risk_signals(spec, found, text, self.gc.signals) if self.gc.selective_verify else []
            )
            return {
                "findings": [
                    {
                        "code": f.code,
                        "detail": f.detail,
                        **({"sentence": f.sentence} if f.sentence else {}),
                    }
                    for f in found
                ],
                "signals": sig,
                "verify": self.gc.selective_verify and should_verify(sig, self.gc.compound_always),
            }

        return gen_question, gate, findings

    def answer(
        self, question: str, deadline: Deadline, trace: dict[str, Any] | None = None
    ) -> PipelineResult:
        """trace 에 dict 를 넘기면 추가 LLM 단계의 후보·선택 과정을 chunk_id·순위로만 채운다 (실험 진단용).

        스키마(PipelineResult)를 바꾸지 않고 run.py 가 별도 파일(trace.jsonl)로 남긴다. 서버는 넘기지 않는다.
        """
        # 요청 단위 호출 정책(runtime.*)을 Deadline 에 실어 임베딩 같은 하위 모듈이 같은 설정을 쓰게 한다
        deadline.retry_min_remaining_s = self.llm.retry_min_remaining_s
        deadline.max_retries = self.llm.max_retries
        deadline.embed_call_timeout_s = self.embed_call_timeout_s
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
        tr: dict[str, Any] = trace if trace is not None else {}
        # 생성 전 LLM 단계(분해·리랭킹) 호출. 모든 반환에 남긴다 (usage 합산)
        pre_calls: list[LLMCall] = []
        deadline.begin("rewrite")  # 단계별 소요 기록(진단) — 한도 판단과 무관
        queries = [question]
        skip_rewrite = bool(self.rewrite) and llm_steps.can_skip_decomposition(
            question, self.rewrite.get("skip_simple") if self.rewrite else None
        )
        if skip_rewrite:
            tr["rewrite_skipped_simple"] = True
        if self.rewrite and not skip_rewrite and not deadline.expired():
            queries, calls, dropped = llm_steps.decompose(
                question,
                self.llm,
                deadline,
                prompt=str(self.rewrite.get("prompt", "rewrite_v1")),
                max_queries=int(self.rewrite.get("max_queries", 3)),
            )
            pre_calls += calls
            tr["subqueries_dropped"] = dropped  # 원질문에 없는 모델·숫자를 넣어 버린 하위 검색어 수
        rewritten = " | ".join(queries[1:]) or None
        k_final = self.top_k_final
        if self.adaptive_k:
            per, lo, hi = self.adaptive_k
            k_final = max(lo, min(hi, per * max(1, len(queries) - 1)))
            tr["k_final"] = k_final
        deadline.begin("retrieval")
        try:
            retrieval = self._search_queries(
                queries,
                models if self.model_filter else [],
                tr
                if getattr(self, "local_per_query", 0)
                else None,  # 하위 검색어 근거 보장을 켰을 때만 기록
            )
        except DeadlineExceeded as e:  # 한도 초과는 검색 실패가 아니라 시간 초과로 기록
            return PipelineResult(
                status=Status.TIMEOUT,
                llm_calls=pre_calls,
                rewritten_query=rewritten,
                detected_models=models,
                error_stage="retrieve",
                error_message=str(e)[:MAX_ERROR_CHARS],
            )
        except Exception as e:  # noqa: BLE001 - 검색 실패는 문항 단위 오류로 기록
            return PipelineResult(
                status=Status.RETRIEVAL_ERROR,
                llm_calls=pre_calls,
                rewritten_query=rewritten,
                detected_models=models,
                error_stage="retrieve",
                error_message=f"{type(e).__name__}: {e}"[:MAX_ERROR_CHARS],
            )
        hits = next((retrieval[s] for s in FINAL_STAGE_ORDER if s in retrieval), [])
        if deadline.expired():  # 검색이 시간을 다 쓰면 생성 단계 탓으로 기록되지 않게 여기서 끊는다
            return PipelineResult(
                status=Status.TIMEOUT,
                retrieval=retrieval,
                llm_calls=pre_calls,
                rewritten_query=rewritten,
                detected_models=models,
                error_stage="retrieve",
                error_message="검색 후 남은 시간 없음",
            )

        if hits and not any(h.chunk_id in self.store for h in hits):
            # 색인이 다른 청크 파일로 만들어진 경우. 정상 거부로 세면 데이터 불일치가 숨겨진다
            return PipelineResult(
                status=Status.RETRIEVAL_ERROR,
                retrieval=retrieval,
                llm_calls=pre_calls,
                rewritten_query=rewritten,
                detected_models=models,
                error_stage="store_mismatch",
                error_message=f"검색 결과 {len(hits)}개가 모두 청크 파일에 없음 (색인·청크 버전 확인)",
            )

        # 보강·재정렬 전 순수 검색 순위 (chunk_id 만, 로컬 trace 전용). 응답 retrieved_chunk_ids 는 생성 근거
        # 순서로 재정렬될 수 있어, 검색 단계 Hit@5 는 이 값으로 따로 계산한다 (#110 B 요청)
        tr["search_ranked"] = [h.chunk_id for h in sorted(hits, key=lambda h: h.rank)][:20]

        # LLM 리랭킹이 켜져 있으면 후보를 candidates 개까지 모은 뒤 LLM 이 top_k_final 개를 고른다
        limit = int(self.llm_rerank.get("candidates", 20)) if self.llm_rerank else k_final
        if self.local_reranker is not None:
            limit = max(self.local_reranker.candidate_k, k_final)
        if self.unit_select and not self.llm_rerank:
            limit = self.unit_select[1]  # 줄 묶음 선택은 더 많은 후보 조각에서 고른다
        deadline.begin("assemble")
        chunks: list[Chunk] = []
        rows_found: list[Chunk] = []
        seen: set[str] = set()
        for h in hits:
            c = self.store.get(h.chunk_id)
            if c is None or c.chunk_id in seen:
                continue  # 일부 청크만 없음(색인 일부 불일치), 또는 같은 청크 중복
            if self.model_filter and models and not set(models) & set(c.applicable_models):
                continue  # 다른 모델 청크 -> 근거로 쓰지 않음 (model_filter 실험에서 끄면 그대로 둔다)
            seen.add(c.chunk_id)
            if self.extra_rows and c.chunk_type == "table_row":
                rows_found.append(c)  # 사양 행은 근거 자리 밖 보충 칸으로
                continue
            if len(chunks) < limit:
                chunks.append(c)
            if len(chunks) == limit and (
                not self.extra_rows
                or len(rows_found) >= self.extra_rows[0] * getattr(self, "rows_pool_factor", 1)
            ):
                break
        deadline.begin("rerank")
        if self.coverage_index is not None and not deadline.expired():
            try:
                extra = self._coverage_hits(
                    question, models if self.model_filter else [], {c.chunk_id for c in chunks}
                )
            except Exception:  # noqa: BLE001 - 보강 검색 실패는 보강 없이 진행 (질문 단위 오류로 만들지 않음)
                extra = []
            if self.extra_rows:  # 사양 행은 문서별 보강 근거로도 쓰지 않는다 (보충 칸 전용)
                extra = [
                    h
                    for h in extra
                    if getattr(self.store.get(h.chunk_id), "chunk_type", "") != "table_row"
                ]
            extra = extra[:limit]
            # 보강 후보는 LLM 리랭킹이 골라야만 생성에 들어간다. 후보가 top_k_final 이하라 리랭킹을 건너뛰면
            # 검증 없이 근거로 들어가므로 보강하지 않는다
            if (
                not self.coverage_into_context
                and len(chunks[: max(limit - len(extra), 0)]) + len(extra) <= k_final
            ):
                extra = []
            if extra:
                # 후보 상한(candidates)은 지키고, 검색 순위가 가장 낮은 후보 자리에 넣는다
                added = [self.store.get(h.chunk_id) for h in extra]
                if self.coverage_into_context:
                    chunks = _replace_keeping_docs(chunks, added, limit)
                else:
                    chunks = chunks[: max(limit - len(extra), 0)] + added
                # 최종 단계 hits 에도 덧붙인다: 리랭커가 hit 을 찾고, 인용이 '검색된 근거' 검증을 통과하게
                final = retrieval[self.stage]
                retrieval[self.stage] = final + [
                    h.model_copy(update={"rank": len(final) + n}) for n, h in enumerate(extra, 1)
                ]
                hits = retrieval[self.stage]
            tr["coverage_added"] = [h.chunk_id for h in extra]
        tr["candidates"] = [c.chunk_id for c in chunks]  # 모델 필터 뒤 후보 (합친 최종 hits 순서)
        if self.reranker and len(chunks) > k_final and not deadline.expired():
            chunks, calls, ok = self._llm_rerank(question, hits, chunks, deadline)
            pre_calls += calls
            tr["llm_rerank_ok"] = ok  # False 면 출력 형식 오류·실패·시간 부족으로 원래 순위를 썼다
            # LLM 이 고른 근거를 최종 hits 맨 앞으로: 응답 retrieved_chunk_ids(최대 20)에 근거가 항상 들어가고,
            # evidence 보강(api.evidence_fill)도 LLM 이 고른 순서를 따른다
            picked = [c.chunk_id for c in chunks[:k_final]]
            final = retrieval[self.stage]
            by_id = {h.chunk_id: h for h in final}
            rest = [h for h in final if h.chunk_id not in set(picked)]
            order = [by_id[i] for i in picked if i in by_id] + rest
            retrieval[self.stage] = [
                h.model_copy(update={"rank": n}) for n, h in enumerate(order, 1)
            ]
        if self.local_reranker is not None and len(chunks) > k_final and not deadline.expired():
            try:
                chunks = self.local_reranker.rerank(question, chunks)
                tr["local_rerank_ok"] = True
            except Exception:  # noqa: BLE001 - 재정렬 실패는 검색 순위 그대로 진행
                tr["local_rerank_ok"] = False
            if self.local_per_model:
                before = {c.chunk_id for c in chunks[:k_final]}
                chunks = ensure_models(chunks, models, k_final, self.local_per_model)
                tr["model_slots_added"] = [
                    c.chunk_id for c in chunks[:k_final] if c.chunk_id not in before
                ]
        if self.local_reranker is not None and self.coverage_into_context:
            coverage_ids = set(tr.get("coverage_added", ()))
            if coverage_ids:
                # into_context 보장은 재정렬이나 fallback 뒤에도 유지한다. 나머지 청크는 재정렬 순서대로 둔다.
                covered = [c for c in chunks if c.chunk_id in coverage_ids][:k_final]
                regular = [c for c in chunks[:k_final] if c.chunk_id not in coverage_ids]
                chosen = _replace_keeping_docs(regular, covered, k_final)
                chosen_ids = {c.chunk_id for c in chosen}
                chunks = [c for c in chunks if c.chunk_id in chosen_ids] + [
                    c for c in chunks if c.chunk_id not in chosen_ids
                ]
        deadline.begin("select")
        pool = chunks
        if not self.unit_select:
            chunks = chunks[:k_final]
        if self.local_reranker is not None and getattr(self, "local_per_query", 0):
            # 조건마다 근거 쪽이 다른 복합 질문: 하위 검색어 검색의 최상위 조각(표 사실 문장 제외)이 근거에 없으면 더한다
            have = {c.chunk_id for c in chunks}
            sq_added: list[Chunk] = []
            for ranked in tr.get("subquery_ranked", []):
                if len(sq_added) >= self.local_per_query:
                    break
                for cid in ranked:
                    c = self.store.get(cid) if cid in self.store else None
                    if c is None or c.chunk_type == "table_row":
                        continue
                    if self.model_filter and models and not set(models) & set(c.applicable_models):
                        continue
                    if cid not in have:
                        sq_added.append(c)
                        have.add(cid)
                    break
            chunks = chunks + sq_added
            tr["subquery_added"] = [c.chunk_id for c in sq_added]
        if self.local_reranker is not None and self.local_neighbors:
            # 같은 쪽 조각이 2개 이상 뽑혔으면 이어지는 조각을 후보에서 더 넣는다 (근거 수 밖, 최대 neighbors 개)
            added = expand_neighbors(chunks, pool, self.local_neighbors)
            chunks = chunks + added
            tr["neighbors_added"] = [c.chunk_id for c in added]
        if self.local_reranker is not None and getattr(self, "local_next", 0):
            # 뽑힌 조각의 같은 쪽 다음 조각 (쪽당 1개만 뽑혀도 작동, 근거 수 밖, 최대 next_chunks 개)
            nxt = next_subchunks(
                chunks,
                lambda cid: self.store.get(cid) if cid in self.store else None,
                self.local_next,
            )
            chunks = chunks + nxt
            tr["next_added"] = [c.chunk_id for c in nxt]
        if (
            self.local_reranker is None
            and self.coverage_into_context
            and tr.get("coverage_added")
            and "llm_rerank_ok" not in tr
        ):
            # 리랭킹 없이 보강 근거를 넣었으면 생성 근거를 최종 hits 맨 앞으로 (리랭킹 경로와 같은 규칙):
            # 응답 retrieved_chunk_ids(최대 20)와 Hit@5 가 실제로 생성에 쓴 근거를 반영하게 한다
            ctx = [c.chunk_id for c in chunks]
            final = retrieval[self.stage]
            by_id = {h.chunk_id: h for h in final}
            order = [by_id[i] for i in ctx if i in by_id] + [
                h for h in final if h.chunk_id not in set(ctx)
            ]
            retrieval[self.stage] = [
                h.model_copy(update={"rank": n}) for n, h in enumerate(order, 1)
            ]
        tr["context"] = [c.chunk_id for c in chunks]  # 생성에 넣은 근거 (순서 = 프롬프트 번호)
        if self.cfg.get("optimization", {}).get("subq", {}).get("enabled", False):
            from brag.subq.instrumentation import record_selection

            record_selection(chunks)
        if self.context_strip_prefix:
            pre = self.context_strip_prefix
            chunks = [
                c.model_copy(
                    update={
                        "text": "\n".join(ln for ln in c.text.split("\n") if not ln.startswith(pre))
                    }
                )
                if pre in c.text
                else c
                for c in chunks
            ]
        if self.context_select:
            sel = self.context_select
            tokenize = self._tokenizer or simple_tokenize
            chunks = [
                c.model_copy(
                    update={
                        "text": select_lines(
                            c.text,
                            queries,
                            tokenize,
                            max_chars=(
                                sel["by_rank"][n] if n < len(sel["by_rank"]) else sel["max_chars"]
                            ),
                            window=sel["window"],
                            head_lines=sel["head_lines"],
                        )
                    }
                )
                for n, c in enumerate(chunks)
            ]

        if self.unit_select:
            units, _, max_chars = self.unit_select
            vec = find_vector_index(self.retriever)
            qvecs = [vec.embed_query(q) for q in queries]
            chunks = units.select(chunks, qvecs, max_chars)
            tr["context"] = [c.chunk_id for c in chunks]
        if self.extra_rows and rows_found:
            n_rows, n_chars = self.extra_rows
            tokenize = self._tokenizer or simple_tokenize
            req_ids: set[str] = set()
            if self.selector is not None and self.selector.rows_quota:
                # 관련도 quota: 요구사항(모델×항목)마다 사실 행을 먼저 고르고, 요구사항을 담은 행은 글자 수로 자르지 않는다
                sel_reqs, tr["rows_quota"] = self.selector.requirements(
                    question, models, queries[1:]
                )
                rows_found = self.selector.order_rows(rows_found, sel_reqs, question)
                req_ids = self.selector.required_ids(sel_reqs)
            add = [
                c.model_copy(
                    update={
                        "text": select_lines(
                            c.text,
                            queries,
                            tokenize,
                            max_chars=row_text_limit(c.chunk_id, req_ids, n_chars),
                            head_lines=1,
                        )
                    }
                )
                for c in rows_found[:n_rows]
            ]
            chunks = chunks + add
            tr["extra_rows"] = [c.chunk_id for c in add]

        if self.local_reranker is not None:
            context_ids = [c.chunk_id for c in chunks]
            tr["context"] = context_ids
            if "coverage_added" in tr:
                offered = set(tr["coverage_added"])
                tr["coverage_added"] = [cid for cid in context_ids if cid in offered]
            final = retrieval[self.stage]
            by_id = {h.chunk_id: h for h in final}
            selected = set(context_ids)
            order = [by_id[cid] for cid in context_ids if cid in by_id] + [
                h for h in final if h.chunk_id not in selected
            ]
            retrieval[self.stage] = [
                h.model_copy(update={"rank": n}) for n, h in enumerate(order, 1)
            ]

        if self.dedupe_overlap:
            chunks = dedupe_overlap(chunks)
            tr["context"] = [c.chunk_id for c in chunks]
        if self.selector is not None and (
            self.selector.coverage or self.selector.dynamic_k or self.selector.term_coverage
        ):
            sel_reqs, rinfo = self.selector.requirements(question, models, queries[1:])
            tr["selector"] = {"info": rinfo}
            term_ids: set[str] = set()
            if (
                self.selector.term_coverage
            ):  # 질문 용어가 컨텍스트에서 통째로 빠진 경우만 기존 후보에서 보충
                have = {c.chunk_id for c in chunks}
                cands = [
                    ch
                    for h in retrieval[self.stage]
                    if h.chunk_id not in have and (ch := self.store.get(h.chunk_id)) is not None
                ]
                t_added, tr["selector"]["term_coverage"] = self.selector.term_coverage_add(
                    question, chunks, cands
                )
                chunks = chunks + t_added
                term_ids = {c.chunk_id for c in t_added}
                if t_added:
                    tr["context"] = [c.chunk_id for c in chunks]
            if sel_reqs:
                if (
                    self.selector.coverage
                ):  # 기존 후보(최종 hits) 범위 안에서만 빠진 요구사항 근거를 더한다
                    have = {c.chunk_id for c in chunks}
                    cands = [
                        ch
                        for h in retrieval[self.stage]
                        if h.chunk_id not in have and (ch := self.store.get(h.chunk_id)) is not None
                    ]
                    added, tr["selector"]["coverage"] = self.selector.coverage_add(
                        sel_reqs, chunks, cands
                    )
                    chunks = chunks + added
                if self.selector.dynamic_k:
                    chunks, tr["selector"]["dynamic_k"] = self.selector.trim(
                        sel_reqs, chunks, bool(rinfo.get("complete")), question, term_ids
                    )
                tr["context"] = [c.chunk_id for c in chunks]
        deadline.begin("reasoning")
        gen_question = question
        if self.reasoner is not None:
            prepared, tr["reason"] = self.reasoner.prepare(
                question, models, queries[1:], chunks, self.store.get
            )
            if prepared is not None:  # None 이면 기존 RAG 그대로(fallback)
                gen_question = question + prepared.hint
                if prepared.add:
                    chunks = chunks + prepared.add
                    in_final = {h.chunk_id for h in retrieval[self.stage]}
                    tail = list(retrieval[self.stage])
                    for c in (
                        prepared.add
                    ):  # 근거는 최종 hits 안에서만 인용되므로 보충 청크도 꼬리에 둔다
                        if c.chunk_id not in in_final:
                            tail.append(
                                RetrievalHit(
                                    chunk_id=c.chunk_id,
                                    rank=len(tail) + 1,
                                    score=0.0,
                                    document_id=c.document_id,
                                    page_start=c.page_start,
                                    page_end=c.page_end,
                                    applicable_models=c.applicable_models,
                                )
                            )
                    retrieval[self.stage] = tail
                    tr["context"] = [c.chunk_id for c in chunks]
        if self.constraint_hint:
            block, tr["constraints"] = constraint_block(question, chunks, models)
            gen_question += block
        subq_cfg = self.cfg.get("optimization", {}).get("subq", {})
        if subq_cfg.get("enabled") and subq_cfg.get("hint_enabled"):
            from brag.subq.completeness import render_subq
            from brag.subq.execution import current_capture

            capture = current_capture()
            hint = render_subq(capture.plan, enabled=True) if capture and capture.plan else ""
            if hint:
                gen_question += "\n\n" + hint
            tr["subq_hint_chars"] = len(hint)
        gc_gate = None
        gc_findings: list = []
        if self.gc.any:
            try:
                gen_question, gc_gate, gc_findings = self._completeness(
                    question, gen_question, models, queries, tr
                )
            except Exception as e:  # noqa: BLE001 - 선택 기능의 실패가 답변을 막지 않는다(기존 경로로 진행)
                gc_gate, gc_findings = None, []
                tr["gc"] = {"error": f"{type(e).__name__}: {e}"[:200]}
        if self.context_order == "first_last" and len(chunks) >= 3:
            # 프롬프트 번호 순서만 바꾼다 (검색 순위·응답 retrieved 순서는 그대로). 인용은 청크 ID로 되돌리므로 영향 없음
            chunks = order_first_last(chunks)
            tr["context"] = [c.chunk_id for c in chunks]

        deadline.begin("generate")
        gen = generate_answer(
            gen_question,
            chunks,
            models,
            deadline,
            self.llm,
            self.prompt_version,
            verify_prompt=self.verify_prompt,
            repair_prompt=self.repair_prompt,
            repair_min_remaining_s=self.repair_min_remaining_s,
            **(
                {"observe_context": True}
                if self.cfg.get("optimization", {}).get("subq", {}).get("enabled", False)
                else {}
            ),
            **(
                {"prompt_options": self.cfg["generation"]["prompt_options"]}
                if self.cfg["generation"].get("prompt_options")
                else {}
            ),
            keep_partial=self.keep_partial_answer,
            **(
                {
                    "draft_gate": gc_gate,
                    "gate_verify_prompt": self.gc.verify_prompt
                    if self.gc.selective_verify
                    else None,
                    "verify_accept": accept_verified,
                }
                if gc_gate is not None
                else {}
            ),
        )
        if self.footnote_attach and gen.status == Status.ANSWERED and gen.answer:
            cited = [c for c in (self.store.get(x) for x in gen.citations) if c is not None]
            gen.answer = footnote_notes(gen.answer, cited)
        if self.gc.any:
            tr.setdefault("gc", {}).update(gen.trace.get("gc") or {})
            if self.gc.relation_attach and gen.status == Status.ANSWERED and gen.answer:
                gen.answer = append_conditions(gen.answer, gc_findings)
        return PipelineResult(
            answer=gen.answer,
            status=gen.status,
            citations=gen.citations,
            retrieval=retrieval,
            llm_calls=pre_calls + gen.llm_calls,
            rewritten_query=rewritten,
            detected_models=models,
            error_stage=gen.error_stage,
            error_message=gen.error_message,
        )


_ACTIVE = 0  # 지금 실행 중인 작업 스레드 수(시간 초과로 응답을 돌려준 뒤에도 안 끝난 것 포함)
_ACTIVE_LOCK = threading.Lock()


def active_workers() -> int:
    """아직 끝나지 않은 파이프라인 작업 수. 시간 초과 뒤 남은 작업이 다음 요청에 부하를 주는지 보려고 센다."""
    return _ACTIVE


def _unfinished_call(purpose: str, elapsed_ms: float) -> LLMCall:
    # 응답을 돌려줄 때 아직 끝나지 않은 호출: 제공사가 이미 처리했을 수 있어 사용량을 모른다(0 으로 확정하지 않는다)
    return LLMCall(
        model="unknown",
        purpose=purpose if purpose in ("generate", "rewrite", "rerank", "judge") else "other",
        latency_ms=elapsed_ms,
        error="in_flight_at_timeout: usage unknown",
    )


def answer_with_timeout(
    pipeline: Pipeline,
    question: str,
    timeout_s: float,
    trace: dict[str, Any] | None = None,
    *,
    diag: dict[str, Any] | None = None,
    started_at: float | None = None,
    partial_calls_on_timeout: bool = False,
    max_active_workers: int = 0,
) -> tuple[PipelineResult, float]:
    """질문 1개를 시간 한도 안에서 실행. (결과, 지연 ms) 반환. 예외를 밖으로 던지지 않는다.

    평가 러너(run.py)와 API 서버(app/server.py)가 같은 규칙으로 실패·타임아웃을 기록한다.
    한도를 넘긴 작업 스레드는 강제 종료할 수 없어 백그라운드에서 끝날 때까지 남는다 — 하위 단계가
    Deadline.check·call_with_retry 로 협력적으로 멈추고, 남은 작업 수는 active_workers() 로 센다.

    - started_at(요청 수신 시각의 perf_counter)을 주면 한도와 지연이 수신 시각부터 잰다(큐 대기 포함).
    - diag 에 dict 를 주면 큐 대기·단계별 소요·호출 기록 요약·남은 작업 수를 채운다(질문·답변 원문 없음).
    - max_active_workers > 0 이고 끝나지 않은 작업이 그 수 이상이면 새 작업을 시작하지 않고 바로 시간 초과 결과를 돌려준다
      (과부하 차단, 기본 0 = 끔). 큐에서 기다리다 한도가 이미 지난 요청도 파이프라인을 시작하지 않는다.
    - partial_calls_on_timeout 이면 시간 초과 결과에 그때까지 끝난 호출 기록과 진행 중 호출(사용량 미확정)을 담는다.
      기본은 끔(기존 동작: 시간 초과 결과는 호출 기록 없음).
    """
    global _ACTIVE
    t0 = time.perf_counter() if started_at is None else started_at
    deadline = Deadline(timeout_s, start=t0)
    with _ACTIVE_LOCK:
        active_at_start = _ACTIVE
    timing: dict[str, float] = {}
    if max_active_workers > 0 and active_at_start >= max_active_workers:
        if diag is not None:
            diag.update(shed=True, active_at_start=active_at_start, timed_out=True)
        return (
            PipelineResult(
                status=Status.TIMEOUT,
                error_stage="overload",
                error_message=f"active workers {active_at_start} >= {max_active_workers}",
            ),
            (time.perf_counter() - t0) * 1000,
        )

    def work() -> PipelineResult:
        global _ACTIVE
        with _ACTIVE_LOCK:
            _ACTIVE += 1
        timing["worker_start"] = time.perf_counter()
        try:
            deadline.check(
                "start"
            )  # 큐에서 기다리는 동안 한도가 지났으면 파이프라인을 시작하지 않는다
            with bind_deadline(deadline):
                if trace is not None and isinstance(pipeline, RagPipeline):
                    return pipeline.answer(question, deadline, trace)
                return pipeline.answer(question, deadline)
        finally:
            deadline.end()
            with _ACTIVE_LOCK:
                _ACTIVE -= 1

    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(work)
    timed_out = False
    try:
        result = fut.result(timeout=max(deadline.remaining(), 0.0))
    except FutureTimeout:
        timed_out = True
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
    snap = deadline.snapshot()
    if partial_calls_on_timeout and result.status == Status.TIMEOUT and not result.llm_calls:
        result.llm_calls = list(snap["calls"]) + [
            _unfinished_call(p, ms) for p, ms in snap["inflight"]
        ]
    if diag is not None:
        calls = snap["calls"]
        by_purpose: dict[str, int] = {}
        for c in calls:
            by_purpose[c.purpose] = by_purpose.get(c.purpose, 0) + 1
        diag.update(
            queue_ms=round((timing.get("worker_start", time.perf_counter()) - t0) * 1000, 1),
            stages_ms=snap["stages_ms"],
            stage_in_progress=snap["stage_in_progress"] if timed_out else None,
            active_at_start=active_at_start,
            active_after=active_workers(),
            llm_calls_by_purpose=by_purpose,
            llm_retries=sum(1 for c in calls if c.attempt > 0),
            llm_failed_attempts=sum(1 for c in calls if c.error),
            llm_inflight_at_return=len(snap["inflight"]),
            embedding_calls=snap["embedding"]["calls"],
            embedding_failed_attempts=snap["embedding"]["failed"],
            embedding_retries=snap["embedding"]["retries"],
            embedding_inflight_at_return=snap["embedding"]["inflight"],
            timed_out=timed_out,
        )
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
        if cfg.get("optimization", {}).get("subq", {}).get("enabled", False):
            from brag.subq.execution import ObservedPipeline

            pipe = ObservedPipeline(cfg)
        else:
            pipe = RagPipeline(cfg)
        pipe.retriever = build_retriever(cfg)
        return pipe
    raise ValueError(f"unknown pipeline: {name}")
