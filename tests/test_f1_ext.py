"""F1_EXT(복합 요구사항 감지 확장) 시험 — 합성 질문만(공식 문항 원문·특화 규칙 없음), LLM 호출 0.

개발용 세트(tests/data/f1_ext_synthetic_questions.jsonl, 86문항)는 감지 규칙을 만들면서 함께 다듬은 것이라 성능이 낙관적이다.
보류 세트(f1_ext_heldout_questions.jsonl, 46문항)는 규칙을 고정한 뒤 1회 평가했고 이 시험은 그 결과를 하한으로 고정한다.
라벨은 질문 작성자가 정했으므로 독립 평가가 아니다 — 실제 답변 정확도 향상의 증거가 아니다.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from brag.completeness import CompletenessConfig
from brag.completeness.spec import analyze_question, render_checklist
from brag.completeness.spec_ext import (
    MAX_EXT_LINES,
    analyze_question_ext,
    render_checklist_ext,
)
from brag.config import load_config
from brag.models import extract_models
from exp_day5 import experiment_plan as ep
from tests.test_generation_completeness import M1, A, B, on, run

ROOT = Path(__file__).resolve().parent.parent
DEV = ROOT / "tests/data/f1_ext_synthetic_questions.jsonl"
HELD = ROOT / "tests/data/f1_ext_heldout_questions.jsonl"


def _rows(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _models(q):
    return [m.code for m in extract_models(q) if m.code]


def _spec(q):
    return analyze_question_ext(q, _models(q), None)


def _score(rows):
    tp = fp = tn = fn = 0
    for r in rows:
        hit = _spec(r["question"]).needs_checklist
        tp += hit and r["expected_compound"]
        fp += hit and not r["expected_compound"]
        tn += (not hit) and not r["expected_compound"]
        fn += (not hit) and r["expected_compound"]
    return tp, fp, tn, fn


# ───────────── 구조별 감지(일반 구조 합성 예시) ─────────────
CASES = {
    "multi_request": "MFC-L2805DW의 용지 크기와 최대 매수, 그리고 용지 무게를 알려 주세요.",
    "done_actions": "DCP-T830DW 헤드 청소를 이미 세 번 해 봤는데도 줄무늬가 나와요. 그다음 조치는요?",
    "premise_any": "DCP-T830DW가 팩스를 지원한다던데 맞나요? 아니라면 대안을 알려 주세요.",
    "elimination": "DCP-T830DW 용지 크기 중 자동 양면이 안 되는 크기는 무엇인가요?",
    "ordered_procedure": "DCP-T830DW 잉크를 보충한 뒤 헤드를 청소하는 순서를 단계별로 알려 주세요.",
    "condition_combo": "HL-L2464DW에서 양면 인쇄를 하면서 A5 용지를 쓰려면 필요한 설정과 제한은?",
    "cross_doc": "MFC-L2805DW 토너 수명을 브로슈어와 사용자 설명서에서 각각 알려 주세요.",
    "caution": "DCP-T730DW에 타사 잉크를 넣어도 되나요? 주의할 점도 알려 주세요.",
    "calc": "HL-L2464DW가 분당 34장을 인쇄한다면 100장을 인쇄하는 데 걸리는 시간은 얼마인가요?",
}


@pytest.mark.parametrize("flag", CASES)
def test_each_structure_is_detected_and_rendered_with_its_own_line(flag):
    spec = _spec(CASES[flag])
    assert getattr(spec, flag) and spec.needs_checklist
    assert flag in spec.ext_flags
    block = render_checklist_ext(spec)
    assert block.startswith("[답변 점검표]")
    assert (
        len(block.splitlines()) - 1 <= 1 + MAX_EXT_LINES + 4
    )  # 머리말 + 확장 줄 상한 + 기존 F1 줄


@pytest.mark.parametrize(
    "q",
    [
        "MFC-L2805DW의 메모리 용량은 얼마인가요?",
        "DCP-T830DW 화면 밝기를 바꾸려면 어떻게 하나요?",
        "HL-L2464DW 인쇄가 되지 않는 이유가 무엇인가요?",
        "DCP-T730DW 소비 전력이 궁금합니다.",
        "MFC-L2805DW 현재 시중 판매 가격은 얼마인가요?",
    ],
)
def test_simple_lookups_menu_and_no_evidence_questions_are_not_flagged(q):
    spec = _spec(q)
    assert not spec.needs_checklist and render_checklist_ext(spec) == ""


# ───────────── 기존 F1 보존 ─────────────
def test_f1_ext_is_a_strict_superset_of_f1_and_keeps_the_f1_block_verbatim():
    for r in _rows(DEV) + _rows(HELD):
        q = r["question"]
        base = analyze_question(q, _models(q), None)
        ext = _spec(q)
        assert (not base.needs_checklist) or ext.needs_checklist  # F1 이 잡는 건 F1_EXT 도 잡는다
        for f in (
            "models",
            "items",
            "premise",
            "multi_model",
            "multi_item",
            "comparison",
            "confirmation",
            "negative_set",
            "cells",
        ):
            assert getattr(base, f) == getattr(ext, f), f  # 기존 필드는 그대로
        if base.needs_checklist:
            assert render_checklist_ext(ext).startswith(
                render_checklist(base)
            )  # F1 점검표 원문이 앞에 그대로


def test_f1_function_outputs_are_unchanged_by_the_extension_module():
    s = analyze_question(
        "DCP-T830DW와 MFC-T930DW 중 가장 무거운 모델은?", ["DCP-T830DW", "MFC-T930DW"], None
    )
    assert s.needs_checklist and "비교" in render_checklist(s)
    assert not hasattr(s, "ext_flags")  # F1 객체에는 확장 필드가 없다


# ───────────── 점검표 안전 규칙·길이 ─────────────
def test_checklist_lines_do_not_force_unrequested_content_or_repeat_done_actions():
    done = render_checklist_ext(_spec(CASES["done_actions"]))
    assert "반복하지 말고" in done and "아직 하지 않은" in done
    order = render_checklist_ext(_spec(CASES["ordered_procedure"]))
    assert "순서를 바꾸지" in order and "건너뛰지" in order
    prem = render_checklist_ext(_spec(CASES["premise_any"]))
    assert "단정하지 마세요" in prem  # 사용자의 전제를 사실로 확정하지 않는다
    multi = render_checklist_ext(
        _spec("HL-L2464DW 인터페이스 종류와 네트워크 프로토콜, 모바일 인쇄 지원 앱을 알려 주세요.")
    )
    assert "덧붙이지 마세요" in multi
    for q in CASES.values():
        assert "근거에 없는" in render_checklist_ext(
            _spec(q)
        )  # 근거 없는 값·항목을 만들지 않는다는 머리말


def test_checklist_length_is_bounded_and_close_to_f1():
    lens = [
        len(render_checklist_ext(_spec(r["question"])))
        for r in _rows(DEV) + _rows(HELD)
        if _spec(r["question"]).needs_checklist
    ]
    assert max(lens) <= 420  # 구조가 많아도 확장 줄은 상한(MAX_EXT_LINES)으로 자른다
    assert sum(lens) / len(lens) <= 230


# ───────────── 합성 평가 하한(회귀 방지, 일반화 주장 아님) ─────────────
def test_detection_quality_floor_on_the_development_set():
    tp, fp, tn, fn = _score(_rows(DEV))
    assert tp / (tp + fn) >= 0.95 and tp / (tp + fp) >= 0.95 and fp <= 2


def test_detection_quality_floor_on_the_heldout_set_which_is_the_realistic_estimate():
    tp, fp, tn, fn = _score(_rows(HELD))
    assert tp / (tp + fn) >= 0.75 and tp / (tp + fp) >= 0.80  # 실측 0.792 / 0.864
    assert fp <= 4  # 오탐(단순 질문 과잉 발동)은 보류 세트에서 3건: 숫자를 올리지 못한다


def test_f1_ext_recall_gain_over_f1_is_large_on_both_sets():
    for p in (DEV, HELD):
        rows = [r for r in _rows(p) if r["expected_compound"]]
        f1 = sum(
            analyze_question(r["question"], _models(r["question"]), None).needs_checklist
            for r in rows
        )
        ext = sum(_spec(r["question"]).needs_checklist for r in rows)
        assert ext >= f1 + 0.4 * len(rows)


# ───────────── 플래그·배선·LLM 호출 0 ─────────────
def test_extended_flag_is_independent_and_off_by_default():
    assert not CompletenessConfig.from_opt({}).requirement_extended
    f1 = CompletenessConfig.from_opt(
        {"generation_completeness": {"requirement_aware": {"enabled": True}}}
    )
    assert f1.requirement_aware and not f1.requirement_extended
    off = CompletenessConfig.from_opt(
        {"generation_completeness": {"requirement_aware": {"enabled": True, "extended": False}}}
    )
    assert not off.requirement_extended
    only_ext = CompletenessConfig.from_opt(
        {"generation_completeness": {"requirement_aware": {"extended": True}}}
    )
    assert (
        not only_ext.requirement_extended and not only_ext.requirement_aware
    )  # F1 이 꺼져 있으면 확장도 없다


def _pipeline_run(extended, q, answer="답 [1]."):
    gc = on(f1=True)
    gc["requirement_aware"]["extended"] = extended
    return run(gc, q, answer, chunks=(A, B))


def test_extended_off_reproduces_the_f1_prompt_exactly_and_adds_no_llm_call():
    q = f"{M1}와 DCP-T830DW의 무게는 각각 얼마인가요?"
    _, p_f1, _ = run(on(f1=True), q, "답 [1].", chunks=(A, B))
    _, p_off, tr_off = _pipeline_run(False, q)
    assert p_off == p_f1 and "ext_flags" not in tr_off["gc"]
    _, p_ext, tr_ext = _pipeline_run(True, q)
    assert len(p_ext) == len(p_f1) == 1  # LLM 호출 수 동일(생성 1회) — 추가 호출 0
    assert p_ext[0].startswith(p_f1[0].split("[질문]")[0])  # 근거·규칙 부분은 동일
    assert tr_ext["gc"]["needs_checklist"] is True


def test_extended_adds_lines_only_for_structures_the_question_has():
    q = f"{M1}에서 이미 헤드 청소를 두 번 했는데도 흐려요. 그다음에 해 볼 조치는요?"
    _, p_f1, _ = run(on(f1=True), q, "답 [1].", chunks=(A,))
    _, p_ext, tr = _pipeline_run(True, q)
    assert "[답변 점검표]" not in p_f1[0]  # 기존 F1 은 이 질문에 점검표를 붙이지 않는다
    assert "[답변 점검표]" in p_ext[0] and "이미 해 본 조치" in p_ext[0]
    assert "done_actions" in tr["gc"]["ext_flags"]


def test_extended_does_not_change_retrieval_or_evidence_selection():
    q = f"{M1}에서 이미 헤드 청소를 두 번 했는데도 흐려요. 그다음에 해 볼 조치는요?"
    r1, _, t1 = run(on(f1=True), q, "답 [1].", chunks=(A, B))
    r2, _, t2 = _pipeline_run(True, q)
    assert [h.chunk_id for h in next(iter(r1.retrieval.values()))] == [
        h.chunk_id for h in next(iter(r2.retrieval.values()))
    ]
    assert r1.citations == r2.citations


# ───────────── 설정·arm ─────────────
def test_final_base_ext_differs_from_final_base_only_in_the_extended_flag():
    base = load_config("configs/final/final_base.yaml")
    ext = load_config("configs/final/final_base_ext.yaml")
    norm = lambda c: {k: v for k, v in c.items() if k != "name"}  # noqa: E731
    a, b = copy.deepcopy(norm(base)), copy.deepcopy(norm(ext))
    assert b["optimization"]["generation_completeness"]["requirement_aware"].pop("extended") is True
    assert a == b
    assert not CompletenessConfig.from_opt(
        base["optimization"]
    ).requirement_extended  # FINAL_BASE 는 F1 그대로
    lib = ep.load_arm_library(load_config)
    assert lib["gc_f1_ext"].vs == "gc_f1"
    got = CompletenessConfig.from_opt(
        ep.resolve_arm_config(lib["gc_f1_ext"], load_config)["optimization"]
    )
    assert (
        got.requirement_aware
        and got.requirement_extended
        and not got.relation_check
        and not got.selective_verify
    )


def test_no_eval_ids_official_text_or_model_specific_rules_in_the_extension():
    src = (ROOT / "src/brag/completeness/spec_ext.py").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:D5|T|MIX|DEV)-\d{2,3}\b", src)
    assert not re.search(r"key_facts|gold_evidence|qid", src)
    assert not re.search(
        r"(?:HL|DCP|MFC)-[A-Z]?\d{3,4}", src.replace("(?:HL|DCP|MFC)-\\w+", "")
    )  # 모델명 하드코딩 없음
    qs = [
        json.loads(x)["question"]
        for x in (ROOT / "eval/dev_team.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    assert not [q for q in qs if len(q) >= 10 and q in src]
