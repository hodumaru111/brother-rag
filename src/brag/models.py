"""과제 대상 10개 모델과 질문 속 모델 코드 추출·정규화.

모델 코드의 숫자 부분(530, 2805 ...)이 10개 모델 사이에서 겹치지 않으므로
'T'/'L' + 숫자를 핵심 키로 정규화한다. 숫자만 단독으로 쓴 경우(예: "830")는
페이지 번호 등과 혼동되므로 인식하지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

INKJET = "inkjet_manual"
LASER = "laser_manual"

TARGET_MODELS: dict[str, str] = {
    "DCP-T530DW": INKJET,
    "DCP-T730DW": INKJET,
    "DCP-T830DW": INKJET,
    "DCP-T835DW": INKJET,
    "MFC-T930DW": INKJET,
    "HL-L2464DW": LASER,
    "DCP-L2605DW": LASER,
    "DCP-L2640DW": LASER,
    "MFC-L2805DW": LASER,
    "MFC-L2885DW": LASER,
}

# "T830" -> "DCP-T830DW"
_CORE_TO_MODEL: dict[str, str] = {
    re.search(r"[TL]\d{3,4}", code).group(0): code
    for code in TARGET_MODELS  # type: ignore[union-attr]
}

_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:(?P<prefix>DCP|MFC|HL)\s*[-_ ]?\s*)?"
    r"(?P<core>[TL]\s*[-_]?\s*\d{3,4})"
    r"(?P<suffix>[A-Z]{1,3})?"
    r"(?![0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ModelMention:
    raw: str
    code: str | None  # 대상 모델이면 정식 코드, 아니면 None
    in_scope: bool


def extract_models(text: str) -> list[ModelMention]:
    """텍스트에서 모델 언급을 찾아 정규화한다. 순서 유지, 중복 제거."""
    seen: set[str] = set()
    out: list[ModelMention] = []
    for m in _PATTERN.finditer(text):
        core = re.sub(r"[\s\-_]", "", m.group("core")).upper()
        raw = m.group(0).strip()
        # 접두어도 접미어도 없는 "T830" 같은 형태는 대상 모델 키와 일치할 때만 인정
        code = _CORE_TO_MODEL.get(core)
        if code is None and not (m.group("prefix") or m.group("suffix")):
            continue
        key = code or raw.upper()
        if key in seen:
            continue
        seen.add(key)
        out.append(ModelMention(raw=raw, code=code, in_scope=code is not None))
    return out


def in_scope_codes(text: str) -> list[str]:
    return [m.code for m in extract_models(text) if m.code]


def document_type_for(code: str) -> str:
    return TARGET_MODELS[code]
