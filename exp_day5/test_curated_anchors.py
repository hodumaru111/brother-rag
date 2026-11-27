"""curated.py 앵커 검증: 원문 문구를 코드에 두지 않고(좌표·해시) PDF 에서 값을 재현한다. PDF 가 없으면 건너뛴다."""

from __future__ import annotations

import copy
import hashlib
import re
from pathlib import Path

import pymupdf
import pytest

from exp_day5 import curated
from exp_day5.curated import PAGE_MARKS, QUOTES, anchored_mark, anchored_value, compact
from exp_day5.facts import DOCS

RAW = Path(__file__).resolve().parents[1] / ".cache" / "day5" / "raw"
needs_pdf = pytest.mark.skipif(
    not all((RAW / c["file_name"]).exists() for c in DOCS.values()), reason="공식 브로슈어 PDF 없음"
)


def _strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in ("sha", "value_sha"):
                yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


@needs_pdf
def test_every_anchor_reproduces_value_and_footnote():
    n = 0
    for doc, entries in QUOTES.items():
        with pymupdf.open(RAW / DOCS[doc]["file_name"]) as d:
            for e in entries:
                value = anchored_value(d[e["page"] - 1], e)
                assert hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] == e["value_sha"]
                n += 1
            for (pdoc, page), marks in PAGE_MARKS.items():
                if pdoc == doc:
                    for anchor in marks.values():
                        assert anchored_mark(d[page - 1], anchor)
    assert n == 10  # 잉크젯 표지 1 + 레이저 2·4쪽 9


@needs_pdf
def test_tampered_hash_or_coordinate_is_rejected():
    e = copy.deepcopy(QUOTES["bro_laser_l2805"][0])
    with pymupdf.open(RAW / DOCS["bro_laser_l2805"]["file_name"]) as d:
        e["segments"][0]["sha"] = "0" * 16
        with pytest.raises(ValueError, match="해시"):
            anchored_value(d[e["page"] - 1], e)
        e = copy.deepcopy(QUOTES["bro_laser_l2805"][0])
        e["segments"][0]["lines"][0][0] += 50  # 다른 좌표 → 줄을 못 찾음
        with pytest.raises(ValueError, match="줄이"):
            anchored_value(d[e["page"] - 1], e)
        e = copy.deepcopy(QUOTES["bro_laser_l2805"][0])
        e["value_sha"] = "0" * 16
        with pytest.raises(ValueError, match="값 SHA"):
            anchored_value(d[e["page"] - 1], e)


@needs_pdf
def test_source_holds_no_brochure_sentences():
    """QUOTES·PAGE_MARKS 의 문자열(라벨·구분자·템플릿)이 PDF 쪽 텍스트와 12자 이상 겹치지 않는다(원문 문구 미커밋)."""
    for doc in QUOTES:
        with pymupdf.open(RAW / DOCS[doc]["file_name"]) as d:
            page_texts = [compact(p.get_text("text")) for p in d]
        strs = list(_strings(QUOTES[doc])) + [
            s for (pdoc, _), marks in PAGE_MARKS.items() if pdoc == doc for s in _strings(marks)
        ]
        for s in strs:
            c = compact(s)
            if len(c) >= 12:
                assert not any(c in t for t in page_texts), f"원문 문구가 코드에 있음: {s[:20]}…"


def test_module_has_no_long_korean_sentences():
    """PDF 없이도 도는 거친 검사: 소스의 한글 문자열 리터럴이 문장(마침표로 끝남)이 아니다."""
    src = Path(curated.__file__).read_text(encoding="utf-8")
    for lit in re.findall(r"'([^'\n]*[가-힣][^'\n]*)'", src):
        assert not lit.rstrip().endswith(("다.", "니다.", "함.")) or len(lit) < 20, lit
