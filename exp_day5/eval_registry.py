"""평가셋 상태 분류(DEV / DIAGNOSTIC / HOLDOUT_DRAFT / SEALED_HOLDOUT)와 Blind Holdout 독립성 게이트, 근거 없음 문항 재고 조사(E-04). API 호출 0.

원칙
- 팀원 자료·독립 작성자가 없어도 진단용 실험 준비는 계속한다. 다만 **독립 Blind Holdout 이라고 부를 수 있는 조건**은 코드로 고정한다.
- 문항을 쓴 에이전트(또는 개발자)가 Gold 와 모델 결과를 모두 보며 튜닝까지 했다면 그 세트는 SEALED_HOLDOUT 이 아니다(최대 DIAGNOSTIC).
- 현재 독립 작성자·검수자가 확보되지 않았으므로 SEALED_HOLDOUT 은 **BLOCKED** 다(manifest 가 없으면 항상 BLOCKED).
- 기존 평가셋(DEV10·DEV30·MAX30 review2·보류 B/C·평가은행)은 모두 개발·회귀에 노출됐다 → DEV. 일반화 성능을 주장하는 근거로 쓰지 않는다.
- 공식 비공개 문항·정답은 어디에도 쓰지 않는다(이 모듈은 입력으로 받지 않는다).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STATES = ("DEV", "DIAGNOSTIC", "HOLDOUT_DRAFT", "SEALED_HOLDOUT")

CLAIMS = {
    "DEV": "개발·회귀 세트 — 튜닝에 노출됨. 일반화 성능 근거로 쓰지 않는다",
    "DIAGNOSTIC": "진단용 — 작성자가 결과를 보고 튜닝에 관여. 병목 진단·가설 검증에만 쓰고 일반화를 주장하지 않는다",
    "HOLDOUT_DRAFT": "독립 홀드아웃 초안 — 독립 검수·해시 동결 전. 결과는 잠정이며 봉인 평가로 부르지 않는다",
    "SEALED_HOLDOUT": "봉인 홀드아웃 — 독립 작성·검수·접근 통제·단회 열람 조건 충족. 최종 후보 2개 평가에만 사용",
}

# 기존 평가셋(상대경로는 저장소 기준). 전부 개발·회귀로 노출됐다.
EXISTING_SETS: dict[str, dict[str, str]] = {
    "dev_public": {"path": "eval/dev_public.jsonl", "state": "DEV", "note": "공개 DEV10"},
    "dev_team": {
        "path": "eval/dev_team.jsonl",
        "state": "DEV",
        "note": "팀 DEV30 — 7문항이 REASONING30 은행과 동일(중복 정정 N-0)",
    },
    "max30": {
        "path": "eval/day5_dev_v3.jsonl",
        "state": "DEV",
        "note": "브로슈어 MAX30(정정 전). 개발 중 반복 열람",
    },
    "max30_review2": {
        "path": "eval/day5_dev_v3_review2.jsonl",
        "state": "DEV",
        "note": "D5-025 만 정정된 MAX30 — 개발 회귀(노출)",
    },
    "max30b_heldout": {
        "path": "docs/DAY5_MAX30B_HELDOUT.jsonl",
        "state": "DEV",
        "note": "'보류 B' — 노출된 회귀, 신규 blind 아님",
    },
    "max30c_heldout": {
        "path": "docs/DAY5_MAX30C_HELDOUT.jsonl",
        "state": "DEV",
        "note": "'보류 C' — 노출된 회귀, 신규 blind 아님",
    },
}


# 기존 문항에서 만든 파생 평가셋(새 문항이 아님). 독립 Gold 검수가 끝나지 않았으므로 DIAGNOSTIC 으로만 쓴다.
DERIVED_SETS: dict[str, dict[str, str]] = {
    "no_ev36": {
        "path": "(파생) 기존 근거 없음 고유 36문항 — write_unique_no_evidence_set",
        "state": "DIAGNOSTIC",
        "note": "Gold 상태 unspecified 34·DRAFT_A 2 — 독립 검수 미완. 진단용으로만 쓰고 일반화·정상 거부율의 일반 수치로 인용하지 않는다",
    },
}


# final_live 평가셋 이름 → 등록 이름
SET_ALIASES = {"dev30": "dev_team", "c": "max30c_heldout"}


def set_state(name: str) -> dict[str, str]:
    """평가셋 이름 → 상태·허용 표현. 등록되지 않은 세트는 DIAGNOSTIC(보수적 — 일반화를 주장하지 않는다)."""
    name = SET_ALIASES.get(name, name)
    rec = EXISTING_SETS.get(name) or DERIVED_SETS.get(name)
    state = rec["state"] if rec else "DIAGNOSTIC"
    return {
        "state": state,
        "claim": CLAIMS[state],
        "note": rec["note"] if rec else "미등록 세트 — 진단용으로만",
    }


@dataclass
class SetState:
    name: str
    state: str
    blocked: list[str] = field(default_factory=list)
    claim: str = ""


def classify_existing(repo: Path | None = None) -> dict[str, dict[str, Any]]:
    """기존 평가셋의 상태·존재 여부·문항 수(읽기 전용). repo 가 주어지면 파일이 있는지 본다."""
    out = {}
    for name, rec in EXISTING_SETS.items():
        p = (repo / rec["path"]) if repo else Path(rec["path"])
        n = None
        if p.exists():
            n = sum(1 for x in p.read_text(encoding="utf-8").splitlines() if x.strip())
        out[name] = {**rec, "claim": CLAIMS[rec["state"]], "exists": p.exists(), "n_items": n}
    return out


# ───────────── Blind Holdout 독립성 게이트 ─────────────
SEALED_REQUIREMENTS = (
    ("author_independent", "작성자가 개발자(튜닝 수행자)와 다른 사람이다"),
    ("reviewer_independent", "검수자가 작성자·개발자와 모두 다르다"),
    ("author_saw_no_model_output", "작성자가 모델 결과·실패 사례를 보지 않았다"),
    ("author_did_not_tune", "작성자가 이 세트의 Gold 를 보며 시스템을 튜닝하지 않았다"),
    ("cross_review_done", "원문 대조 교차 검수가 끝났다(작성자≠검수자)"),
    ("hashes_frozen", "질문·Gold·rubric 해시가 동결됐다"),
    ("sealed_access_controlled", "봉인 접근 통제가 기록됐다(열람자·시점)"),
    ("never_exposed", "개발 중 한 번도 열람·평가에 쓰이지 않았다(exposure_count == 0)"),
)


def holdout_gate(manifest: Mapping[str, Any] | None) -> dict[str, Any]:
    """manifest(사람이 기록한 독립성 사실)로 상태를 판정한다. 없거나 모자라면 SEALED_HOLDOUT 은 BLOCKED.

    manifest 키: name, author, reviewer, developers[list], author_saw_model_output, author_tuned_on_it, cross_review_done,
    frozen_hashes{questions,gold,rubric}, sealed_access_controlled, exposure_count, independent_review_started.
    반환: state(가능한 최고 상태), sealed_blocked(미충족 사유), claim(허용되는 표현).
    """
    if not manifest:
        return {
            "state": "DIAGNOSTIC",
            "sealed": "BLOCKED",
            "sealed_blocked": ["독립 작성자·검수자·접근 통제가 확보되지 않음(manifest 없음)"],
            "claim": CLAIMS["DIAGNOSTIC"],
        }
    m = manifest
    devs = {str(x).strip() for x in m.get("developers") or [] if str(x).strip()}
    author, reviewer = str(m.get("author") or "").strip(), str(m.get("reviewer") or "").strip()
    hashes = m.get("frozen_hashes") or {}
    checks = {
        "author_independent": bool(author) and author not in devs,
        "reviewer_independent": bool(reviewer) and reviewer != author and reviewer not in devs,
        "author_saw_no_model_output": m.get("author_saw_model_output") is False,
        "author_did_not_tune": m.get("author_tuned_on_it") is False,
        "cross_review_done": m.get("cross_review_done") is True,
        "hashes_frozen": all(
            isinstance(hashes.get(k), str) and len(hashes[k]) == 64
            for k in ("questions", "gold", "rubric")
        ),
        "sealed_access_controlled": m.get("sealed_access_controlled") is True,
        "never_exposed": m.get("exposure_count") == 0,
    }
    unmet = [f"{k}: {desc}" for k, desc in SEALED_REQUIREMENTS if not checks[k]]
    if not unmet:
        return {
            "state": "SEALED_HOLDOUT",
            "sealed": "READY",
            "sealed_blocked": [],
            "claim": CLAIMS["SEALED_HOLDOUT"],
        }
    if checks["author_independent"] and (
        m.get("independent_review_started") or checks["reviewer_independent"]
    ):
        state = "HOLDOUT_DRAFT"
    else:
        # 작성자가 개발자와 같거나(또는 결과·Gold 를 보고 튜닝) 독립 검수가 시작되지 않았다 → 진단용
        state = "DIAGNOSTIC"
    return {"state": state, "sealed": "BLOCKED", "sealed_blocked": unmet, "claim": CLAIMS[state]}


# ───────────── 근거 없음 문항 재고 (E-04) ─────────────
def norm(q: str) -> str:
    return re.sub(r"\W+", "", q)


def grams(q: str) -> set[str]:
    s = norm(q)
    return {s[i : i + 2] for i in range(len(s) - 1)}


def jaccard(a: str, b: str) -> float:
    ga, gb = grams(a), grams(b)
    return len(ga & gb) / len(ga | gb) if ga and gb else 0.0


TOPIC_RULES = (
    ("price_sales", r"가격|얼마|할인|구매|구입|판매|순위|인기|단종|재고|무상|렌탈"),
    ("service", r"A/?S|수리|보증|서비스\s?센터|고객센터|고장|교체\s?비용|리콜"),
    ("competitor", r"HP|캐논|엡손|삼성|타사|경쟁|다른\s?브랜드"),
    ("off_domain", r"날씨|주식|환율|레시피|영화|맛집|뉴스"),
    ("cost_calc", r"유지비|평균 실제 비용|장당 원|총 .*비용"),
    # 질문자의 현재 기기·환경 값(매뉴얼에 있을 수 없는 실시간·개인 상태)
    (
        "live_state",
        r"(지금|오늘|현재|지난|최근|이번\s?주)|(내|제|우리|저희)\s?(프린터|사무실|회사|팀|기기|DCP|MFC|HL)",
    ),
    # 매뉴얼에 값이 없는 사양·정보(출시일, 해발 고도, 예열 시간, 통신 거리 …)
    ("unlisted_spec", r"출시|해발|예열|워밍업|최대 .*거리|보통 몇 분|Linux|리눅스"),
)


def topic_of(question: str) -> str:
    for name, pat in TOPIC_RULES:
        if re.search(pat, question):
            return name
    return "other"


def iter_items(p: Path) -> Iterable[dict[str, Any]]:
    """평가셋 항목 순회: *.jsonl 은 한 줄 한 문항, *.bank.json(Evaluation Lab 은행)은 {"items":[{"item":{...}}]}."""
    if p.name.endswith(".bank.json"):
        for x in json.loads(p.read_text(encoding="utf-8"))["items"]:
            yield x["item"]
        return
    for ln in p.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            yield json.loads(ln)


def no_evidence_inventory(sources: Mapping[str, Path | str], near: float = 0.6) -> dict[str, Any]:
    """여러 세트에서 근거 없음(answerable=false) 문항을 모아 고유 문항으로 정리한다(정규화 동일·2-gram Jaccard≥near 는 같은 문항).

    각 고유 문항: 출처 세트·qid, gold_status, 주제 분류(결정론 규칙). 분포(주제·출처)와 편향(상위 주제 비중)을 함께 낸다.
    새 문항을 만들지 않는다 — 기존 문항의 출처·유형·Gold 상태만 분류한다.
    """
    uniq: list[dict[str, Any]] = []
    total = 0
    for name, path in sources.items():
        p = Path(path)
        if not p.exists():
            continue
        for it in iter_items(p):
            if it.get("answerable", True):
                continue
            total += 1
            q = it["question"]
            hit = next(
                (
                    u
                    for u in uniq
                    if norm(u["question"]) == norm(q) or jaccard(u["question"], q) >= near
                ),
                None,
            )
            if hit is None:
                uniq.append(
                    {
                        "question": q,
                        "topic": topic_of(q),
                        "gold_status": it.get("gold_status") or "unspecified",
                        "sources": [{"set": name, "qid": it.get("qid")}],
                        "near_duplicate_of": None,
                    }
                )
            else:
                hit["sources"].append({"set": name, "qid": it.get("qid")})
    by_topic: dict[str, int] = {}
    for u in uniq:
        by_topic[u["topic"]] = by_topic.get(u["topic"], 0) + 1
    classified = [v for k, v in by_topic.items() if k != "other"]
    top = (
        max(classified) / len(uniq) if classified else 0.0
    )  # 분류되지 않은 'other' 는 편향으로 세지 않는다
    return {
        "n_rows": total,
        "n_unique": len(uniq),
        "by_topic": dict(sorted(by_topic.items(), key=lambda kv: -kv[1])),
        "top_topic_share": round(top, 3),
        "bias_warning": top >= 0.5,
        "items": uniq,
        "note": "기존 문항의 분류만 — 새 문항 작성 아님. 5%↔15% 차이는 이 표본(수십 문항)으로 판별하지 못한다(Wilson 구간 병기)",
    }


def write_unique_no_evidence_set(
    sources: Mapping[str, Path | str], out: Path, near: float = 1.01
) -> int:
    """고유 근거 없음 문항(첫 출처의 원본 항목 그대로)을 평가셋 JSONL 로 쓴다. 새 문항을 만들지 않는다. 기본 near>1 = 정규화 정확 중복만 합침.

    산출물은 평가 입력일 뿐이며 상태는 DEV(노출됨)다. qid 가 겹치면 뒤 항목은 `<set>:<qid>` 로 바꿔 유일하게 한다.
    """
    seen: list[dict[str, Any]] = []
    used: set[str] = set()
    for name, path in sources.items():
        p = Path(path)
        if not p.exists():
            continue
        for it in iter_items(p):
            if it.get("answerable", True):
                continue
            if any(
                norm(u["question"]) == norm(it["question"])
                or jaccard(u["question"], it["question"]) >= near
                for u in seen
            ):
                continue
            row = dict(it)
            if row["qid"] in used:
                row["qid"] = f"{name}:{row['qid']}"
            used.add(row["qid"])
            seen.append(row)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in seen) + "\n"
    Path(out).write_text(body, encoding="utf-8")
    return len(seen)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """이항 비율의 Wilson 95% 구간 — 소표본 해석 한계를 숫자로 보여 준다."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return (max(0.0, c - h), min(1.0, c + h))


def all_sets_exposed(states: Iterable[str]) -> bool:
    return all(s == "DEV" for s in states)
