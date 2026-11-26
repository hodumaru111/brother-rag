import pytest
from lab_helpers import cfg, no_network  # noqa: F401

from brag.evaluate.lab.config import (
    ANCHORS,
    ConfigError,
    LabConfig,
    MockProfile,
    category_counts,
    difficulty_counts,
    resolve_questions,
    validate_config,
)
from brag.evaluate.lab.contracts import CATEGORIES, Difficulty, Mode


def test_defaults():
    c = LabConfig(run_id="a")
    assert c.questions == 30 and c.repeat == 1 and c.mode == Mode.QUICK
    assert resolve_questions(Mode.CUSTOM, None) == 30


@pytest.mark.parametrize("n", [29, 101, 0, -5])
def test_out_of_range_blocked(tmp_path, n):
    with pytest.raises(ConfigError):
        validate_config(cfg(mode=Mode.CUSTOM, questions=n))
    with pytest.raises(ConfigError):
        category_counts(n)


@pytest.mark.parametrize("n", range(30, 101))
def test_every_n_sums_exactly(n):
    cc = category_counts(n)
    assert sum(cc.values()) == n and set(cc) == set(CATEGORIES)
    assert all(v >= 0 for v in cc.values())
    for d in Difficulty:
        assert sum(difficulty_counts(n, d).values()) == n


@pytest.mark.parametrize("n", [30, 50, 100])
def test_anchor_tables_exact(n):
    assert category_counts(n) == ANCHORS[n]
    assert sum(ANCHORS[n].values()) == n


def test_interpolation_deterministic_and_close_to_anchor():
    assert category_counts(40) == category_counts(40)
    for c in CATEGORIES:
        assert abs(category_counts(31)[c] - ANCHORS[30][c]) <= 1
        assert abs(category_counts(99)[c] - ANCHORS[100][c]) <= 1


def test_mixed_difficulty_ratio():
    assert difficulty_counts(30, Difficulty.MIXED) == {"하": 9, "중": 12, "상": 9}
    assert difficulty_counts(31, Difficulty.MIXED) == {
        "하": 9,
        "중": 13,
        "상": 9,
    }  # 동률은 고정 순서
    assert difficulty_counts(30, Difficulty.HIGH) == {"하": 0, "중": 0, "상": 30}


@pytest.mark.parametrize(
    "kw",
    [
        {"repeat": 2},
        {"repeat": True},
        {"repeat": 3.0},
        {"repeat": 1.0},
        {"max_retries": True},
        {"questions": True},
        {"questions": 30.0},
        {"seed": float("nan")},
        {"seed": float("inf")},
        {"seed": 2**63},
        {"mode": "quick"},
        {"difficulty": "상"},
        {"adapter": None},
        {"reuse_exam": 1},
        {"token_budget": True},
        {"token_budget": float("nan")},
        {"mock": MockProfile(wrong=True)},
        {"mock": MockProfile(wrong=1.5)},
        {"mock": MockProfile(wrong=-1)},
        {"mock": None},
        {"repeat": 0},
        {"seed": -1},
        {"seed": True},
        {"adapter": "brother"},
        {"run_id": "../x"},
        {"run_id": ""},
        {"token_budget": 0},
        {"max_retries": 2},
    ],
)
def test_invalid_settings_blocked(tmp_path, kw):
    with pytest.raises(ConfigError):
        validate_config(cfg(**kw))


@pytest.mark.parametrize("r", [1, 3, 5, 10])
def test_allowed_repeats(tmp_path, r):
    validate_config(cfg(repeat=r))


@pytest.mark.parametrize("m", [Mode.REGRESSION, Mode.WEAKNESS])
def test_unsupported_modes_blocked(tmp_path, m):
    with pytest.raises(ConfigError, match="미지원"):
        resolve_questions(m, None)
    with pytest.raises(ConfigError, match="미지원"):
        validate_config(cfg(mode=m))


def test_mode_fixed_question_counts(tmp_path):
    assert resolve_questions(Mode.STANDARD, None) == 50
    with pytest.raises(ConfigError):
        resolve_questions(Mode.FULL, 60)
    with pytest.raises(ConfigError):
        validate_config(cfg(mode=Mode.FULL, questions=60))


def test_mock_profile_validation():
    with pytest.raises(ConfigError):
        MockProfile(wrong=101).validate()
    with pytest.raises(ConfigError):
        MockProfile(wrong=60, partial=60).validate()


def test_config_hash_changes_with_settings():
    a, b = LabConfig(run_id="a"), LabConfig(run_id="a", seed=1)
    assert a.sha256() != b.sha256()
    assert LabConfig.from_json(a.to_json()).sha256() == a.sha256()


def test_from_json_strict(tmp_path):
    good = cfg().to_json()
    assert LabConfig.from_json(good).sha256() == cfg().sha256()
    with pytest.raises(ConfigError):
        LabConfig.from_json({**good, "unknown": 1})
    with pytest.raises(ConfigError):
        LabConfig.from_json({**good, "mode": "bogus"})
    with pytest.raises(ConfigError):
        LabConfig.from_json({**good, "mock": {"nope": 1}})
    with pytest.raises(ConfigError):
        LabConfig.from_json("not a dict")


def test_difficulty_tie_break_order_is_pinned():
    # 동률(하·상 잔여 동일)은 고정 순서(입력 순서)로: 32문항 → 하 10, 중 13, 상 9 (M08 변이 방지)
    assert difficulty_counts(32, Difficulty.MIXED) == {"하": 10, "중": 13, "상": 9}
    assert difficulty_counts(33, Difficulty.MIXED) == {"하": 10, "중": 13, "상": 10}


def _reference_counts(n):
    """Fraction 으로 다시 구현한 독립 기준(최대잔여법, 동률은 앞선 유형 우선)."""
    from fractions import Fraction

    from brag.evaluate.lab.config import ANCHORS

    if n in ANCHORS:
        return dict(ANCHORS[n])
    lo, hi = (30, 50) if n < 50 else (50, 100)
    t = Fraction(n - lo, hi - lo)
    ex = {c: ANCHORS[lo][c] + (ANCHORS[hi][c] - ANCHORS[lo][c]) * t for c in CATEGORIES}
    base = {c: int(ex[c]) for c in CATEGORIES}
    order = sorted(CATEGORIES, key=lambda c: (-(ex[c] - base[c]), CATEGORIES.index(c)))
    for c in order[: n - sum(base.values())]:
        base[c] += 1
    return base


@pytest.mark.parametrize("n", range(31, 100))
def test_category_counts_match_independent_reference(n):
    assert category_counts(n) == _reference_counts(n)
