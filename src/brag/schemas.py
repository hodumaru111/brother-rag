"""팀 데이터 계약(Data Contract).

세 역할이 주고받는 모든 데이터는 여기 정의된 형식만 쓴다.
이 파일을 바꾸는 PR은 `schema-change` 라벨 + 3명 전원 승인이 필요하다 (CONTRIBUTING.md).

흐름:  [A] Chunk  ->  [B] RetrievalHit  ->  [C] PipelineResult/RunRecord  ->  [A] Grade
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from brag.models import TARGET_MODELS


def _check_models(models: list[str]) -> list[str]:
    unknown = [m for m in models if m not in TARGET_MODELS]
    if unknown:
        raise ValueError(f"대상 10개 모델이 아닌 코드: {unknown}")
    return models


# ───────────────────────── A. 데이터 (역할 A가 생성) ─────────────────────────
class DocumentType(StrEnum):
    INKJET_MANUAL = "inkjet_manual"
    LASER_MANUAL = "laser_manual"
    FAQ = "faq"


class ChunkType(StrEnum):
    TEXT = "text"
    PROCEDURE = "procedure"
    TABLE = "table"
    TABLE_ROW = "table_row"
    FOOTNOTE = "footnote"


class Chunk(BaseModel):
    """색인 단위. chunk_id 형식: '{document_id}:p{page_start:04d}:{seq:04d}'"""

    chunk_id: str
    document_id: str
    document_type: DocumentType
    applicable_models: list[str] = Field(min_length=1)
    # 적용 모델을 어디서 판단했는지: 절의 '관련 모델' 표기 / 표 행 / 문서 전체 / 수작업 수정
    model_tag_source: Literal["section", "table_row", "document", "manual_fix"]
    title: str
    section: str | None = None
    section_path: str | None = None  # PDF 상단 경로. 예) "Home > 인쇄 > 컴퓨터에서 인쇄(Windows)"
    page_start: int = Field(
        ge=1
    )  # PDF 페이지 (인쇄 쪽번호 아님, manifest의 printed_page_offset 참고)
    page_end: int = Field(ge=1)
    source_url: str
    version: str
    collected_at: datetime
    chunk_type: ChunkType = ChunkType.TEXT
    text: str = Field(min_length=1)

    @field_validator("applicable_models")
    @classmethod
    def _v_models(cls, v: list[str]) -> list[str]:
        return _check_models(v)

    @model_validator(mode="after")
    def _consistency(self) -> Chunk:
        if self.page_end < self.page_start:
            raise ValueError("page_end < page_start")
        if not self.chunk_id.startswith(f"{self.document_id}:"):
            raise ValueError("chunk_id는 document_id로 시작해야 함")
        if self.document_type != DocumentType.FAQ:
            wrong = [m for m in self.applicable_models if TARGET_MODELS[m] != self.document_type]
            if wrong:
                raise ValueError(f"{self.document_type} 문서에 다른 계열 모델이 태깅됨: {wrong}")
        return self


# ───────────────────────── 평가셋 (역할 A 관리) ─────────────────────────
class Category(StrEnum):
    SPEC = "spec"  # 기본 기능·사양 (25%)
    HOWTO = "howto"  # 사용 방법·설정·오류 해결 (25%)
    DISAMBIGUATION = "disambiguation"  # 유사 제품 간 기능 구분 (20%)
    COMPOUND = "compound"  # 복합 조건·예외 처리 (20%)
    NO_EVIDENCE = "no_evidence"  # 근거 없는 질문 (10%)


class GoldEvidence(BaseModel):
    """정답 근거는 chunk_id가 아니라 '문서+페이지'로 적는다.
    청킹을 바꿔도 평가셋을 다시 만들 필요가 없게 하기 위함."""

    document_id: str
    page: int = Field(ge=1)


class EvalItem(BaseModel):
    qid: str
    question: str
    category: Category
    target_models: list[str] = Field(default_factory=list)
    answerable: bool
    gold_answer: str | None = None
    key_facts: list[str] = Field(default_factory=list)  # 채점 시 충족 여부를 보는 핵심 사실
    gold_evidence: list[GoldEvidence] = Field(default_factory=list)
    source: Literal["public", "team"]
    author: str | None = None

    @model_validator(mode="after")
    def _consistency(self) -> EvalItem:
        if (self.category == Category.NO_EVIDENCE) == self.answerable:
            raise ValueError("no_evidence 유형 <=> answerable=false 이어야 함")
        if self.answerable:
            _check_models(self.target_models)
            if not self.target_models:
                raise ValueError("정답형은 target_models 필요")
            if not self.gold_evidence:
                raise ValueError("정답형은 gold_evidence(문서+페이지) 필요")
            if not self.key_facts:
                raise ValueError("정답형은 key_facts 필요")
        return self


# ───────────────────────── B. 검색 (역할 B가 생성) ─────────────────────────
class Stage(StrEnum):
    VECTOR = "vector"
    BM25 = "bm25"
    HYBRID = "hybrid"
    RERANK = "rerank"


# 최종 순위를 판단할 때의 우선순위 (뒤 단계가 있으면 그것이 최종)
FINAL_STAGE_ORDER = [Stage.RERANK, Stage.HYBRID, Stage.VECTOR, Stage.BM25]


class RetrievalHit(BaseModel):
    """로그에는 청크 본문을 넣지 않는다 (원문 재배포 방지). 위치 정보만 남긴다."""

    chunk_id: str
    rank: int = Field(ge=1)
    score: float
    document_id: str
    page_start: int
    page_end: int
    applicable_models: list[str]


# ───────────────────────── C. 생성·실행 (역할 C가 생성) ─────────────────────────
class Status(StrEnum):
    ANSWERED = "answered"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # 근거 부족 → 정상 거부
    RETRIEVAL_ERROR = "retrieval_error"
    GENERATION_ERROR = "generation_error"
    TIMEOUT = "timeout"


COMPLETED = {Status.ANSWERED, Status.INSUFFICIENT_EVIDENCE}


class LLMCall(BaseModel):
    """과금되는 모든 호출 1건 = 1레코드. 재시도도 별도 레코드로 남긴다."""

    model: str
    purpose: Literal["generate", "rewrite", "rerank", "judge", "other"]
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    attempt: int = 0  # 0 = 첫 시도, 1 = 재시도
    cached: bool = False  # 캐시 적중으로 실제 호출이 없었으면 True (토큰·비용 0)
    token_source: Literal["measured", "estimated"] = "measured"
    error: str | None = None


class PipelineResult(BaseModel):
    answer: str = ""
    status: Status
    citations: list[str] = Field(default_factory=list)  # 답변에 인용한 chunk_id
    retrieval: dict[Stage, list[RetrievalHit]] = Field(default_factory=dict)
    llm_calls: list[LLMCall] = Field(default_factory=list)
    detected_models: list[str] = Field(default_factory=list)
    rewritten_query: str | None = None
    cache_hit: bool | None = None  # 캐시 미사용이면 None
    error_stage: str | None = None
    error_message: str | None = None


class RunRecord(PipelineResult):
    run_id: str
    qid: str
    config_name: str
    git_sha: str
    started_at: datetime
    latency_ms: float
    retries: int = 0


# ───────────────────────── 채점 (역할 A 주관, 교차 채점) ─────────────────────────
class Grade(BaseModel):
    run_id: str
    qid: str
    answer_score: float = Field(ge=0, le=1)  # key_facts 충족 비율
    evidence_score: float | None = Field(default=None, ge=0, le=1)  # 인용이 주장·모델·조건 지지?
    grader: str
    note: str | None = None
