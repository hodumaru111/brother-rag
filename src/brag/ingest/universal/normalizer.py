"""텍스트 정규화. **줄 수를 바꾸지 않아** 줄 번호 위치(Locator)가 원본 파일과 같다.

- 줄바꿈 CRLF/CR → LF, 유니코드 NFC, BOM·NUL·제어문자 제거(탭·개행 유지), 줄 끝 공백(스페이스) 제거.
- 줄을 합치거나 지우지 않는다.
"""

from __future__ import annotations

import re
import unicodedata

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f﻿​]")


def detect_eol(text: str) -> str | None:
    crlf = text.count("\r\n")
    lf = text.count("\n") - crlf
    cr = text.count("\r") - crlf
    kinds = [k for k, n in (("CRLF", crlf), ("LF", lf), ("CR", cr)) if n]
    if not kinds:
        return None
    return kinds[0] if len(kinds) == 1 else "MIXED"


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = _CONTROL.sub("", text)
    # 탭은 TSV 빈 마지막 열일 수 있어 남긴다(공백만 제거)
    return "\n".join(line.rstrip(" ") for line in text.split("\n"))
