"""처리 한도. 초과는 우회하지 않고 명시적 오류로 기록한다(Fallback 대상 아님)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 10 * 1024 * 1024  # 파일 크기
    max_lines: int = 200_000
    max_block_chars: int = 200_000  # 블록 하나의 글자 수
    max_csv_field_chars: int = 131_072
    max_csv_columns: int = 1_000
    max_pages: int = 2_000  # PDF 쪽 수
    max_page_chars: int = 500_000  # PDF 한 쪽에서 추출한 글자 수
