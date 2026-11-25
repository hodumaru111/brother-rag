"""Parser Fallback: 기본 파서가 실패하거나 결과 품질이 낮으면 **대체 파서**로 복구한다.

정책
- 전환 조건: ① 복구 가능한 `ParseError`(구조 오류) ② 예기치 않은 파서 예외 ③ 품질 게이트 실패(빈 본문·추출 손실).
- 전환 금지(terminal): 한도·보안 오류(`ParseError.terminal`). 손상·암호화·크기 초과·심볼릭 링크는 감지 단계에서
  이미 끝나 파서에 도달하지 않는다. 즉 제한을 우회하기 위한 Fallback 은 없다.
- 최대 시도 횟수(`max_attempts`)로 무한 재시도를 막는다. 파서마다 한 번만 시도한다.
- 대체 파서 결과도 같은 품질 게이트를 통과해야 한다.
- 상태: 기본 파서 성공 = OK, 대체 파서 성공 = RECOVERED(원래 파서의 구조 요소를 모두 보존) 또는
  DEGRADED(텍스트는 복구했으나 표·행·제목 같은 구조가 손실됨 → 기본 색인 보류), 전부 실패 = FAILED(색인 제외).
  텍스트 추출 성공이 구조 복구를 뜻하지 않는다: 손실은 `parser.structure` 집합 차이로 계산해 기록한다.
- LLM API Failover 와 무관하다(C 담당·후속 통합 범위).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brag.ingest.universal.event_log import EventLog, Stopwatch
from brag.ingest.universal.models import ParsedDocument, Status
from brag.ingest.universal.parsers.base import ParseContext, ParseError, Parser
from brag.ingest.universal.validator import quality_gate

RECOVERABLE_ERRORS = frozenset(
    {
        "unclosed_code_fence",
        "csv_malformed",
        "not_tabular",
        "inconsistent_columns",
        "empty_text",
        "parser_exception",
    }
)


@dataclass(frozen=True)
class FallbackPolicy:
    max_attempts: int = 3
    quality_triggers: bool = True  # 빈 본문·추출 손실도 전환 조건으로 본다


@dataclass
class ChainOutcome:
    status: Status
    parsed: ParsedDocument | None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    fallback_used: bool = False
    fallback_reason: str | None = None
    error_type: str | None = None
    original_parser: dict[str, str] | None = None  # 처음 시도해 실패한 파서(이름·버전)
    fallback_parser: dict[str, str] | None = None  # 복구에 성공한 대체 파서
    structure_loss: list[str] = field(default_factory=list)


def run_chain(
    chain: list[Parser],
    text: str,
    ctx: ParseContext,
    policy: FallbackPolicy,
    log: EventLog,
    *,
    document_id: str | None,
    sha: str | None,
) -> ChainOutcome:
    attempts: list[dict[str, Any]] = []
    first_failure: str | None = None
    last_error: str | None = None
    candidates = chain[: max(policy.max_attempts, 0)]
    exhausted_by_limit = len(chain) > len(candidates)
    stopped = False

    for number, parser in enumerate(candidates, start=1):
        sw = Stopwatch()
        error_type: str | None = None
        message: str | None = None
        terminal = False
        parsed: ParsedDocument | None = None
        try:
            parsed = parser.parse(text, ctx)
        except ParseError as exc:
            error_type, message, terminal = exc.error_type, str(exc), exc.terminal
        except Exception as exc:  # 파서 버그·예기치 않은 입력: 전체 배치를 멈추지 않는다
            error_type, message = "parser_exception", type(exc).__name__

        if parsed is not None and policy.quality_triggers:
            errors = [p for p in quality_gate(text, parsed.blocks) if p.level == "error"]
            if errors:
                error_type, message = f"quality:{errors[0].code}", errors[0].message
                parsed = None

        ok = parsed is not None
        used = number > 1
        log.emit(
            "parse",
            "attempt",
            status="ok" if ok else "failed",
            document_id=document_id,
            source_sha256=sha,
            parser=parser.name,
            parser_version=parser.version,
            attempt=number,
            error_type=error_type,
            message=message,
            fallback_used=used,
            fallback_reason=first_failure if used else None,
            latency_ms=sw.ms(),
            block_count=len(parsed.blocks) if parsed else None,
            warning_count=len(parsed.warnings) if parsed else None,
        )
        attempts.append(
            {
                "parser": parser.name,
                "parser_version": parser.version,
                "attempt": number,
                "status": "ok" if ok else "failed",
                "error_type": error_type,
            }
        )
        if ok:
            lost = sorted(chain[0].structure - parser.structure) if used else []
            status = (Status.DEGRADED if lost else Status.RECOVERED) if used else Status.OK
            if used:
                log.emit(
                    "parse",
                    "degraded" if lost else "recovered",
                    status=status.value,
                    document_id=document_id,
                    source_sha256=sha,
                    parser=parser.name,
                    parser_version=parser.version,
                    attempt=number,
                    fallback_used=True,
                    fallback_reason=first_failure,
                )
            return ChainOutcome(
                status,
                parsed,
                attempts,
                used,
                first_failure if used else None,
                None,
                {"name": chain[0].name, "version": chain[0].version} if used else None,
                {"name": parser.name, "version": parser.version} if used else None,
                lost,
            )

        first_failure = first_failure or error_type
        last_error = error_type
        if terminal:
            stopped = True  # 한도·보안 오류는 우회하지 않는다
            break
        if error_type not in RECOVERABLE_ERRORS and not (error_type or "").startswith("quality:"):
            stopped = True  # 알 수 없는 오류 유형으로는 전환하지 않는다
            break
        if number < len(candidates):
            log.emit(
                "parse",
                "fallback_switch",
                status="switch",
                document_id=document_id,
                source_sha256=sha,
                parser=candidates[number].name,
                parser_version=candidates[number].version,
                attempt=number + 1,
                error_type=error_type,
                fallback_used=True,
                fallback_reason=error_type,
            )

    if exhausted_by_limit and not stopped and last_error:
        last_error = f"{last_error}|max_attempts_exhausted"
    return ChainOutcome(
        Status.FAILED, None, attempts, len(attempts) > 1, first_failure, last_error or "no_parser"
    )
