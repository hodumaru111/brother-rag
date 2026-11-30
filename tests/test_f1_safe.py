"""F1_SAFE(점검표가 근거 계약·Abstention 정책을 우선) 정책 동작·응답 계약 시험 — Mock 만 사용, 유료 호출 0.

배경: B 의 독립 평가에서 F1 점검표가 근거 없음 문항의 정상 거부를 7/8 → 1/8 로 떨어뜨렸다(F1 끔 7/8). 점검표 머리말이 프롬프트 규칙 3 의
'일부만 근거가 있을 때' 가지만 되풀이하고 '핵심 요구 전부에 근거가 없으면 INSUFFICIENT_EVIDENCE 한 줄' 가지를 빠뜨린 채 '빠짐없이 답에 반영'을 요구한다.

**이 시험은 코드 경로(프롬프트 구성·상태 변환·응답 계약)만 검증한다. 실제 LLM 이 정상 거부를 회복하는지는 유료 비교 전까지 입증되지 않았다.**
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from brag.completeness import CompletenessConfig
from brag.completeness.spec import HEADER, HEADER_SAFE, analyze_question, render_checklist
from brag.completeness.spec_ext import analyze_question_ext, render_checklist_ext
from brag.config import load_config
from brag.schemas import Status
from exp_day5 import experiment_plan as ep
from tests.test_generation_completeness import M1, A, B, on, run

ROOT = Path(__file__).resolve().parent.parent
ORIGINAL_HEADER = '[답변 점검표] 아래를 빠짐없이 답에 반영하세요. 근거에 적힌 값은 단위·측정 조건·각주와 함께 쓰고, 근거에 없는 항목만 "설명서에서 확인되지 않습니다"로 구분하세요. 근거에 없는 값은 만들지 마세요.'
Q_COMPOUND_NO_EVIDENCE = f"{M1}와 DCP-T830DW의 현재 시중 판매 가격을 각각 알려 주세요."
Q_PARTIAL = f"{M1}와 DCP-T830DW의 무게를 각각 알려 주세요."


def _on(safe, extended=False):
    gc = on(f1=True)
    gc["requirement_aware"]["safe"] = safe
    gc["requirement_aware"]["extended"] = extended
    return gc


# ───────────── 기존 F1 보존 ─────────────
def test_default_header_and_checklist_are_byte_identical_to_the_original_f1():
    assert HEADER == ORIGINAL_HEADER
    spec = analyze_question(Q_PARTIAL, [M1, "DCP-T830DW"], None)
    assert render_checklist(spec) == render_checklist(spec, safe=False)
    assert render_checklist(spec).splitlines()[0] == ORIGINAL_HEADER


def test_safe_off_pipeline_prompt_equals_the_f1_prompt():
    _, p_f1, tr_f1 = run(
        on(f1=True), Q_COMPOUND_NO_EVIDENCE, "INSUFFICIENT_EVIDENCE", chunks=(A, B)
    )
    _, p_off, tr_off = run(
        _on(False), Q_COMPOUND_NO_EVIDENCE, "INSUFFICIENT_EVIDENCE", chunks=(A, B)
    )
    assert p_off == p_f1 and "safe" not in tr_off["gc"] and "safe" not in tr_f1["gc"]


# ───────────── F1_SAFE 머리말(근거 계약 우선) ─────────────
def test_safe_header_states_the_evidence_contract_branches_and_priority():
    h = HEADER_SAFE
    assert "근거 계약(규칙 3)이 이 점검표보다 우선" in h
    assert (
        'INSUFFICIENT_EVIDENCE" 한 줄만' in h and "관련 일반 정보를 덧붙이지 마세요" in h
    )  # C: 핵심 요구 전부 근거 없음
    assert (
        "일부만 근거가 있으면 근거가 있는 항목만" in h
        and '"설명서에서 확인되지 않습니다"로만 표시' in h
    )  # B: 부분 답변 유지
    assert "전제가 근거와 다르면 근거의 사실로 바로잡으세요" in h  # D: 근거 있는 반박은 정상 답변
    assert "근거에 없는 값은 만들지 마세요" in h and "빠짐없이" not in h  # 완결성 압박 문구 제거
    assert "\n" not in h  # 한 줄(기존 렌더러·F1_EXT 가 머리말을 한 줄로 가정)


def test_safe_prompt_has_the_precedence_rule_after_the_question_where_the_checklist_sits():
    _, p_f1, _ = run(on(f1=True), Q_COMPOUND_NO_EVIDENCE, "INSUFFICIENT_EVIDENCE", chunks=(A, B))
    _, p_safe, tr = run(_on(True), Q_COMPOUND_NO_EVIDENCE, "INSUFFICIENT_EVIDENCE", chunks=(A, B))
    tail_f1, tail_safe = p_f1[0].split("[질문]")[-1], p_safe[0].split("[질문]")[-1]
    assert (
        "INSUFFICIENT_EVIDENCE" not in tail_f1
    )  # 기존 F1: 점검표(마지막 지시)에 전부-없음 가지가 없다
    assert "INSUFFICIENT_EVIDENCE" in tail_safe and "우선합니다" in tail_safe
    assert tr["gc"]["safe"] is True
    assert len(p_safe) == len(p_f1) == 1  # 추가 LLM 호출 0
    assert p_safe[0].split("[질문]")[0] == p_f1[0].split("[질문]")[0]  # 근거·규칙 부분은 동일


def test_safe_does_not_change_checklist_item_lines_or_trigger_conditions():
    for q, models in (
        (Q_PARTIAL, [M1, "DCP-T830DW"]),
        (f"{M1}의 소음과 무게를 알려 주세요.", [M1]),
    ):
        spec = analyze_question(q, models, None)
        base, safe = render_checklist(spec), render_checklist(spec, safe=True)
        assert base.splitlines()[1:] == safe.splitlines()[1:]  # 항목 줄은 그대로, 머리말만 다르다
        assert spec.needs_checklist


# ───────────── F1_EXT 도 같은 충돌을 겪고 같은 보완을 받는다 ─────────────
def test_f1_ext_uses_the_same_header_choice_for_both_f1_lines_and_extension_only_lines():
    q_ext_only = f"{M1}에서 이미 헤드 청소를 두 번 했는데도 흐려요. 그다음에 해 볼 조치는요?"
    spec = analyze_question_ext(q_ext_only, [M1], None)
    assert (
        spec.needs_checklist and not analyze_question(q_ext_only, [M1], None).needs_checklist
    )  # 확장만 발동
    assert render_checklist_ext(spec).splitlines()[0] == ORIGINAL_HEADER  # 기본: 기존 머리말
    assert render_checklist_ext(spec, safe=True).splitlines()[0] == HEADER_SAFE
    spec2 = analyze_question_ext(Q_PARTIAL, [M1, "DCP-T830DW"], None)
    assert render_checklist_ext(spec2, safe=True).splitlines()[0] == HEADER_SAFE
    assert render_checklist_ext(spec2).splitlines()[0] == ORIGINAL_HEADER


def test_f1_ext_exposure_to_the_conflict_is_larger_than_f1():
    qs = [
        f"{M1}의 현재 시중 판매 가격과 올해 판매량, 서비스 센터 위치를 알려 주세요.",
        f"{M1}의 중고 시세와 재고 현황 및 배송 기간을 알려 주세요.",
    ]
    f1 = sum(analyze_question(q, [M1], None).needs_checklist for q in qs)
    ext = sum(analyze_question_ext(q, [M1], None).needs_checklist for q in qs)
    assert ext > f1  # 근거 없는 복합 질문에서 F1_EXT 가 점검표를 더 많이 붙인다 → 같은 보완이 필요


def test_pipeline_ext_safe_uses_the_safe_header():
    gc = _on(True, extended=True)
    _, p, tr = run(
        gc,
        f"{M1}의 현재 시중 판매 가격과 올해 판매량, 서비스 센터 위치를 알려 주세요.",
        "INSUFFICIENT_EVIDENCE",
        chunks=(A,),
    )
    assert HEADER_SAFE in p[0] and ORIGINAL_HEADER not in p[0]
    assert tr["gc"]["safe"] is True and tr["gc"]["ext_flags"]


# ───────────── 근거 충분성 상태별 응답 계약(Mock 응답으로 상태 변환만 검증) ─────────────
STATES = {
    "A_full_evidence": ("MFC 무게는 8.6kg [1]. DCP-T830DW 무게는 9.6kg [2].", Status.ANSWERED),
    "B_partial_kept": (
        "DCP-T730DW 무게는 8.6kg입니다 [1]. DCP-T830DW 무게는 설명서에서 확인되지 않습니다.",
        Status.ANSWERED,
    ),
    "C_one_line_refusal": ("INSUFFICIENT_EVIDENCE", Status.INSUFFICIENT_EVIDENCE),
    "C_all_items_not_found": (
        "판매 가격은 설명서에서 확인되지 않습니다. 재고 현황은 설명서에서 확인되지 않습니다.",
        Status.INSUFFICIENT_EVIDENCE,
    ),
    "D_premise_refuted_with_evidence": (
        "아니요. 해당 모델의 무게는 8.6kg입니다 [1].",
        Status.ANSWERED,
    ),
}


@pytest.mark.parametrize("name", STATES)
@pytest.mark.parametrize("safe", [False, True])
def test_policy_states_keep_partial_answers_and_normal_refusals_in_the_response_contract(
    name, safe
):
    reply, expected = STATES[name]
    res, prompts, _ = run(_on(safe), Q_PARTIAL, reply, chunks=(A, B))
    assert res.status == expected and len(prompts) == 1  # 어느 쪽 플래그든 상태 변환·호출 수 동일
    if expected == Status.ANSWERED:
        assert res.citations and res.answer  # 정상·부분 답변은 근거와 함께 보존(일괄 거부 없음)
    else:
        assert not res.answer and not res.citations


def test_known_limit_not_found_plus_related_padding_is_answered_and_cannot_be_fixed_by_the_prompt_alone():
    """'확인되지 않습니다' 뒤에 관련 설명을 인용과 함께 붙이면 부분 답변과 구분되지 않는다 — 독립 평가에서 관찰된 False Answer 형태.
    코드는 이를 일괄 거부하지 않는다(정상 부분 답변을 지우지 않기 위해). 이 형태를 줄이는 것은 F1_SAFE 머리말의 몫이며 효과는 미입증이다."""
    reply = "판매 가격은 설명서에서 확인되지 않습니다. 관련해서 무게는 8.6kg입니다 [1]."
    for safe in (False, True):
        res, _, _ = run(_on(safe), Q_PARTIAL, reply, chunks=(A, B))
        assert res.status == Status.ANSWERED and res.citations


# ───────────── 설정·arm·위생 ─────────────
def test_flag_is_independent_and_off_by_default():
    assert not CompletenessConfig.from_opt({}).requirement_safe
    f1 = CompletenessConfig.from_opt(
        {"generation_completeness": {"requirement_aware": {"enabled": True}}}
    )
    assert f1.requirement_aware and not f1.requirement_safe
    only = CompletenessConfig.from_opt(
        {"generation_completeness": {"requirement_aware": {"safe": True}}}
    )
    assert not only.requirement_safe  # F1 이 꺼져 있으면 safe 도 없다
    both = CompletenessConfig.from_opt(
        {
            "generation_completeness": {
                "requirement_aware": {"enabled": True, "safe": True, "extended": True}
            }
        }
    )
    assert both.requirement_safe and both.requirement_extended


def test_final_profiles_are_preserved_and_the_new_ones_differ_only_by_their_flags():
    norm = lambda c: {k: v for k, v in c.items() if k != "name"}  # noqa: E731
    base = load_config("configs/final/final_base.yaml")
    assert not CompletenessConfig.from_opt(base["optimization"]).requirement_safe  # FINAL_BASE 불변
    safe = copy.deepcopy(norm(load_config("configs/final/final_base_safe.yaml")))
    assert safe["optimization"]["generation_completeness"]["requirement_aware"].pop("safe") is True
    assert safe == norm(base)
    ext = load_config("configs/final/final_base_ext.yaml")
    es = copy.deepcopy(norm(load_config("configs/final/final_base_ext_safe.yaml")))
    assert es["optimization"]["generation_completeness"]["requirement_aware"].pop("safe") is True
    assert es == norm(ext)
    lib = ep.load_arm_library(load_config)
    assert lib["gc_f1_safe"].vs == "gc_f1" and lib["gc_f1_ext_safe"].vs == "gc_f1_ext"
    got = CompletenessConfig.from_opt(
        ep.resolve_arm_config(lib["gc_f1_ext_safe"], load_config)["optimization"]
    )
    assert got.requirement_aware and got.requirement_extended and got.requirement_safe
    assert not got.relation_check and not got.selective_verify


def test_no_eval_ids_or_official_text_in_the_safe_header_and_sources():
    src = (ROOT / "src/brag/completeness/spec.py").read_text(encoding="utf-8")
    assert (
        not re.search(r"\b(?:D5|T|MIX|DEV)-\d{2,3}\b", HEADER_SAFE)
        and "key_facts" not in HEADER_SAFE
    )
    qs = [
        __import__("json").loads(x)["question"]
        for x in (ROOT / "eval/dev_team.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    assert not [q for q in qs if len(q) >= 10 and q in src]
