"""텍스트·사실 원자 유틸 (표준 라이브러리만). 숫자·쪽번호 오탐 방지 규칙(모델 코드 안 숫자 제외, 범위 표기 확장) 유지."""

from __future__ import annotations

import re
import unicodedata

MODEL = re.compile(
    r"(?<![A-Za-z0-9-])(?:HL|DCP|MFC)-[A-Z]\d{3,4}[A-Z]{0,4}(?![A-Za-z0-9])"
)  # 한국어 조사(와/은/의…)가 바로 붙어도 인식
STEP = re.compile(r"^\s*(\d{1,2})\.(?:\s+(\S.*))?\s*$")
BREAD = re.compile(r"^\s*Home\s*>")
ATOM = re.compile(r"\d+(?:[.,]\d+)?\s*[^\s\d/,()·]{0,4}")
_RNG = re.compile(r"(\d+(?:[.,]\d+)?)\s*[-~]\s*(\d+(?:[.,]\d+)?)\s*([^\s\d/,()·]{1,4})")


def norm(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFC", s))


def lines(text: str) -> list[str]:
    return [ln_ for ln_ in text.split("\n")]


def nlines(text: str) -> list[str]:
    return [norm(ln_) for ln_ in text.split("\n") if ln_.strip()]


def expand_ranges(t: str) -> str:
    """'210 - 355.6mm' → 양 끝을 각각 단위가 붙은 값('210mm','355.6mm')으로도 표기."""
    return t + "\n" + " ".join(f"{a}{u} {b}{u}" for a, b, u in _RNG.findall(t))


def fact_atoms(s: str) -> set[str]:
    """'숫자+단위' 원자 집합(모델 코드 안 숫자 제외, 범위 확장). 길이 2 미만 원자는 제외."""
    s = MODEL.sub(" ", expand_ranges(s))
    return {a for a in (norm(x) for x in ATOM.findall(s)) if len(a) >= 2}


def is_subsequence_lines(small: str, big: str) -> bool:
    """small 의 비어 있지 않은 줄이 big 의 줄 순서를 지키며 모두 포함되는가(공백 정규화)."""
    b = nlines(big)
    pos = -1
    for ln_ in nlines(small):
        try:
            pos = b.index(ln_, pos + 1)
        except ValueError:
            return False
    return True


UNITS = r"(?:mm|cm|㎜|㎝|kg|g|W|dpi|MB|GB|KB|비트|bit|매|위치|개|페이지|쪽|%|°C|℃|dB\(A\)|dB|ppm|ipm|bps|Hz|V|A|인치|초|분|시간|장|명|단계|회|번)"
UATOM = re.compile(r"(\d+(?:[.,]\d+)*)\s*(" + UNITS + r")")


def unit_atoms(s: str) -> set[str]:
    """답변·근거 비교용 '숫자+단위' 원자(단위 화이트리스트만, 쉼표 제거, 범위 확장). '입니다' 같은 어미는 단위로 보지 않는다."""
    s = MODEL.sub(" ", expand_ranges(s))
    return {
        a.replace(",", "") + {"위치": "개", "㎜": "mm", "㎝": "cm", "℃": "°C"}.get(b, b)
        for a, b in UATOM.findall(s)
    }  # 개/위치 등 동의 단위 정규화
