"""Synthetic P0/G1 regressions; no evaluation qids or Gold values."""

import pytest

from brag.reason.engine import TRUE, UNKNOWN, Cell, Clause, FactStore, Plan, _compare, evaluate


def cell(model, value, modes=(), unit=()):
    return Cell(
        model,
        "synthetic",
        1,
        "section",
        "attribute",
        "attribute",
        value,
        "stated",
        list(unit),
        list(modes),
        [],
        {},
        [f"synthetic:{model}"],
        {},
    )


@pytest.mark.parametrize(
    "values,asked",
    [
        (("8 mm", "4 mm"), ["weight"]),
        (("1 kg / 3 kg", "2 kg / 4 kg"), ["weight"]),
        (("5", "6"), ["weight"]),
        (("5 foounit", "6 foounit"), ["weight"]),
    ],
)
def test_unsafe_comparison_never_falls_back_to_first_number(values, asked):
    plan = Plan("compare", ["A", "B"], [Clause("attr", ["attribute"])], "MAX", asked=asked)
    state = {
        (m, 0): (TRUE, [cell(m, value)], "stated")
        for m, value in zip(plan.models, values, strict=True)
    }
    assert _compare(plan, FactStore([]), state)["items"][0]["result"] == UNKNOWN


def test_all_measurement_conditions_are_checked():
    plan = Plan("compare", ["A", "B"], [Clause("attr", ["attribute"])], "MAX", asked=["weight"])
    state = {(m, 0): (TRUE, [cell(m, "1 kg", ("shared", m))], "stated") for m in plan.models}
    assert _compare(plan, FactStore([]), state)["items"][0]["result"] == UNKNOWN


def test_same_model_cross_attribute_conditions_cannot_bypass_check():
    plan = Plan(
        "compare", ["A"], [Clause("attr", ["x"]), Clause("attr", ["y"])], "MAX", asked=["weight"]
    )
    state = {("A", i): (TRUE, [cell("A", f"{i + 1} kg", (str(i),))], "stated") for i in range(2)}
    assert _compare(plan, FactStore([]), state)["items"][0]["result"] == UNKNOWN


def test_explicit_safe_unit_conversion_still_compares():
    plan = Plan("compare", ["A", "B"], [Clause("attr", ["attribute"])], "EQ", asked=["weight"])
    state = {
        ("A", 0): (TRUE, [cell("A", "1 kg", unit=("kg",))], "stated"),
        ("B", 0): (TRUE, [cell("B", "1000 g", unit=("g",))], "stated"),
    }
    assert _compare(plan, FactStore([]), state)["items"][0]["result"] == TRUE


@pytest.mark.parametrize("dash", [False, True])
def test_cross_model_feature_presence_does_not_certify_absence(dash):
    sec = Clause("section", ["팩스 기능"])
    aux = Clause("attr", ["기능"], terms=["팩스"], aux=True, link=sec)
    a = cell("A", "인쇄, 스캔")
    a.attr = "기능"
    b = cell("B", "인쇄, 스캔, 팩스")
    b.attr = "기능"
    cells = [a, b]
    if dash:
        d = cell("A", "-")
        d.section = "팩스 기능"
        d.status = "dash_marked"
        d.chunk_ids = ["synthetic:dash"]
        cells.append(d)
    plan = Plan("filter", ["A"], [sec, aux], "AND")
    verdict = evaluate(plan, FactStore(cells))
    assert verdict.result["per_model"]["A"] == UNKNOWN
    assert a.chunk_ids[0] in verdict.chunk_ids
    if dash:
        assert "synthetic:dash" in verdict.chunk_ids


def test_candidate_config_enables_companion_footnotes_like_the_evaluation():
    from brag.config import load_config

    for name in ("bge_v16", "bge_v17"):
        cfg = load_config(f"configs/final_preparation/{name}.yaml")
        assert cfg["api"]["companion_footnotes"] is True  # 평가 Evidence 와 운영 응답이 같은 경로
        assert (
            cfg["optimization"]["footnote_attach"]["enabled"] is True
        )  # 답변 각주는 파이프라인이 넣는다
