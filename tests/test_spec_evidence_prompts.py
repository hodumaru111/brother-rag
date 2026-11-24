"""사양 질문 근거 우선 인용 프롬프트의 정적 계약 검사 (API 호출 0회).

실제 Evidence 점수 개선이나 모델의 근거 선택 결과는 이 테스트만으로 증명되지 않는다.
"""

from test_pipeline import C1, IN_SCOPE, Q

from brag.config import load_config
from brag.generate.prompt import build_prompt, format_context, load_template


def test_spec_generate_keeps_v5_rules_and_adds_evidence_preference():
    baseline = load_template("v5")
    candidate = load_template("v5_spec")
    original_rules = [
        line for line in baseline.splitlines() if line[:2] in {f"{i}." for i in range(1, 10)}
    ]
    assert len(original_rules) == 9
    assert all(rule in candidate for rule in original_rules)
    assert "10. 질문이 수치·용량" in candidate
    assert "실제 값을 뒷받침하지 않는" in candidate
    assert "조작·사용 절차" in candidate
    assert "복합 질문" in candidate
    assert "1. 아래 [근거]에 있는 내용만 사용한다." in candidate


def test_spec_verify_keeps_v2_rules_and_adds_no_hallucinated_citations():
    baseline = load_template("verify_v2")
    candidate = load_template("verify_v2_spec")
    original_rules = [
        line for line in baseline.splitlines() if line[:2] in {f"{i}." for i in range(1, 9)}
    ]
    assert len(original_rules) == 8
    assert all(rule in candidate for rule in original_rules)
    assert "9. 사양 수치·용량" in candidate
    assert "인용을 만들어 내지 않는다" in candidate
    assert "아래 [초안]을 [근거]와 대조해 최종 답변을 쓴다." in candidate
    filled = candidate.format(question="Q", models="M", context="C", draft="D")
    assert "{" not in filled and filled.rstrip().endswith("D")


def test_spec_prompt_fills_without_changing_context():
    rendered = build_prompt("v5_spec", Q, [IN_SCOPE], [C1])
    assert "{" not in rendered
    assert format_context([C1]) in rendered
    assert rendered.rstrip().endswith(Q)


def test_spec_config_changes_only_generation_and_verify_prompt():
    base = load_config("configs/experiments/B_hybrid_minmax_rerank_v5_k8_llm.yaml")
    candidate = load_config("configs/experiments/B_hybrid_minmax_rerank_v5_k8_llm_spec.yaml")
    assert candidate["generation"]["prompt_version"] == "v5_spec"
    assert candidate["optimization"]["verify"]["prompt"] == "verify_v2_spec"
    assert {k: v for k, v in candidate["generation"].items() if k != "prompt_version"} == {
        k: v for k, v in base["generation"].items() if k != "prompt_version"
    }
    assert {k: v for k, v in candidate["optimization"].items() if k != "verify"} == {
        k: v for k, v in base["optimization"].items() if k != "verify"
    }
    assert {k: v for k, v in candidate["optimization"]["verify"].items() if k != "prompt"} == {
        k: v for k, v in base["optimization"]["verify"].items() if k != "prompt"
    }
