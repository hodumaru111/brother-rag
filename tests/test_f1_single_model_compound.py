"""단일 모델 복합 질문에서 F1(요구 항목 점검표) 복잡도 감지 검증 — 합성 질문만 사용(공식 문항 원문·특화 규칙 없음).

F1 은 이 작업에서 수정하지 않았다. 아래는 **현재 감지 범위의 특성화 시험**이다: 감지되는 유형은 감지됨을 보이고,
감지하지 못하는 유형(알려진 공백)은 그대로 고정해 두어 나중에 F1 이 바뀌면 이 시험이 알려 준다.
"""

from __future__ import annotations

import pytest

from brag.completeness.spec import analyze_question, render_checklist
from brag.models import extract_models

DETECTED = {
    "다중 속성": "HL-L2464DW의 인쇄 속도와 첫 장 출력 시간, 소음 수준을 알려 주세요.",
    "문서 간(각각)": "MFC-L2805DW의 토너 수명을 브로슈어와 사용자 설명서에서 각각 확인하면 어떻게 되나요?",
    "수치 있는 전제 교정": "DCP-T730DW 용지함에 100매를 넣을 수 있다고 하던데 맞나요? 아니라면 실제 용량은 얼마인가요?",
    "속성+수량": "MFC-L2805DW의 ADF 용지 크기와 최대 매수, 사용 가능한 용지 무게를 알려 주세요.",
}
KNOWN_GAPS = {  # F1 이 감지하지 못하는 단일 모델 복합 질문 유형 (공식 11/27 질문 프로파일에서도 같은 공백 확인)
    "조건 소거": "DCP-T830DW에서 A4가 아닌 용지 크기 중 자동 양면 인쇄가 되지 않는 크기를 알려 주세요.",
    "순서 보존(절차)": "DCP-T830DW에서 잉크 탱크를 보충한 뒤 프린트 헤드를 청소하는 순서를 단계별로 알려 주세요.",
    "수치 없는 전제 교정": "DCP-T830DW가 팩스 기능을 지원한다던데 맞나요? 지원하지 않으면 대신 쓸 수 있는 기능을 알려 주세요.",
    "조건 결합": "HL-L2464DW에서 양면 인쇄를 하면서 A5 용지를 쓰려면 어떤 설정이 필요하고 제한은 무엇인가요?",
}
SIMPLE = "MFC-L2805DW의 메모리 용량은 얼마인가요?"


def _spec(q):
    models = [m.code for m in extract_models(q) if m.code]
    assert len(set(models)) == 1  # 모두 단일 모델 질문
    return analyze_question(q, models, None)


@pytest.mark.parametrize("name", DETECTED)
def test_f1_detects_these_single_model_compound_questions(name):
    spec = _spec(DETECTED[name])
    assert spec.needs_checklist and render_checklist(spec).startswith("[답변 점검표]")


@pytest.mark.parametrize("name", KNOWN_GAPS)
def test_known_f1_detection_gaps_are_pinned(name):
    assert not _spec(
        KNOWN_GAPS[name]
    ).needs_checklist  # 알려진 공백 — F1 변경 시 이 시험을 갱신한다


def test_simple_single_model_lookup_is_not_flagged():
    assert not _spec(SIMPLE).needs_checklist


def test_checklist_names_every_model_attribute_the_question_asks_in_a_compound_single_model_question():
    spec = _spec(DETECTED["다중 속성"])
    block = render_checklist(spec)
    assert "모델별로 따로 확인" not in block  # 단일 모델이라 모델별 줄은 없고 항목 줄만 있다
    assert all(item in block for item in spec.items) and len(spec.items) >= 2
