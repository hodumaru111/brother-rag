"""파서 레지스트리: 형식별 **기본 파서 → 대체 파서** 순서를 정한다.

대체 파서는 구조·품질 오류를 복구하는 용도다. 손상·암호화·보안·크기 제한을 우회하는 용도가 아니다
(`fallback.py` 가 terminal 오류에서 전환을 멈춘다).
"""

from __future__ import annotations

from brag.ingest.universal.parsers.base import Parser
from brag.ingest.universal.parsers.csv import CsvParser
from brag.ingest.universal.parsers.markdown import MarkdownParser
from brag.ingest.universal.parsers.text import TextParser


class ParserRegistry:
    def __init__(self) -> None:
        self._chains: dict[str, list[Parser]] = {}

    def register(self, fmt: str, parser: Parser, *, fallback: bool = False) -> None:
        chain = self._chains.setdefault(fmt, [])
        if fallback:
            chain.append(parser)
        else:
            chain.insert(0, parser)

    def chain(self, fmt: str | None) -> list[Parser]:
        return list(self._chains.get(fmt or "", []))

    def formats(self) -> list[str]:
        return sorted(self._chains)


def default_registry() -> ParserRegistry:
    reg = ParserRegistry()
    text = TextParser()
    reg.register("txt", text)
    reg.register("markdown", MarkdownParser())
    reg.register("markdown", text, fallback=True)
    reg.register("csv", CsvParser())
    reg.register("csv", text, fallback=True)
    return reg
