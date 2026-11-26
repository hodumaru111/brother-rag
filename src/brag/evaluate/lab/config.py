"""실행 설정·검증·유형/난이도 정수 배분."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .contracts import (
    CATEGORIES,
    CONCRETE_DIFFICULTIES,
    MODE_QUESTIONS,
    SUPPORTED_MODES,
    Difficulty,
    Mode,
)
from .paths import PathError, validate_run_id

MIN_QUESTIONS = 30
MAX_QUESTIONS = 100
DEFAULT_QUESTIONS = 30
ALLOWED_REPEATS = (1, 3, 5, 10)
SUPPORTED_ADAPTERS = ("mock",)

# 자체 모의고사 기준 배분(30/50/100). 공식 평가 유형·실제 출제 비율이 아니다.
ANCHORS: dict[int, dict[str, int]] = {
    30: dict(zip(CATEGORIES, (4, 4, 4, 4, 3, 4, 4, 3), strict=True)),
    50: dict(zip(CATEGORIES, (7, 8, 7, 8, 5, 5, 5, 5), strict=True)),
    100: dict(zip(CATEGORIES, (15, 15, 15, 15, 10, 10, 10, 10), strict=True)),
}
MIXED_RATIO = {Difficulty.LOW: 30, Difficulty.MID: 40, Difficulty.HIGH: 30}  # %


class ConfigError(ValueError):
    """실행 전 차단되는 잘못된 설정."""


def largest_remainder(weights: list[float], total: int) -> list[int]:
    """최대잔여법. 동률은 (잔여 큰 순, 입력 순서) 로 고정해 결정론을 보장한다."""
    s = sum(weights)
    exact = [w * total / s for w in weights]
    base = [int(x) for x in exact]
    left = total - sum(base)
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - base[i]), i))
    for i in order[:left]:
        base[i] += 1
    return base


def _interp_category_counts(n: int) -> dict[str, float]:
    if n in ANCHORS:
        return {k: float(v) for k, v in ANCHORS[n].items()}
    lo, hi = (30, 50) if n < 50 else (50, 100)
    t = (n - lo) / (hi - lo)
    return {c: ANCHORS[lo][c] + (ANCHORS[hi][c] - ANCHORS[lo][c]) * t for c in CATEGORIES}


def category_counts(n: int) -> dict[str, int]:
    """30·50·100 은 표 그대로, 그 사이는 보간 후 정수 배분(합계 = n)."""
    if not MIN_QUESTIONS <= n <= MAX_QUESTIONS:
        raise ConfigError(f"문항 수는 {MIN_QUESTIONS}~{MAX_QUESTIONS}: {n}")
    if n in ANCHORS:
        return dict(ANCHORS[n])
    w = _interp_category_counts(n)
    counts = largest_remainder([w[c] for c in CATEGORIES], n)
    return dict(zip(CATEGORIES, counts, strict=True))


def difficulty_counts(n: int, difficulty: Difficulty) -> dict[str, int]:
    if difficulty != Difficulty.MIXED:
        return {d.value: (n if d == difficulty else 0) for d in CONCRETE_DIFFICULTIES}
    counts = largest_remainder([MIXED_RATIO[d] for d in CONCRETE_DIFFICULTIES], n)
    return {d.value: c for d, c in zip(CONCRETE_DIFFICULTIES, counts, strict=True)}


@dataclass(frozen=True)
class MockProfile:
    """Mock 응답기의 결정론적 오류 주입 비율(%). qid 하드코딩 없이 seed+qid 해시로 결정."""

    partial: int = 6
    wrong: int = 6
    false_refusal: int = 4
    unsupported: int = 4
    evidence_mismatch: int = 4
    review: int = 3
    transient_error: int = 0
    permanent_error: int = 0
    timeout: int = 0

    def validate(self) -> None:
        vals = asdict(self)
        for k, v in vals.items():
            if type(v) is not int or v < 0 or v > 100:
                raise ConfigError(f"mock 비율 {k} 는 0~100 정수: {v!r}")
        if sum(vals.values()) > 100:
            raise ConfigError("mock 비율 합계는 100 이하")


@dataclass(frozen=True)
class LabConfig:
    """해시 대상 설정(저장 위치는 설정이 아니므로 포함하지 않는다). 중단 조건은 호출 단위."""

    run_id: str
    mode: Mode = Mode.QUICK
    questions: int = DEFAULT_QUESTIONS
    difficulty: Difficulty = Difficulty.MIXED
    repeat: int = 1
    seed: int = 0
    adapter: str = "mock"
    reuse_exam: bool = False
    token_budget: int | None = None  # 기록용. 실제 집행은 Phase 4
    max_retries: int = 1  # 팀 원칙: 최대 1회 재시도
    retry_on_timeout: bool = False
    mock: MockProfile = field(default_factory=MockProfile)

    def planned_total(self) -> int:
        return self.questions * self.repeat

    def to_json(self) -> dict:
        d = asdict(self)
        d["mode"] = self.mode.value
        d["difficulty"] = self.difficulty.value
        return d

    def sha256(self) -> str:
        return hashlib.sha256(
            json.dumps(self.to_json(), sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    @classmethod
    def from_json(cls, d: object) -> LabConfig:
        """저장된 설정 복원. 알 수 없는 키·잘못된 타입은 ConfigError."""
        if not isinstance(d, dict):
            raise ConfigError("설정이 객체가 아님")
        names = {f.name for f in fields(cls)}
        extra = set(d) - names
        if extra:
            raise ConfigError(f"알 수 없는 설정 키: {sorted(extra)}")
        try:
            kw = dict(d)
            kw["mode"] = Mode(kw["mode"])
            kw["difficulty"] = Difficulty(kw["difficulty"])
            kw["mock"] = MockProfile(**kw["mock"])
            return cls(**kw)
        except (KeyError, TypeError, ValueError) as e:
            raise ConfigError(f"설정 복원 실패: {type(e).__name__}") from e


@dataclass(frozen=True)
class StopConditions:
    stop_after: int | None = None  # 이번 호출에서 처리 문항이 이 수에 도달하면 중단(호출 단위)
    max_consecutive_errors: int | None = None  # run 의 중단 정책(저장·승계됨)

    def validate(self) -> None:
        for name in ("stop_after", "max_consecutive_errors"):
            v = getattr(self, name)
            if v is not None and (type(v) is not int or v < 1):
                raise ConfigError(f"{name} 는 1 이상 정수")


def resolve_questions(mode: Mode, questions: int | None) -> int:
    if mode in MODE_QUESTIONS:
        fixed = MODE_QUESTIONS[mode]
        if questions is not None and questions != fixed:
            raise ConfigError(f"{mode.value} 모드는 {fixed}문항 고정(--questions {questions} 불가)")
        return fixed
    if mode == Mode.CUSTOM:
        return DEFAULT_QUESTIONS if questions is None else questions
    raise ConfigError(f"{mode.value} 모드는 Phase 1 에서 미지원(회귀·오류 기록 준비 후 구현)")


def _plain_int(x: object) -> bool:
    return type(x) is int  # bool·float·numpy 등 하위/유사 타입 배제


def validate_config(cfg: LabConfig) -> None:
    """내부 설정 객체의 엄격한 타입·범위 계약. (CLI 문자열은 cli.py 에서 파싱한다.)"""
    if not isinstance(cfg.mode, Mode):
        raise ConfigError("mode 는 Mode 열거형이어야 함")
    if not isinstance(cfg.difficulty, Difficulty):
        raise ConfigError("difficulty 는 Difficulty 열거형이어야 함")
    if cfg.mode not in SUPPORTED_MODES:
        raise ConfigError(
            f"{cfg.mode.value} 모드는 Phase 1 에서 미지원: 정상 실행으로 표시하지 않음"
        )
    try:
        validate_run_id(cfg.run_id)
    except PathError as e:
        raise ConfigError(str(e)) from e
    if not _plain_int(cfg.questions):
        raise ConfigError("문항 수는 정수")
    if not MIN_QUESTIONS <= cfg.questions <= MAX_QUESTIONS:
        raise ConfigError(f"문항 수는 {MIN_QUESTIONS}~{MAX_QUESTIONS}: {cfg.questions}")
    if cfg.mode in MODE_QUESTIONS and cfg.questions != MODE_QUESTIONS[cfg.mode]:
        raise ConfigError(f"{cfg.mode.value} 모드는 {MODE_QUESTIONS[cfg.mode]}문항")
    if not _plain_int(cfg.repeat) or cfg.repeat not in ALLOWED_REPEATS:
        raise ConfigError(f"반복 횟수는 {ALLOWED_REPEATS} 중 정수: {cfg.repeat!r}")
    if not _plain_int(cfg.seed) or not 0 <= cfg.seed < 2**63:
        raise ConfigError("seed 는 0 이상 정수")
    if type(cfg.adapter) is not str or cfg.adapter not in SUPPORTED_ADAPTERS:
        raise ConfigError(f"미지원 adapter (지원: {SUPPORTED_ADAPTERS})")
    for name in ("reuse_exam", "retry_on_timeout"):
        if type(getattr(cfg, name)) is not bool:
            raise ConfigError(f"{name} 는 bool")
    tb = cfg.token_budget
    if tb is not None and (not _plain_int(tb) or tb < 1):
        raise ConfigError("token_budget 은 1 이상 정수 또는 미지정")
    if not _plain_int(cfg.max_retries) or not 0 <= cfg.max_retries <= 1:
        raise ConfigError("max_retries 는 0 또는 1(팀 원칙: 최대 1회 재시도)")
    if not isinstance(cfg.mock, MockProfile):
        raise ConfigError("mock 은 MockProfile")
    cfg.mock.validate()


def find_repo_root(start: Path | None = None) -> Path:
    p = Path(os.path.abspath(start or Path.cwd()))
    for cand in (p, *p.parents):
        if (cand / ".git").exists():
            return cand
    return p


def allocation_targets(n, difficulty, categories=None, difficulties=None):
    """Reuse legacy targets or validate explicitly supplied complete target maps."""
    if type(n) is not int or not MIN_QUESTIONS <= n <= MAX_QUESTIONS:
        raise ConfigError("invalid_target_size")
    if not isinstance(difficulty, Difficulty):
        raise ConfigError("invalid_target_difficulty")
    if categories is None and difficulties is None:
        return category_counts(n), difficulty_counts(n, difficulty)
    for values, keys in (
        (categories, CATEGORIES),
        (difficulties, tuple(d.value for d in CONCRETE_DIFFICULTIES)),
    ):
        if not isinstance(values, dict) or set(values) != set(keys):
            raise ConfigError("invalid_allocation_target_keys")
        if any(type(v) is not int or v < 0 for v in values.values()) or sum(values.values()) != n:
            raise ConfigError("invalid_allocation_target_counts")
    return (
        {k: categories[k] for k in CATEGORIES},
        {d.value: difficulties[d.value] for d in CONCRETE_DIFFICULTIES},
    )
