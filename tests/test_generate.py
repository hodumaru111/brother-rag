"""LLM 클라이언트·프롬프트·근거 기반 생성 테스트 (가짜 LLM, 네트워크·API 키 없음)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from brag.config import load_config
from brag.generate.generator import (
    INSUFFICIENT_TOKEN,
    generate_answer,
    is_not_found_only,
    parse_citations,
    strip_citation_marks,
)
from brag.generate.llm import FakeBackend, LLMClient, LLMError, cost_usd
from brag.generate.prompt import DOCUMENT_TAG_NOTE, NO_MODEL_LABEL, build_prompt, load_template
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
def test_cost_uses_configured_model_when_api_returns_dated_name():
    class DatedBackend(FakeBackend):
        def complete(self, **kw):
            comp = super().complete(**kw)
            comp.model = f"{comp.model}-2026-01-01"  # API 가 세부 버전명을 돌려주는 경우
            return comp

    client = LLMClient(_cfg(**{MODEL: {"input": 1.0, "output": 2.0}}), backend=DatedBackend(["ok"]))
    _, calls = client.complete("질문", Deadline(5))
    assert calls[0].model == f"{MODEL}-2026-01-01"  # 기록은 실제 응답 모델명
    assert calls[0].cost_usd > 0  # 단가는 설정 모델명으로 찾음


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


@pytest.mark.parametrize("field", ["provider", "model"])
def test_unset_provider_or_model_fails_fast(field):
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["generation"] = {**cfg["generation"], field: "TBD"}
    with pytest.raises(ValueError, match="TBD"):
        LLMClient(cfg)


def test_base_config_generation_is_priced():
    """configs/base.yaml 의 생성 모델에는 단가·기준일·출처가 있어야 한다 (비용 0 과 미등록 구분)."""
    cfg = load_config("configs/base.yaml")
    gen, pricing = cfg["generation"], cfg["pricing"]
    assert gen["provider"] in {"openai", "anthropic"} and gen["model"] not in {"", "TBD"}
    assert pricing["models"][gen["model"]]["input"] > 0
    assert pricing["as_of"] != "YYYY-MM-DD" and pricing["source"].startswith("https://")


class _CapturingCompletions:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    def create(self, **kwargs):
        from types import SimpleNamespace as NS

        self.kwargs = kwargs
        usage = NS(prompt_tokens=3, completion_tokens=2)
        return NS(choices=[NS(message=NS(content="ok"))], usage=usage, model=kwargs["model"])


@pytest.mark.parametrize(("temperature", "sent"), [(None, False), (0, True)])
def test_openai_temperature_omitted_when_null(monkeypatch, temperature, sent):
    """gpt-6-luna 는 temperature=0 을 400 으로 거부 -> 설정이 null 이면 인자를 보내지 않는다."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    cfg = _cfg(**{MODEL: {"input": 1.0, "output": 2.0}})
    cfg["generation"] = {**cfg["generation"], "provider": "openai", "temperature": temperature}
    client = LLMClient(cfg)
    fake = _CapturingCompletions()
    client.backend._client = type("C", (), {"chat": type("Ch", (), {"completions": fake})})()
    assert client.complete("q", Deadline(5))[0] == "ok"
    assert ("temperature" in fake.kwargs) is sent
    assert fake.kwargs["seed"] == cfg["seed"]


@pytest.mark.parametrize("effort", [None, "none", "low"])
def test_openai_reasoning_effort_from_config(monkeypatch, effort):
    """추론 강도는 configs generation.reasoning_effort. null 이면 인자를 보내지 않는다 (제공사 기본값)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    cfg = _cfg(**{MODEL: {"input": 1.0, "output": 2.0}})
    cfg["generation"] = {**cfg["generation"], "provider": "openai", "reasoning_effort": effort}
    client = LLMClient(cfg)
    fake = _CapturingCompletions()
    client.backend._client = type("C", (), {"chat": type("Ch", (), {"completions": fake})})()
    client.complete("q", Deadline(5))
    assert fake.kwargs.get("reasoning_effort") == effort
    assert ("reasoning_effort" in fake.kwargs) is (effort is not None)


def test_reasoning_effort_by_purpose_overrides_default(monkeypatch):
    """generation.reasoning_effort_by_purpose: 호출 목적별 추론 강도 (예: 질문 분해 low, 생성 high)."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    cfg = _cfg(**{MODEL: {"input": 1.0, "output": 2.0}})
    cfg["generation"] = {
        **cfg["generation"],
        "provider": "openai",
        "reasoning_effort": "medium",
        "reasoning_effort_by_purpose": {"rewrite": "low", "generate": "high"},
    }
    client = LLMClient(cfg)
    fake = _CapturingCompletions()
    client.backend._client = type("C", (), {"chat": type("Ch", (), {"completions": fake})})()
    for purpose, want in (("rewrite", "low"), ("generate", "high"), ("other", "medium")):
        client.complete("q", Deadline(5), purpose=purpose)
        assert fake.kwargs.get("reasoning_effort") == want


def test_base_config_reasoning_effort_is_supported_value():
    """gpt-6-luna 실측 지원 값만 (minimal 은 400)."""
    effort = load_config("configs/base.yaml")["generation"]["reasoning_effort"]
    assert effort in {None, "none", "low", "medium", "high", "xhigh"}


def test_cost_without_price_is_zero():
    assert cost_usd({"models": {}}, "unknown", 100, 100) == 0.0


@pytest.mark.parametrize(
    ("provider", "env"), [("anthropic", "ANTHROPIC_API_KEY"), ("openai", "OPENAI_API_KEY")]
)
def test_sdk_internal_retries_disabled(monkeypatch, provider, env):
    """재시도는 call_with_retry 한 곳에서만 — SDK 자체 재시도가 켜져 있으면 기록이 어긋난다."""
    monkeypatch.setenv(env, "test-key-not-real")
    cfg = _cfg(**{MODEL: {"input": 1.0, "output": 2.0}})
    cfg["generation"]["provider"] = provider
    client = LLMClient(cfg)
    assert client.backend._client.max_retries == 0


def test_real_provider_requires_price(monkeypatch):
    """단가가 없으면 비용 0 이 '무료'와 구분되지 않으므로 실제 호출은 시작하지 않는다."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    cfg = _cfg()  # pricing.models 비어 있음
    cfg["generation"]["provider"] = "openai"
    with pytest.raises(ValueError, match="단가"):
        LLMClient(cfg)


# ───────────── 프롬프트 ─────────────
@pytest.mark.parametrize("version", ["v1", "v2", "v4", "v5", "v6", "v7", "v8", "v9", "v10"])
def test_prompt_filled(version):
    p = build_prompt(version, Q, ["MFC-L2805DW"], CHUNKS)
    assert "<!--" not in p and "{" not in p
    assert ("질문의 모델: MFC-L2805DW" in p) or ("질문 모델: MFC-L2805DW" in p)  # v10 은 압축 표기
    assert "[1] 소비 전력 / 사양\n[적용 모델] MFC-L2805DW\n피크 약 920 W\n대기 약 50 W" in p
    assert "[2] 전원\n" in p
    assert p.rstrip().endswith(Q)
    assert f'"{INSUFFICIENT_TOKEN}"' in load_template(version)


def test_prompt_v2_rules():
    """v2: 묻는 값이 없으면 전체 거부(대체·추정 금지), 복합 질문은 항목별, 과도한 거부 방지 (PR #65 합의)."""
    t = load_template("v2")
    # v1 규칙 5(무조건 부분 답변) 제거
    assert "일부만 답할 수 있으면 답할 수 있는 부분만 답하고" not in t
    assert "계산·추정하거나 대신 답하지 않는다" in t
    assert "여러 항목을 함께 물을 때" in t and "설명서에서 확인되지 않습니다" in t
    # 근거가 없는 항목 안내 문구는 거부 토큰과 달라야 한다 (섞이면 generator 가 format 오류로 처리)
    assert INSUFFICIENT_TOKEN not in "설명서에서 확인되지 않습니다"


def test_prompt_v4_keeps_v2_rules_and_adds_three():
    """v4 = v2 규칙 그대로 + B 제안 3개(직접 쓴 근거만 인용, 수치·단위 그대로, 간결하게)."""
    v2 = load_template("v2")
    v4 = load_template("v4")
    v2_rules = [ln for ln in v2.splitlines() if ln[:2] in {"1.", "2.", "4.", "5."}]
    assert len(v2_rules) == 4 and all(r in v4 for r in v2_rules)
    assert "3. 모든 주장 끝에 [근거 번호]를 붙인다. 답변에 직접 사용한 근거만 인용한다." in v4
    assert "수치와 단위가 있으면 그대로 옮긴다" in v4
    assert "묻지 않은 부가 설명을 덧붙이지 않는다" in v4


def test_prompt_v5_keeps_v4_rules_and_adds_model_list_rules():
    """v5 = v4 규칙 1~7 그대로 + 적용 모델 목록에 없으면 '해당 없음'(8), 비교 판정(9). 자체 평가 #79."""
    v4 = load_template("v4")
    v5 = load_template("v5")
    v4_rules = [ln for ln in v4.splitlines() if ln[:2] in {f"{i}." for i in range(1, 8)}]
    assert len(v4_rules) == 7 and all(r in v5 for r in v4_rules)
    assert "8. " in v5 and "해당 기능(항목)이 없습니다" in v5
    assert "적용 모델 목록 자체가 근거에 없으면 이 규칙을 쓰지 않는다" in v5  # 언급 없음 ≠ 미지원
    assert "모델에 따라 다릅니다" in v5  # 공통 목록은 특정 모델의 지원 근거가 아님 (단정 오답 방지)
    assert "9. 두 모델을 비교" in v5
    # '해당 기능이 없습니다' 는 정상 거부(못 찾음) 판정에 걸리지 않는 답변이어야 한다
    assert not is_not_found_only("이 모델에는 해당 기능(항목)이 없습니다.")


def test_verify_v2_keeps_v1_rules_and_matches_v5():
    v1 = load_template("verify_v1")
    v2 = load_template("verify_v2")
    v1_rules = [ln for ln in v1.splitlines() if ln[:2] in {f"{i}." for i in range(1, 7)}]
    assert len(v1_rules) == 6 and all(r in v2 for r in v1_rules)
    assert "해당 기능(항목)이 없습니다" in v2 and "8. 두 모델 비교" in v2
    # llm_steps.verify 가 넘기는 인자로 채워져야 한다 (중괄호 실수는 첫 검증 호출에서야 터진다)
    filled = v2.format(question="Q", models="M", context="C", draft="D")
    assert "{" not in filled and filled.rstrip().endswith("D")


def test_v5_experiment_config_changes_only_prompts():
    cfg = load_config("configs/experiments/B_hybrid_minmax_rerank_v5_k8_llm.yaml")
    base = load_config("configs/experiments/B_hybrid_minmax_rerank_v4_k8_llm.yaml")
    assert cfg["generation"]["prompt_version"] == "v5"
    assert cfg["optimization"]["verify"] == {
        **base["optimization"]["verify"],
        "prompt": "verify_v2",
    }
    assert cfg["optimization"]["verify"]["enabled"] is True
    assert cfg["retrieval"] == base["retrieval"]  # 한 번에 한 변수: 프롬프트만
    assert {k: v for k, v in cfg["generation"].items() if k != "prompt_version"} == {
        k: v for k, v in base["generation"].items() if k != "prompt_version"
    }


def test_v4_experiment_config():
    cfg = load_config("configs/experiments/B_hybrid_minmax_rerank_v4.yaml")
    base = load_config("configs/experiments/B_hybrid_minmax_rerank.yaml")
    assert cfg["generation"]["prompt_version"] == "v4"
    assert cfg["retrieval"] == base["retrieval"]  # 프롬프트만 다르다 (한 번에 한 변수)


def test_base_config_uses_prompt_v2():
    assert load_config("configs/base.yaml")["generation"]["prompt_version"] == "v2"


def test_prompt_marks_document_level_tags():
    """v0 문서 단위 태깅은 모델별 내용 보증이 아님을 프롬프트에 표시 (#22 리뷰 3)."""
    doc_tagged = CHUNKS[0].model_copy(update={"model_tag_source": "document"})
    p = build_prompt("v1", Q, ["MFC-L2805DW"], [doc_tagged, CHUNKS[1]])
    assert f"[적용 모델] MFC-L2805DW {DOCUMENT_TAG_NOTE}\n" in p
    assert p.count(DOCUMENT_TAG_NOTE) == 1  # section 태깅 청크에는 붙지 않음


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


@pytest.mark.parametrize(
    "reply",
    [
        INSUFFICIENT_TOKEN,
        f"**{INSUFFICIENT_TOKEN}**\n",
        f"`{INSUFFICIENT_TOKEN}`.",
        f" \n{INSUFFICIENT_TOKEN}\n",
    ],
)
def test_insufficient_reply(reply):
    res, _ = _gen([reply])
    assert res.status == Status.INSUFFICIENT_EVIDENCE and res.llm_calls


@pytest.mark.parametrize(
    "reply",
    [
        f"{INSUFFICIENT_TOKEN}\n피크 소비 전력은 약 920 W입니다 [1].",  # 토큰 + 실제 답변
        f"{INSUFFICIENT_TOKEN}\n다만 일반적으로는 900 W 정도입니다.",
        f"피크 소비 전력은 약 920 W입니다 [1]. {INSUFFICIENT_TOKEN}",
        "",
        "  \n ",
    ],
)
def test_mixed_or_empty_reply_is_format_error(reply):
    """거부 토큰 단독이 아니면 정상 거부로 세지 않는다 (잘못된 거부가 false_refusal 로 잡히지 않게, #22 리뷰 1)."""
    res, _ = _gen([reply])
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "format"
    assert res.answer == "" and res.citations == []


@pytest.mark.parametrize(
    "reply",
    [
        "설명서에서 확인되지 않습니다. [1]",  # 거부 토큰 대신 안내 문구로만 답함 (모의 100문항 P-095 유형)
        "설명서에서 확인되지 않습니다.",  # 인용 없음
        "- A: 설명서에서 확인되지 않습니다.\n- B: 설명서에서 확인되지 않습니다. [2]",
        "해당 정보는 찾을 수 없습니다. 두 모델을 비교하는 근거가 없습니다.",
    ],
)
def test_not_found_only_answer_is_refusal(reply):
    """모든 문장이 '못 찾음' 표현이면 아무 항목에도 답하지 않은 것 → 정상 거부 (False Answer 방지)."""
    res, _ = _gen([reply])
    assert res.status == Status.INSUFFICIENT_EVIDENCE and res.error_stage == "not_found_answer"
    assert res.answer == "" and res.citations == [] and res.llm_calls


@pytest.mark.parametrize(
    "reply",
    [
        "피크는 약 920 W입니다 [1]. 대기 전력은 설명서에서 확인되지 않습니다.",  # 복합: 일부 항목 답함
        "아니요. 이 모델은 설명서에서 확인되지 않습니다 [1].",  # "아니요" 는 답의 일부
        "- A: 920 W [1]\n- B: 설명서에서 확인되지 않습니다.",
        "용지가 확인되지 않으면 용지함을 다시 끼우세요 [1].",  # 조건절의 '확인되지 않' 은 답변
        "토너를 찾을 수 없다는 메시지가 뜨면 카트리지를 다시 장착하세요 [2].",
    ],
)
def test_partial_not_found_stays_answered(reply):
    res, _ = _gen([reply])
    assert res.status == Status.ANSWERED and res.citations


@pytest.mark.parametrize(
    "reply",
    ["설명서에서 확인되지 않습니다 [9].", "- A: 확인되지 않습니다 [1]\n- B: 찾을 수 없습니다 [3]"],
)
def test_not_found_with_out_of_range_citation_is_error(reply):
    """'못 찾음' 문장이어도 넣지 않은 근거 번호를 인용하면 정상 거부가 아니라 인용 오류 (#73 B 리뷰)."""
    res, _ = _gen([reply])  # 근거 2개
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "citation"


@pytest.mark.parametrize("reply", ["A는 920 W [1]. B는 50 W [99].", "A [1, 3]. B [2]."])
def test_any_invalid_citation_number_is_error(reply):
    """넣지 않은 근거 번호가 하나라도 있으면 그 답변을 내보내지 않는다 (#22 리뷰 2)."""
    res, _ = _gen([reply])  # 근거 2개
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "citation"
    assert "근거 2개" in res.error_message and res.citations == []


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


def test_prompt_v6_keeps_v5_rules_and_adds_dual_citation():
    """v6 = v5 규칙 1~9 그대로 + 규칙 10(가이드·설명서에 같은 절차면 둘 다 인용). 자체 평가 #84."""
    v5 = load_template("v5")
    v6 = load_template("v6")
    v5_rules = [ln for ln in v5.splitlines() if ln[:2] in {f"{i}." for i in range(1, 10)}]
    assert len(v5_rules) == 9 and all(r in v6 for r in v5_rules)
    assert "10. " in v6 and "빠른 설정 가이드" in v6 and "온라인 사용자 설명서" in v6
    assert "두 근거를 모두 인용한다" in v6


def test_verify_v3_keeps_v2_rules_and_matches_v6():
    v2 = load_template("verify_v2")
    v3 = load_template("verify_v3")
    v2_rules = [ln for ln in v2.splitlines() if ln[:2] in {f"{i}." for i in range(1, 9)}]
    assert len(v2_rules) == 8 and all(r in v3 for r in v2_rules)
    assert "9. " in v3 and "두 근거를 모두 인용한다" in v3
    filled = v3.format(question="Q", models="M", context="C", draft="D")
    assert "{" not in filled and filled.rstrip().endswith("D")


def test_qsg_document_titles_match_v6_wording():
    """규칙 10 이 가리키는 문서 이름이 실제 근거 제목(manifest title)에 들어 있어야 한다."""
    import json

    titles = [
        d["title"]
        for d in json.loads(open("data/manifest.json", encoding="utf-8").read())["documents"]
    ]
    assert any(t.startswith("빠른 설정 가이드") for t in titles)
    assert any(t.startswith("온라인 사용자 설명서") for t in titles)


def test_prompt_v7_keeps_v6_rules_and_adds_no_evidence_rule():
    """v7 = v6 규칙 1~10 그대로 + 규칙 11('설명서로 알 수 있나요' 인데 정보가 없으면 거부 토큰만). #85."""
    v6 = load_template("v6")
    v7 = load_template("v7")
    v6_rules = [ln for ln in v6.splitlines() if ln.split(". ")[0] in {str(i) for i in range(1, 11)}]
    assert len(v6_rules) == 10 and all(r in v7 for r in v6_rules)
    assert "11. 질문 전체가" in v7 and "규칙 5를 따른다" in v7
    assert "11. " in v7 and '정확히 "INSUFFICIENT_EVIDENCE" 한 줄만' in v7
    assert '규칙 8의 "해당 기능 없음"은 이 경우가 아니다' in v7  # 근거 있는 '기능 없음' 답과 구분


def test_verify_v4_keeps_v3_rules():
    v3 = load_template("verify_v3")
    v4 = load_template("verify_v4")
    v3_rules = [ln for ln in v3.splitlines() if ln.split(". ")[0] in {str(i) for i in range(1, 10)}]
    assert len(v3_rules) == 9 and all(r in v4 for r in v3_rules)
    assert "10. " in v4 and "INSUFFICIENT_EVIDENCE" in v4
    filled = v4.format(question="Q", models="M", context="C", draft="D")
    assert "{" not in filled and filled.rstrip().endswith("D")


def test_v7_experiment_config_changes_only_prompts():
    v6 = load_config("configs/experiments/B_hybrid_minmax_rerank_v6_k8_llm.yaml")
    v7 = load_config("configs/experiments/B_hybrid_minmax_rerank_v7_k8_llm.yaml")
    assert (
        v7["generation"]["prompt_version"] == "v7"
        and v7["optimization"]["verify"]["prompt"] == "verify_v4"
    )
    assert v7["retrieval"] == v6["retrieval"]
    assert {k: v for k, v in v7["optimization"].items() if k != "verify"} == {
        k: v for k, v in v6["optimization"].items() if k != "verify"
    }


def test_cite_repair_v1_template_fills():
    t = load_template("cite_repair_v1")
    filled = t.format(question="Q", models="M", context="C", draft="D")
    assert "{" not in filled and filled.rstrip().endswith("D") and '"INSUFFICIENT_EVIDENCE"' in t


def test_prompt_v8_keeps_v7_rules_and_adds_spec_rule():
    v7 = load_template("v7")
    v8 = load_template("v8")
    v7_rules = [ln for ln in v7.splitlines() if ln.split(". ")[0] in {str(i) for i in range(1, 12)}]
    assert len(v7_rules) == 11 and all(r in v8 for r in v7_rules)
    assert (
        "12. " in v8
        and "사양표·사양 항목" in v8
        and "#88" in Path("src/brag/generate/prompts/v8.md").read_text(encoding="utf-8")
    )


def test_prompt_v9_keeps_v8_rules_and_restores_88_conditions():
    v8 = load_template("v8")
    v9 = load_template("v9")
    keep = [ln for ln in v8.splitlines() if ln.split(". ")[0] in {str(i) for i in range(1, 12)}]
    assert len(keep) == 11 and all(r in v9 for r in keep)
    r12 = next(ln for ln in v9.splitlines() if ln.startswith("12. "))
    assert "모델·단위·조건" in r12 and "사실마다(모델마다)" in r12 and "사양표·사양 항목" in r12


def test_prompt_v10_is_compact_and_keeps_core_rules():
    v8 = load_template("v8")
    v10 = load_template("v10")
    rules = lambda t: t[: t.index("[근거]\n{context}")]  # noqa: E731
    assert len(rules(v10)) < len(rules(v8)) * 0.5  # 규칙 압축 (토큰 효율 #106)
    for must in (
        "INSUFFICIENT_EVIDENCE",
        "[근거 번호]",
        "적용 모델",
        "이 모델에는 해당 기능이 없습니다",
    ):
        assert must in v10
    assert v10.count('"INSUFFICIENT_EVIDENCE"') == 2  # 값 없음·'알 수 있나요' 두 거부 규칙


def test_keep_partial_answer_option():
    """확인된 서술 뒤에 '못 찾음'이 붙은 부분 답변: 기본은 거부(기존 동작), keep_partial 이면 답변으로 남는다."""
    partial = (
        "라벨은 수동 급지 슬롯 유형에 포함되지만, 여러 장 적재는 설명서에서 확인되지 않습니다. [1]"
    )
    res, _ = _gen([partial])
    assert res.status == Status.INSUFFICIENT_EVIDENCE and res.error_stage == "not_found_answer"
    client, _ = _client([partial])
    res = generate_answer(Q, CHUNKS, ["MFC-L2805DW"], Deadline(5), client, "v1", keep_partial=True)
    assert res.status == Status.ANSWERED and res.citations == ["laser_ko:p0622:0001"]
    # 확인된 서술이 없는 순수 '못 찾음'은 keep_partial 이어도 거부
    assert is_not_found_only("설명서에서 확인되지 않습니다.", keep_partial=True)
    assert not is_not_found_only(strip_citation_marks(partial), keep_partial=True)
    assert is_not_found_only(strip_citation_marks(partial))


# ── 핵심 값 없음 거부 (generation.refuse_core_not_found) ──
from brag.generate.generator import is_core_not_found  # noqa: E402


def test_core_not_found_value_question_with_related_info():
    q = "USB 메모리 용량은 최대 몇 GB까지인가요?"
    a = "최대 인식 용량(GB)은 설명서에서 확인되지 않습니다. 지원 형식은 FAT32입니다."
    assert is_core_not_found(q, a)


def test_core_not_found_keeps_answer_when_first_sentence_answers():
    q = "USB 메모리 용량은 최대 몇 GB까지인가요?"
    assert not is_core_not_found(q, "최대 32GB까지 인식합니다. 형식은 FAT32입니다.")


def test_core_not_found_skips_multi_part_and_non_value_questions():
    a = "A는 설명서에서 확인되지 않습니다. B는 10초입니다."
    assert not is_core_not_found("A는 몇 초이고, B는 몇 초인가요?", a)
    assert not is_core_not_found("A와 B를 각각 몇 초인지 알려 주세요.", a)
    assert not is_core_not_found("이 설정은 어디에서 바꾸나요?", a)


def test_core_not_found_skips_list_answers():
    q = "최대 용량은 몇 GB인가요?"
    assert not is_core_not_found(
        q, "- 최대 용량: 설명서에서 확인되지 않습니다.\n- 형식: FAT32입니다."
    )
