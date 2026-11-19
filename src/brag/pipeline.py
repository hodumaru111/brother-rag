"""질문 1개 -> PipelineResult. 러너(run.py)는 이 인터페이스만 안다.

- DummyPipeline : 외부 의존성 없이 하네스 흐름 점검용 (CI)
- RagPipeline   : 실제 구현. 검색은 역할 B, 생성은 역할 C가 채운다.
"""

from __future__ import annotations

from typing import Any, Protocol

from brag.models import in_scope_codes
from brag.runtime import Deadline
from brag.schemas import PipelineResult, Status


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


class RagPipeline:
    """구현 순서 (각 단계 결과는 PipelineResult 필드에 기록):
    1. detected_models = in_scope_codes(question)      # 모델 코드 정규화 (공통)
    2. (선택) 쿼리 리라이트 -> rewritten_query           # 역할 B
    3. 캐시 조회 -> cache_hit                           # 역할 B
    4. 검색 stages 실행 -> retrieval[stage]              # 역할 B (brag.retrieve)
    5. 근거 충분성 판단 -> INSUFFICIENT_EVIDENCE 여부     # 역할 C (brag.generate)
    6. 생성 + 인용 -> answer, citations, llm_calls       # 역할 C
    예외는 단계별로 잡아 RETRIEVAL_ERROR / GENERATION_ERROR 와 error_stage 로 기록한다.
    """

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        raise NotImplementedError("RagPipeline: 역할 B(검색)·C(생성)가 구현")


def build_pipeline(cfg: dict[str, Any]) -> Pipeline:
    name = cfg["pipeline"]["name"]
    if name == "dummy":
        return DummyPipeline(cfg)
    if name == "rag":
        return RagPipeline(cfg)
    raise ValueError(f"unknown pipeline: {name}")
