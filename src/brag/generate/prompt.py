"""프롬프트 조립 (역할 C). 프롬프트 본문은 prompts/<version>.md 파일로만 관리한다.

- 근거는 번호([1], [2] …)로 넣고, 모델이 단 번호를 chunk_id 로 되돌린다 (chunk_id 보다 짧아 토큰 절약).
- 근거마다 최소 식별자(제목·절·적용 모델)와 본문만 넣는다. 전체 메타데이터는 반복하지 않는다.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

from brag.schemas import Chunk

PROMPT_DIR = Path(__file__).parent / "prompts"
NO_MODEL_LABEL = "질문에 모델명 없음"
# 문서 단위 태깅(v0)은 설명서 계열 모델 전체를 붙인 것이라, 그 페이지 내용이 모든 모델에 맞다는 보증이 아니다
DOCUMENT_TAG_NOTE = "(설명서 전체 기준, 모델별 차이 미확인)"
_COMMENT = re.compile(r"<!--.*?-->\s*", re.S)
_SPACES = re.compile(r"[ \t ]+")
_BLANKS = re.compile(r"\n\s*\n+")
_QUERY_TERMS = re.compile(r"[가-힣]{2,}|[A-Za-z0-9-]{2,}")
_FOOTNOTE = re.compile(r"^\s*(?:[※*†‡]|주\s*[:：]|각주\s*[:：])")


@cache
def load_template(version: str) -> str:
    path = PROMPT_DIR / f"{version}.md"
    return _COMMENT.sub("", path.read_text(encoding="utf-8")).strip()


def normalize_text(text: str) -> str:
    """공백 정리: 연속 공백·빈 줄을 줄여 입력 토큰을 아낀다."""
    return _BLANKS.sub("\n", _SPACES.sub(" ", text)).strip()


def evidence_excerpt(question: str, text: str, max_chars: int) -> str:
    """질문 관련 줄·인접 줄·각주를 원래 순서로 골라 페이지 본문을 줄인다.

    구조 청크가 이미 짧으면 원문을 그대로 사용한다. 발췌는 설정으로 켠 실험에만
    적용하며, PDF 원문 청크나 인용 ID를 변경하지 않는다.
    """
    if max_chars < 1:
        raise ValueError("근거 발췌 길이는 1 이상이어야 합니다")
    body = normalize_text(text)
    if len(body) <= max_chars:
        return body
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    terms = {term.lower() for term in _QUERY_TERMS.findall(question)}
    scores = [sum(len(term) for term in terms if term in line.lower()) for line in lines]
    ranked = sorted(range(len(lines)), key=lambda i: (-scores[i], i))
    # 관련 행을 먼저 확보하고, 표의 예외 조건은 페이지 끝에 있어도 함께 확보한다.
    relevant = [i for i in ranked if scores[i] > 0]
    priority = [0, *relevant[:2]]
    priority.extend(i for i, line in enumerate(lines) if _FOOTNOTE.match(line))
    priority.extend(relevant[2:])
    for i in ranked:
        if scores[i] <= 0:
            break
        priority.extend(j for j in (i - 1, i + 1) if 0 <= j < len(lines))

    selected: set[int] = set()
    remaining = max_chars
    for i in priority:
        if i in selected:
            continue
        line = lines[i]
        needed = len(line) + (1 if selected else 0)
        if needed <= remaining:
            selected.add(i)
            remaining -= needed
    if selected:
        return "\n".join(lines[i] for i in sorted(selected))
    return body[:max_chars]


def format_context(
    chunks: list[Chunk],
    *,
    question: str | None = None,
    max_chars_per_chunk: int | None = None,
    indexes: list[int] | None = None,
) -> str:
    if max_chars_per_chunk is not None and question is None:
        raise ValueError("근거 발췌에는 질문이 필요합니다")
    if indexes is not None and any(not 0 <= i < len(chunks) for i in indexes):
        raise ValueError("근거 번호가 청크 범위를 벗어났습니다")
    blocks = []
    for index in range(len(chunks)) if indexes is None else indexes:
        c = chunks[index]
        head = c.title if not c.section else f"{c.title} / {c.section}"
        models = ", ".join(c.applicable_models)
        if c.model_tag_source == "document":
            models = f"{models} {DOCUMENT_TAG_NOTE}"
        body = (
            normalize_text(c.text)
            if max_chars_per_chunk is None
            else evidence_excerpt(question or "", c.text, max_chars_per_chunk)
        )
        blocks.append(f"[{index + 1}] {head}\n[적용 모델] {models}\n{body}")
    return "\n\n".join(blocks)


def build_prompt(
    version: str,
    question: str,
    models: list[str],
    chunks: list[Chunk],
    *,
    max_chars_per_chunk: int | None = None,
) -> str:
    return load_template(version).format(
        models=", ".join(models) if models else NO_MODEL_LABEL,
        context=format_context(chunks, question=question, max_chars_per_chunk=max_chars_per_chunk),
        question=question.strip(),
    )
