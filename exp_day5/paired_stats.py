"""E-04 정책 암 비교용 **문항 단위 대응(paired) 비교**. API 호출 0, 결정론(seed 고정).

원칙
- **분석 단위는 문항**이다. 같은 문항을 여러 회차 반복했다면 문항별로 먼저 평균을 내 한 값으로 접는다 — 반복 실행 수를 독립 문항 수로 부풀리지 않는다
  (n_questions 가 표본 크기이고 반복 횟수는 n 이 아니다).
- 대응표(개선·악화·동률), 평균 차이, 문항 단위 paired bootstrap 95% 구간(문항을 복원 추출), 정확 부호 검정(동률 제외, 양측)을 낸다.
- 이것은 **참고용**이다: 소표본(수십 문항)·다중 비교 보정 없음·문항이 모집단에서 무작위 추출된 것이 아님(DEV/DIAGNOSTIC 세트). p 값이나 구간이
  '통계적으로 유의하다/일반화된다'는 뜻이 아니다. 우열 주장은 대응표(어느 문항이 좋아지고 나빠졌는지)와 함께 보수적으로 한다.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from math import comb
from typing import Any

CAVEAT = (
    "참고용 — 소표본·다중 비교 보정 없음·문항은 무작위 표본이 아님(DEV/DIAGNOSTIC). 분석 단위는 문항이며 반복 실행은 문항별로 평균해 하나로 접었다. "
    "구간·p 값을 통계적 유의성이나 일반화의 증거로 쓰지 않는다"
)


def collapse_repeats(draws: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """회차별 {qid: 값} 들을 문항별 평균 하나로 접는다(반복을 독립 표본으로 세지 않기 위해). 일부 회차에만 있는 문항은 있는 회차만 평균."""
    acc: dict[str, list[float]] = {}
    for d in draws:
        for q, v in d.items():
            if v is not None:
                acc.setdefault(q, []).append(float(v))
    return {q: sum(v) / len(v) for q, v in acc.items()}


def indicator_by_qid(tables: Sequence[Mapping[str, Any]], category: str) -> dict[str, float]:
    """회차별 분류표(refusal_taxonomy.taxonomy_table)에서 문항별 '그 칸에 속한 회차 비율'(0~1)."""
    return collapse_repeats(
        [{q: float(r["category"] == category) for q, r in t["rows"].items()} for t in tables]
    )


def score_by_qid(tables: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """회차별 분류표의 answer_score(None 제외)를 문항별 평균으로."""
    return collapse_repeats(
        [
            {q: r["answer_score"] for q, r in t["rows"].items() if r["answer_score"] is not None}
            for t in tables
        ]
    )


def sign_test_p(improved: int, regressed: int) -> float:
    """정확 양측 부호 검정(동률 제외). 개선·악화가 모두 0 이면 1.0."""
    m = improved + regressed
    if m == 0:
        return 1.0
    k = min(improved, regressed)
    return min(1.0, 2 * sum(comb(m, i) for i in range(k + 1)) / 2**m)


def paired_compare(
    base: Mapping[str, float],
    arm: Mapping[str, float],
    *,
    higher_is_better: bool = True,
    n_boot: int = 2000,
    seed: int = 0,
) -> dict[str, Any]:
    """문항별 값(이미 반복을 접은 것)의 대응 비교. 한쪽에만 있는 문항은 제외하고 개수를 밝힌다."""
    qids = sorted(set(base) & set(arm))
    diffs = {q: arm[q] - base[q] for q in qids}
    better = [q for q, d in diffs.items() if (d > 0) == higher_is_better and d != 0]
    worse = [q for q, d in diffs.items() if (d > 0) != higher_is_better and d != 0]
    n = len(qids)
    mean = sum(diffs.values()) / n if n else None
    lo = hi = None
    if n:
        rng = random.Random(seed)
        vals = [diffs[q] for q in qids]
        boots = sorted(sum(rng.choice(vals) for _ in range(n)) / n for _ in range(n_boot))
        lo, hi = boots[int(0.025 * n_boot)], boots[min(n_boot - 1, int(0.975 * n_boot))]
    return {
        "unit": "question",
        "n_questions": n,
        "only_in_base": sorted(set(base) - set(arm)),
        "only_in_arm": sorted(set(arm) - set(base)),
        "improved": better,
        "regressed": worse,
        "tied": n - len(better) - len(worse),
        "mean_diff": mean,
        "bootstrap95": None if lo is None else [lo, hi],
        "n_boot": n_boot,
        "seed": seed,
        "sign_test_p": sign_test_p(len(better), len(worse)),
        "higher_is_better": higher_is_better,
        "caveat": CAVEAT,
    }


def paired_report(
    base_tables: Sequence[Mapping[str, Any]],
    arm_tables: Sequence[Mapping[str, Any]],
    *,
    n_boot: int = 2000,
    seed: int = 0,
) -> dict[str, Any]:
    """정책 암(arm) vs 기준(base)의 문항 단위 대응 비교 묶음. base_tables·arm_tables 는 각각 독립 회차들의 분류표 목록."""
    out: dict[str, Any] = {
        "n_base_draws": len(base_tables),
        "n_arm_draws": len(arm_tables),
        "caveat": CAVEAT,
    }
    spec = {  # 지표 → (칸, 높을수록 좋은가)
        "unjust_refusal": ("unjust_refusal", False),
        "false_answer": ("ungrounded_answer", False),
        "normal_answer": ("normal_answer", True),
        "partial_answer": ("partial_answer", True),
    }
    for name, (cat, hib) in spec.items():
        out[name] = paired_compare(
            indicator_by_qid(base_tables, cat),
            indicator_by_qid(arm_tables, cat),
            higher_is_better=hib,
            n_boot=n_boot,
            seed=seed,
        )
    out["answer_score"] = paired_compare(
        score_by_qid(base_tables), score_by_qid(arm_tables), n_boot=n_boot, seed=seed
    )
    return out
