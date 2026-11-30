"""LLM 클라이언트 (역할 C). 모든 생성 호출은 여기를 거친다.

규칙 (AGENTS.md, runtime.py):
- 호출은 `brag.runtime.call_with_retry` 로 한다 — 네트워크·5xx 에 한해 1회 재시도, 같은 시간 한도 안에서.
- SDK 자체 재시도는 끈다(max_retries=0). 재시도는 call_with_retry 한 곳에서만 일어나야 기록이 맞는다.
- 실패한 시도를 포함해 **모든 시도를 LLMCall 로 기록**한다 (토큰·비용·지연·attempt·error).
- 제공사·모델명·max_tokens·temperature·reasoning_effort·단가는 configs 에서 읽는다. 코드에 하드코딩하지 않는다.
- API 키는 brag.settings.require 로만 읽는다.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from brag.runtime import RETRY_MIN_REMAINING_S, Deadline, call_with_retry
from brag.schemas import LLMCall

Purpose = Literal["generate", "rewrite", "rerank", "judge", "other"]
TOKENS_PER_PRICE_UNIT = 1_000_000  # pricing 단가는 USD / 1M tokens (configs/base.yaml)
MAX_ERROR_CHARS = 200
UNSET = {"", "TBD", None}


@dataclass
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    model: str


class Backend(Protocol):
    """제공사별 호출 1회. timeout_s 안에 끝내지 못하면 예외를 던진다."""

    def complete(
        self,
        *,
        model: str,
        system: str | None,
        user: str,
        max_tokens: int,
        temperature: float | None,  # None 이면 제공사 기본값 (인자를 보내지 않음)
        seed: int | None,
        timeout_s: float,
        reasoning_effort: str | None = None,  # None 이면 제공사 기본값 (인자를 보내지 않음)
    ) -> Completion: ...


class AnthropicBackend:
    def __init__(self) -> None:
        import anthropic

        from brag.settings import require

        self._client = anthropic.Anthropic(api_key=require("ANTHROPIC_API_KEY"), max_retries=0)

    def complete(
        self,
        *,
        model,
        system,
        user,
        max_tokens,
        temperature,
        seed,
        timeout_s,
        reasoning_effort=None,
    ):
        # anthropic==2.5.0 의 messages.create 에는 temperature·seed 인자가 없다 (고정 SDK 확인).
        # reasoning_effort 는 OpenAI 전용이라 여기서는 쓰지 않는다.
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": user}],
            "timeout": timeout_s,
        }
        if system:
            kwargs["system"] = system
        msg = self._client.messages.create(**kwargs)
        text = "".join(getattr(b, "text", "") for b in msg.content if b.type == "text")
        return Completion(
            text=text,
            input_tokens=msg.usage.input_tokens or 0,
            output_tokens=msg.usage.output_tokens or 0,
            model=msg.model or model,
        )


class OpenAIBackend:
    def __init__(self) -> None:
        import openai

        from brag.settings import require

        self._client = openai.OpenAI(api_key=require("OPENAI_API_KEY"), max_retries=0)

    def complete(
        self,
        *,
        model,
        system,
        user,
        max_tokens,
        temperature,
        seed,
        timeout_s,
        reasoning_effort=None,
    ):
        messages = [{"role": "system", "content": system}] if system else []
        messages.append({"role": "user", "content": user})
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_completion_tokens": max_tokens,  # 추론 모델은 내부 추론 토큰도 이 한도에 포함
            "seed": seed,
            "timeout": timeout_s,
        }
        # gpt-6-luna 등 일부 모델은 temperature 기본값(1) 외에는 400 오류 -> 설정이 null 이면 보내지 않는다
        if temperature is not None:
            kwargs["temperature"] = temperature
        # 추론 강도 (gpt-6-luna: none·low·medium·high·xhigh, minimal 은 400). 기본값은 medium 수준으로 실측됨
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort
        resp = self._client.chat.completions.create(**kwargs)
        usage = resp.usage
        return Completion(
            text=resp.choices[0].message.content or "",
            input_tokens=(usage.prompt_tokens if usage else 0) or 0,
            output_tokens=(usage.completion_tokens if usage else 0) or 0,
            model=resp.model or model,
        )


class FakeBackend:
    """테스트·오프라인 점검용. 정해진 응답(또는 예외)을 순서대로 돌려준다. 토큰은 글자 수로 근사."""

    def __init__(self, replies: list[str | Exception] | Callable[[str], str]) -> None:
        self.replies = replies
        self.calls: list[str] = []

    def complete(
        self,
        *,
        model,
        system,
        user,
        max_tokens,
        temperature,
        seed,
        timeout_s,
        reasoning_effort=None,
    ):
        self.calls.append(user)
        if callable(self.replies):
            reply: str | Exception = self.replies(user)
        else:
            reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Completion(text=reply, input_tokens=len(user), output_tokens=len(reply), model=model)


BACKENDS: dict[str, Callable[[], Backend]] = {
    "anthropic": AnthropicBackend,
    "openai": OpenAIBackend,
}


def cost_usd(
    pricing: Mapping[str, Any], model: str, input_tokens: int, output_tokens: int
) -> float:
    """단가가 없는 모델은 0. 실제 호출(LLMClient)은 단가가 없으면 시작하지 않으므로,
    0 은 가짜 백엔드(token_source='estimated') 기록에서만 나온다. 단가 기입은 configs pricing.models."""
    price = (pricing.get("models") or {}).get(model)
    if not price:
        return 0.0
    return (
        input_tokens * float(price["input"]) + output_tokens * float(price["output"])
    ) / TOKENS_PER_PRICE_UNIT


class LLMClient:
    """설정(generation·pricing·max_retries·seed)에 따라 호출하고 모든 시도를 LLMCall 로 남긴다."""

    def __init__(self, cfg: Mapping[str, Any], backend: Backend | None = None) -> None:
        gen = cfg["generation"]
        self.model: str = gen["model"]
        self.max_tokens = int(gen["max_output_tokens"])
        temp = gen.get("temperature")
        self.temperature: float | None = None if temp is None else float(temp)
        self.seed = cfg.get("seed")
        self.reasoning_effort: str | None = gen.get("reasoning_effort")
        # 호출 목적(purpose)별 추론 강도 덮어쓰기 (예: {rewrite: low, generate: high}). 없으면 reasoning_effort
        self.effort_by_purpose: dict[str, str] = dict(gen.get("reasoning_effort_by_purpose") or {})
        self.max_retries = int(cfg.get("max_retries", 1))
        # 남은 시간이 이 값 미만이면 재시도하지 않는다(runtime.retry_min_remaining_s, 0 이하면 끔)
        self.retry_min_remaining_s = float(
            (cfg.get("runtime") or {}).get("retry_min_remaining_s", RETRY_MIN_REMAINING_S)
        )
        self.pricing: Mapping[str, Any] = cfg.get("pricing") or {}
        if backend is None:
            provider = gen.get("provider")
            if provider in UNSET or self.model in UNSET:
                raise ValueError(
                    "configs generation.provider / generation.model 이 정해지지 않았습니다 (TBD)."
                )
            if provider not in BACKENDS:
                raise ValueError(f"지원하지 않는 generation.provider: {provider}")
            # 단가가 없으면 비용이 0 으로 기록돼 '무료 호출'과 구분되지 않는다 -> 실제 호출은 단가 필수
            if not (self.pricing.get("models") or {}).get(self.model):
                raise ValueError(
                    f"configs pricing.models 에 '{self.model}' 단가(input·output, USD/1M)가 없습니다."
                )
            backend = BACKENDS[provider]()
        self.backend = backend

    def complete(
        self,
        user: str,
        deadline: Deadline,
        *,
        system: str | None = None,
        purpose: Purpose = "generate",
    ) -> tuple[str, list[LLMCall]]:
        """(응답 텍스트, 이번 호출의 LLMCall 목록) 반환. 실패하면 기록을 붙인 LLMError 를 던진다."""
        calls: list[LLMCall] = []
        started: dict[int, float] = {}
        tokens: dict[int, int] = {}  # 시도 번호 → Deadline 진행 중 호출 표지
        effort = self.effort_by_purpose.get(purpose, self.reasoning_effort)

        def attempt(remaining_s: float) -> Completion:
            n = len(started)
            started[n] = time.perf_counter()
            # 진행 중 호출 표시(시간 초과 때 사용량 미확정으로 기록). 끝난 호출 기록과 같은 잠금에서만 지운다(finish_call)
            tokens[n] = deadline.begin_call(purpose)
            return self.backend.complete(
                model=self.model,
                system=system,
                user=user,
                max_tokens=self.max_tokens,
                temperature=self.temperature,
                seed=self.seed,
                reasoning_effort=effort,
                timeout_s=max(remaining_s, 0.001),
            )

        def on_error(n: int, exc: BaseException) -> None:
            t0 = started.get(n, time.perf_counter())
            failed = LLMCall(
                model=self.model,
                purpose=purpose,
                latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                attempt=n,
                error=f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS],
            )
            calls.append(failed)
            tok = tokens.pop(n, None)
            if tok is not None:
                deadline.finish_call(tok, failed)
            else:
                deadline.record_call(failed)

        try:
            comp, n = call_with_retry(
                attempt,
                deadline,
                self.max_retries,
                on_error,
                min_retry_remaining_s=self.retry_min_remaining_s,
            )
        except Exception as exc:
            raise LLMError(exc, calls) from exc
        done = LLMCall(
            model=comp.model,
            purpose=purpose,
            input_tokens=comp.input_tokens,
            output_tokens=comp.output_tokens,
            # 단가는 설정한 모델명으로 찾는다. API 가 돌려주는 이름(comp.model)은 날짜가 붙은
            # 세부 버전일 수 있어(예: gpt-4o-2024-08-06) 단가표와 맞지 않는다.
            cost_usd=cost_usd(self.pricing, self.model, comp.input_tokens, comp.output_tokens),
            latency_ms=round((time.perf_counter() - started[n]) * 1000, 1),
            attempt=n,
            token_source="estimated" if isinstance(self.backend, FakeBackend) else "measured",
        )
        calls.append(done)
        tok = tokens.pop(n, None)
        if tok is not None:
            deadline.finish_call(tok, done)
        else:
            deadline.record_call(done)
        return comp.text, calls


class LLMError(Exception):
    """LLM 호출 실패. 실패한 시도의 LLMCall 기록(calls)을 함께 전달한다."""

    def __init__(self, cause: BaseException, calls: list[LLMCall]) -> None:
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.cause = cause
        self.calls = calls

    @property
    def is_timeout(self) -> bool:
        return (
            isinstance(self.cause, TimeoutError) or "timeout" in type(self.cause).__name__.lower()
        )
