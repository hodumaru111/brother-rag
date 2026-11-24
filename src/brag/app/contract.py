"""주최측 Runner 와의 API 계약 (Team Agent API 규격 v1 + v2 의 usage, docs/API.md).

여기 숫자는 실험으로 바꾸는 매개변수가 아니라 규격이 정한 고정값이다.
바꿔 볼 수 있는 값(서버 시간 한도, 거부 문장, 문서 ID 대응)은 configs/base.yaml 의 api 절에 있다.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# 규격 v1 고정값
MAX_EVIDENCE = 5  # 앞에서 5개까지만 채점
MAX_RETRIEVED_CHUNK_IDS = 20
MAX_RESPONSE_BYTES = 64 * 1024  # 64KB 초과는 형식 오류
RESPONSE_BYTES_MARGIN = 1024  # 직렬화 차이를 감안한 여유


class InvokeRequest(BaseModel):
    """요청 본문. question·request_id 외의 필드는 무시한다 (qid 등이 와도 쓰지 않음)."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(min_length=1)
    request_id: str | None = None


class Evidence(BaseModel):
    document_id: str
    pdf_page: int | None = None  # PDF 파일 기준 1부터 (인쇄 쪽번호 아님)
    title: str | None = None
    section: str | None = None
    url: str | None = None


class Usage(BaseModel):
    """API v2 `usage` (운영 공지 11/22 "공식 평가 모델 사용 기준" 예시 형식).

    토큰은 실제 API 가 돌려준 값(LLMCall.token_source == "measured")의 합. 추정값은 넣지 않는다.
    11/23 미반환 경고, 11/24 09:00 부터 Preflight 필수.
    """

    model: str = Field(min_length=1)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    embedding_model: str = Field(min_length=1)
    # Day-2 필수: 실제 생성형 호출 없이 캐시로 답한 경우에만 true (LLM 미호출 거부는 false)
    cache_hit: bool = False


class InvokeResponse(BaseModel):
    answer: str = Field(min_length=1)
    evidence: list[Evidence] = Field(default_factory=list, max_length=MAX_EVIDENCE)
    abstained: bool = False
    retrieved_chunk_ids: list[str] = Field(default_factory=list, max_length=MAX_RETRIEVED_CHUNK_IDS)
    usage: Usage | None = None  # 서버(app/server.py)는 모든 응답에 채운다


class HealthResponse(BaseModel):
    status: str = "ok"
    git_sha: str | None = None
    config_name: str | None = None
