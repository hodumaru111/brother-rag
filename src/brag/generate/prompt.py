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


@cache
def load_template(version: str) -> str:
    path = PROMPT_DIR / f"{version}.md"
    return _COMMENT.sub("", path.read_text(encoding="utf-8")).strip()


def normalize_text(text: str) -> str:
    """공백 정리: 연속 공백·빈 줄을 줄여 입력 토큰을 아낀다."""
    return _BLANKS.sub("\n", _SPACES.sub(" ", text)).strip()


def format_context(chunks: list[Chunk], *, preserve_layout: bool = False) -> str:
    blocks = []
    # v3는 모든 청크의 적용 모델·태그 출처가 같을 때만 목록을 한 번 표시한다.
    scopes = {(tuple(c.applicable_models), c.model_tag_source) for c in chunks}
    common_scope = preserve_layout and len(chunks) > 1 and len(scopes) == 1
    for i, c in enumerate(chunks, start=1):
        head = c.title if not c.section else f"{c.title} / {c.section}"
        models = ", ".join(c.applicable_models)
        if c.model_tag_source == "document":
            models = f"{models} {DOCUMENT_TAG_NOTE}"
        if common_scope and i == 1:
            blocks.append(f"[모든 근거의 적용 모델] {models}")
        scope = "" if common_scope else f"[적용 모델] {models}\n"
        body = c.text.strip("\r\n") if preserve_layout else normalize_text(c.text)
        blocks.append(f"[{i}] {head}\n{scope}{body}")
    return "\n\n".join(blocks)


def build_prompt(version: str, question: str, models: list[str], chunks: list[Chunk]) -> str:
    return load_template(version).format(
        models=", ".join(models) if models else NO_MODEL_LABEL,
        context=format_context(chunks, preserve_layout=version == "v3"),
        question=question.strip(),
    )
