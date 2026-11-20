"""LLM 클라이언트·프롬프트·근거 기반 생성 테스트 (가짜 LLM, 네트워크·API 키 없음)."""

from __future__ import annotations

from datetime import datetime

import pytest

from brag.config import load_config
from brag.generate.generator import (
    INSUFFICIENT_TOKEN,
    generate_answer,
    parse_citations,
    strip_citation_marks,
)
from brag.generate.llm import FakeBackend, LLMClient, LLMError, cost_usd
from brag.generate.prompt import NO_MODEL_LABEL, build_prompt, load_template
from brag.runtime import Deadline
from brag.schemas import Chunk, Status

MODEL = "fake-model"
Q = "MFC-L2805DW의 피크 소비 전력은 얼마입니까?"


def _cfg(**pricing_models):
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["generation"] = {**cfg["generation"], "model": MODEL}
    cfg["pricing"] = {"as_of": "2026-11-20", "source": "test", "models": pricing_models}
    return cfg


def _client(replies, **pricing_models) -> tuple[LLMClient, FakeBackend]:
    backend = FakeBackend(replies)
    return LLMClient(_cfg(**pricing_models), backend=backend), backend


def _chunk(cid: str, title: str, text: str, models=("MFC-L2805DW",), section=None) -> Chunk:
    doc = cid.split(":")[0]
    page = int(cid.split(":")[1][1:])
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="laser_manual",
        applicable_models=list(models),
        model_tag_source="section",
        title=title,
        section=section,
        page_start=page,
        page_end=page,
        source_url="",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text=text,
    )


CHUNKS = [
    _chunk("laser_ko:p0622:0001", "소비 전력", "피크   약 920 W\n\n\n대기 약 50 W", section="사양"),
    _chunk("laser_ko:p0621:0003", "전원", "전원 코드를 연결한다."),
]


class Http503(Exception):
    status_code = 503


# ───────────── LLMClient ─────────────
def test_success_records_tokens_and_cost():
    client, _ = _client(["답 [1]"], **{MODEL: {"input": 1.0, "output": 2.0}})
    text, calls = client.complete("질문", Deadline(5))
    assert text == "답 [1]"
    assert len(calls) == 1
    c = calls[0]
    assert (c.model, c.purpose, c.attempt, c.error) == (MODEL, "generate", 0, None)
    assert c.input_tokens == 2 and c.output_tokens == 5
    assert c.cost_usd == pytest.approx((2 * 1.0 + 5 * 2.0) / 1_000_000)


def test_retry_once_on_network_error_and_record_both_attempts():
    client, backend = _client([ConnectionError("reset"), "ok"])
    text, calls = client.complete("q", Deadline(5))
    assert text == "ok" and len(backend.calls) == 2
    assert [c.attempt for c in calls] == [0, 1]
    assert calls[0].error.startswith("ConnectionError") and calls[1].error is None
    assert calls[0].input_tokens == 0  # 실패한 시도는 토큰 0, 하지만 기록은 남음


def test_retry_on_5xx():
    client, _ = _client([Http503("busy"), "ok"])
    assert client.complete("q", Deadline(5))[0] == "ok"


def test_no_retry_on_client_error():
    client, backend = _client([ValueError("bad request"), "never"])
    with pytest.raises(LLMError) as ei:
        client.complete("q", Deadline(5))
    assert len(backend.calls) == 1 and len(ei.value.calls) == 1


def test_at_most_one_retry():
    client, backend = _client([ConnectionError("a"), ConnectionError("b"), "never"])
    with pytest.raises(LLMError) as ei:
        client.complete("q", Deadline(5))
    assert len(backend.calls) == 2
    assert [c.attempt for c in ei.value.calls] == [0, 1]


def test_expired_deadline_is_timeout():
    client, backend = _client(["never"])
    d = Deadline(0)
    with pytest.raises(LLMError) as ei:
        client.complete("q", d)
    assert ei.value.is_timeout and backend.calls == []


def test_unset_provider_or_model_fails_fast():
    cfg = load_config("configs/experiments/smoke.yaml")  # provider·model = TBD
    with pytest.raises(ValueError, match="TBD"):
        LLMClient(cfg)


def test_cost_without_price_is_zero():
    assert cost_usd({"models": {}}, "unknown", 100, 100) == 0.0


@pytest.mark.parametrize(
    ("provider", "env"), [("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY")]
)
def test_sdk_internal_retries_disabled(monkeypatch, provider, env):
    """재시도는 call_with_retry 한 곳에서만 — SDK 자체 재시도가 켜져 있으면 기록이 어긋난다."""
    monkeypatch.setenv(env, "test-key-not-real")
    cfg = _cfg()
    cfg["generation"]["provider"] = provider
    client = LLMClient(cfg)
    assert client.backend._client.max_retries == 0


# ───────────── 프롬프트 ─────────────
def test_prompt_v1_filled():
    p = build_prompt("v1", Q, ["MFC-L2805DW"], CHUNKS)
    assert "<!--" not in p and "{" not in p
    assert "질문의 모델: MFC-L2805DW" in p
    assert "[1] 소비 전력 / 사양\n[적용 모델] MFC-L2805DW\n피크 약 920 W\n대기 약 50 W" in p
    assert "[2] 전원\n" in p
    assert p.rstrip().endswith(Q)
    assert INSUFFICIENT_TOKEN in load_template("v1")


def test_prompt_without_model():
    assert f"질문의 모델: {NO_MODEL_LABEL}" in build_prompt("v1", "용지 걸림 해결", [], CHUNKS)


# ───────────── 인용 파싱 ─────────────
def test_parse_citations():
    assert parse_citations("A [1]. B [2, 1]. C [9]. D [０]", 2) == [0, 1]
    assert strip_citation_marks("피크 전력은 약 920 W입니다 [1].\n대기 [1, 2] 전력") == (
        "피크 전력은 약 920 W입니다.\n대기 전력"
    )


# ───────────── generate_answer ─────────────
def _gen(replies, chunks=CHUNKS, deadline=None):
    client, backend = _client(replies)
    res = generate_answer(Q, chunks, ["MFC-L2805DW"], deadline or Deadline(5), client, "v1")
    return res, backend


def test_answered_with_citations():
    res, _ = _gen(["MFC-L2805DW의 피크 소비 전력은 약 920 W입니다 [1]."])
    assert res.status == Status.ANSWERED
    assert res.answer == "MFC-L2805DW의 피크 소비 전력은 약 920 W입니다."
    assert res.citations == ["laser_ko:p0622:0001"]
    assert len(res.llm_calls) == 1


def test_no_chunks_refuses_without_llm():
    res, backend = _gen(["never"], chunks=[])
    assert res.status == Status.INSUFFICIENT_EVIDENCE
    assert backend.calls == [] and res.llm_calls == []


@pytest.mark.parametrize("reply", [INSUFFICIENT_TOKEN, f"**{INSUFFICIENT_TOKEN}**\n", "  "])
def test_insufficient_reply(reply):
    res, _ = _gen([reply])
    assert res.status == Status.INSUFFICIENT_EVIDENCE and res.llm_calls


@pytest.mark.parametrize("reply", ["근거 없이 단정한 답변입니다.", "범위 밖 근거만 [7]"])
def test_answer_without_valid_citation_is_generation_error(reply):
    res, _ = _gen([reply])
    # 근거 없는 단정은 정상 거부가 아니라 오류로 기록
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "citation"
    assert res.llm_calls


def test_llm_failure_keeps_call_records():
    res, _ = _gen([ConnectionError("a"), ConnectionError("b")])
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "generate"
    assert [c.attempt for c in res.llm_calls] == [0, 1]


def test_deadline_exceeded_is_timeout():
    res, _ = _gen(["never"], deadline=Deadline(0))
    assert res.status == Status.TIMEOUT
