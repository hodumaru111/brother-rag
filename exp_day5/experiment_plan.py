"""FINAL 성능 개선 실험(E-03·E-04 및 비교군)의 구성 정의·사전 점검·호출 수/비용 추정. API 호출 0 (파일·설정 읽기만).

- `ARMS`: 실험 구성(arm) 라이브러리. 한 구성 = 기준 YAML + 해석된 설정 덮어쓰기(dotted key) + 파이프라인 런타임 속성.
  각 arm 은 무엇이 바뀌는지(`changes`), 무엇과 비교하는지(`vs`), 결합해야 하는 의존(`couples`), 필요한 자산(`needs`)을 기록한다.
- E-03 사다리: V7(llm_cr) → lean(v16) 의 28개 설정 차이를 **그룹별로 한 번에 하나씩** 바꾼다. 그룹은 두 설정의 실제 차이에서
  자동 도출하고(손으로 적지 않음) 끝점이 lean 설정과 정확히 같음을 시험으로 고정한다. 순방향(V7에 lean 값을 하나씩 더함)과
  역방향(lean 에서 한 그룹만 V7 값으로 되돌림, leave-one-group-out)을 모두 만든다. 데이터는 두 방향 모두 D1(브로슈어 포함, 기존 색인)로
  통일해 신규 임베딩이 필요 없다. V7 원본 1,108청크(브로슈어 없음)는 데이터 축 대조용 별도 arm 이다.
- `estimate_plan`: 실행 전 예상 생성(chat)·임베딩·채점(judge) 호출 수와 비용(전형/가정 최대), 채점 캐시 Hit/Miss 사전 계산. 계획 해시로 승인을 묶는다.
- `verify_inputs`: 데이터·색인·facts 경로와 SHA·차원 점검(읽기 전용).
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .budget_guard import canonical_sha256
from .run_resume import asset_manifest

REMOVE = "__REMOVE__"  # 덮어쓰기 값: 해당 키를 지운다(역방향 그룹에서 lean 전용 키 제거)

# ───────────────────────────── 기준 설정·자산 ─────────────────────────────
CFG_BGE_V16 = (
    "configs/final_preparation/bge_v16.yaml"  # A #143/#144 (D1 + selector + relation + reasoning)
)
CFG_V7 = "configs/experiments/B_hybrid_minmax_rerank_v7_k8_llm_cr.yaml"
CFG_LEAN_V16 = "configs/experiments/B_hybrid_minmax_v16_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
CFG_LEAN_V15 = "configs/experiments/B_hybrid_minmax_v15_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
CFG_V13CX_D1 = "configs/experiments/B_hybrid_minmax_v13cx_bro_v3_d1_xrr20_k5_mx_sq3nx3_r8.yaml"
CFG_V16CX_D1 = "configs/experiments/B_hybrid_minmax_v16cx_bro_v3_d1_xrr20_k5_mx_lean.yaml"
CFG_B2 = "configs/experiments/B_hybrid_minmax_rerank_v8_k8_lite_rw_cov.yaml"

D1 = {
    "data.chunks": "data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl",
    "data.index_dir": "data/index.sub400o3ptf_af_bro_v3_d1",
}
V7_PAGE_DATA_ROOT = (
    "C:/dev/brag-a-v7-regression/ops-data"  # 원본 쪽 단위 1,108청크(브로슈어 없음) — 저장소 밖 자산
)
V7_PAGE = {
    "data.chunks": f"{V7_PAGE_DATA_ROOT}/chunks.jsonl",
    "data.index_dir": f"{V7_PAGE_DATA_ROOT}/index",
}

# 자산 SHA-256 접두(점검용). 출처: ENV_SYNC_AND_NEXT_EXPERIMENTS §data_verify, FINAL_EXPERIMENT_MATRIX 공통 실험 계약
KNOWN_SHA = {
    "data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl": "d36f9127cc9df1ce",
    "data/index.sub400o3ptf_af_bro_v3_d1/index_meta.json": "9740cb55",
    "data/processed/chunks_sub400o3p_tf_af.jsonl": "556be51c",
    "data/processed/chunks.jsonl": "68b2adc8",
    ".cache/day5/build/facts.jsonl": "a8fa1439dc46c348",
}
EXPECTED_DIM = 1536


@dataclass(frozen=True)
class Arm:
    name: str
    group: str  # baseline | e03-forward | e03-reverse | e03-data | native | cx | legacy
    base_config: str = CFG_BGE_V16
    overrides: Mapping[str, Any] = field(default_factory=dict)
    pipe: Mapping[str, Any] = field(default_factory=dict)  # prompt/coverage/hint/partial/order
    changes: tuple[str, ...] = ()  # 기준(vs) 대비 바뀌는 요소
    vs: str | None = None
    couples: tuple[str, ...] = ()  # 분리하지 못하는 결합 요소 → 결합 실험 필요 표시
    needs: tuple[str, ...] = ()  # 필요한 자산 표지(d1, facts, v7-page-data, brochure-embedding …)
    notes: str = ""
    # 구성의 성격: native(그 구성 그대로) | data-unified-comparison(D1 로 데이터를 통일한 비교 구성 — 과거 운영 모델 재현 아님) |
    # historical-reproduction-candidate(원본 데이터 위 과거 설정 재현 후보 — 현재 코드 위에서의 설정 재현일 뿐 과거 코드·점수 재현이 아님)
    fidelity: str = "native"


# 하네스 호환: 기존 final_live.ARMS 의 키 의미(prompt/coverage/hint) + CX 가지의 partial/order
LEGACY: dict[str, Arm] = {
    "v16": Arm(
        "v16",
        "baseline",
        changes=(),
        notes="기준선 = 현재 main 의 bge_v16(= #144 코드). #143 과 동치가 아니다 — n_a144 주석 참조",
    ),
    "v17": Arm("v17", "legacy", pipe={"prompt": "v17_subq_safe"}, vs="v16", changes=("prompt",)),
    "coverage": Arm(
        "coverage", "legacy", pipe={"coverage": True}, vs="v16", changes=("selector.coverage",)
    ),
    "subq_hint": Arm(
        "subq_hint", "legacy", pipe={"hint": True}, vs="v16", changes=("subq.hint_enabled",)
    ),
    # CX(#142) 정책 이식(main 에 옵션이 이미 있음): 개별·결합 효과
    "cx": Arm("cx", "cx", pipe={"prompt": "v16_cx"}, vs="v16", changes=("prompt v16→v16_cx",)),
    "kp": Arm("kp", "cx", pipe={"partial": True}, vs="v16", changes=("keep_partial_answer",)),
    "fl": Arm(
        "fl", "cx", pipe={"order": "first_last"}, vs="v16", changes=("context_order first_last",)
    ),
    "cxall": Arm(
        "cxall",
        "cx",
        pipe={"prompt": "v16_cx", "partial": True, "order": "first_last"},
        vs="v16",
        changes=("prompt", "keep_partial_answer", "context_order"),
        couples=("prompt v16_cx 는 keep_partial·first_last 와 함께 설계됨",),
    ),
}

# ───────────────────────────── E-03 사다리 (자동 도출) ─────────────────────────────
GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 이름, 이 그룹에 속하는 설정 키 접두(앞에서부터 처음 맞는 그룹에 배정)
    ("rerank", ("optimization.llm_rerank.", "optimization.local_rerank.", "retrieval.rerank.")),
    ("verify", ("optimization.verify.",)),
    ("evidence_count", ("top_k_final", "optimization.doc_coverage.")),
    ("extra_rows", ("optimization.extra_rows.",)),
    ("decomposition", ("optimization.rewrite.", "generation.reasoning_effort_by_purpose.")),
    ("prompt", ("generation.prompt_version",)),
)
DATA_KEYS = ("data.chunks", "data.index_dir")
# 분리할 수 없는 결합(한 실험에서 따로 바꾸면 해석이 틀어진다). 결합 arm 은 사다리 결과를 본 뒤 필요할 때 추가한다.
COUPLES = {
    "rerank": (
        "evidence_count: top_n·후보 수는 근거 수와 같이 설계됨",
        "data: 로컬 BGE 발췌 길이는 D1 청크 길이에 맞춰짐",
    ),
    "verify": ("prompt: v16 프롬프트는 verify 없이 동작하도록 줄인 지시",),
    "evidence_count": (
        "rerank: rerank.top_n ≥ top_k_final",
        "extra_rows: 근거 수와 보충 칸은 같은 토큰 예산을 나눔",
    ),
    "extra_rows": ("evidence_count", "rerank: local_rerank.next_chunks 와 이웃 조각 중복 가능"),
    "decomposition": ("rerank: 분해 검색어 수가 rerank 후보 풀을 정함",),
    "prompt": ("verify", "decomposition: 프롬프트가 분해 결과 사용을 가정"),
}


def flatten(d: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, Mapping):
            out.update(flatten(v, prefix + k + "."))
        else:
            out[prefix + k] = v
    return out


def apply_overrides(cfg: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """dotted key 덮어쓰기(깊은 복사본 반환). 값이 REMOVE 면 키를 지운다."""
    out = copy.deepcopy(cfg)
    for key, val in overrides.items():
        parts = key.split(".")
        node = out
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        if val == REMOVE:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = copy.deepcopy(val)
    return out


def group_of(key: str) -> str | None:
    for name, prefixes in GROUPS:
        if any(key == p or key.startswith(p) for p in prefixes):
            return name
    return None


def derive_groups(
    v7_cfg: Mapping[str, Any], lean_cfg: Mapping[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
    """(순방향 그룹: key→lean 값, 역방향 그룹: key→V7 값 또는 REMOVE, 미배정 키). 데이터 키·name 은 제외한다."""
    a, b = flatten(v7_cfg), flatten(lean_cfg)
    fwd: dict[str, dict[str, Any]] = {n: {} for n, _ in GROUPS}
    rev: dict[str, dict[str, Any]] = {n: {} for n, _ in GROUPS}
    unassigned: list[str] = []
    for k in sorted(set(a) | set(b)):
        if k == "name" or k in DATA_KEYS or a.get(k, REMOVE) == b.get(k, REMOVE):
            continue
        g = group_of(k)
        if g is None:
            unassigned.append(k)
            continue
        if k in b:
            fwd[g][k] = b[k]
        else:  # lean 에 없는 V7 전용 키: 순방향에서는 유지(지우지 않음 — 비활성 플래그가 다른 키에 있다)
            pass
        rev[g][k] = a[k] if k in a else REMOVE
    return fwd, rev, unassigned


def build_e03_arms(v7_cfg: Mapping[str, Any], lean_cfg: Mapping[str, Any]) -> dict[str, Arm]:
    fwd, rev, unassigned = derive_groups(v7_cfg, lean_cfg)
    if unassigned:
        raise ValueError(f"E-03 그룹에 배정되지 않은 설정 차이: {unassigned}")
    arms: dict[str, Arm] = {}
    base_d1 = dict(D1)
    arms["e03_v7_d1"] = Arm(
        "e03_v7_d1",
        "e03-forward",
        base_config=CFG_V7,
        overrides=base_d1,
        changes=("data: V7 원본 쪽 단위 → D1(브로슈어 포함 3,299청크)",),
        vs=None,
        couples=("data: V7 설정은 쪽 단위 청크 기준으로 튜닝됨(청킹·길이 변수가 함께 바뀜)",),
        needs=("d1",),
        fidelity="data-unified-comparison",
        notes="사다리 시작점: V7 계열 설정(llm rerank 40·verify_v4·top_k 8)을 D1 데이터 위에 적용한 **비교 구성**. Day-2 당시 실제 운영 V7(쪽 단위 1,108청크·그때의 코드)이 아니다",
    )
    prev_over = dict(base_d1)
    prev = "e03_v7_d1"
    for name, _ in GROUPS:
        if not fwd[name]:
            continue
        prev_over = {**prev_over, **fwd[name]}
        an = f"e03_f_{name}"
        arms[an] = Arm(
            an,
            "e03-forward",
            base_config=CFG_V7,
            overrides=dict(prev_over),
            changes=(f"{name}: V7 → lean 값 {len(fwd[name])}개 키",),
            vs=prev,
            couples=COUPLES[name],
            needs=("d1",),
            fidelity="data-unified-comparison",
        )
        prev = an
    for name, _ in GROUPS:
        if not rev[name]:
            continue
        an = f"e03_r_{name}"
        arms[an] = Arm(
            an,
            "e03-reverse",
            base_config=CFG_LEAN_V16,
            overrides={**base_d1, **rev[name]},
            changes=(f"{name}: lean → V7 값으로 되돌림 {len(rev[name])}개 키(나머지는 lean)",),
            vs="e03_lean_d1",
            couples=COUPLES[name],
            needs=("d1",),
            fidelity="data-unified-comparison",
        )
    arms["e03_lean_d1"] = Arm(
        "e03_lean_d1",
        "e03-reverse",
        base_config=CFG_LEAN_V16,
        overrides=dict(base_d1),
        changes=("data: lean(4종 sub400) → D1",),
        vs=None,
        needs=("d1",),
        fidelity="data-unified-comparison",
        notes="사다리 끝점 = 역방향의 기준. 끝점 설정 == lean 설정(시험으로 고정). 데이터는 D1 로 통일한 비교 구성",
    )
    arms["e03_v7_page"] = Arm(
        "e03_v7_page",
        "e03-data",
        base_config=CFG_V7,
        overrides=dict(V7_PAGE),
        changes=("data: D1 → V7 원본 쪽 단위 1,108청크(공식 4종, 브로슈어 없음)",),
        vs="e03_v7_d1",
        couples=(
            "브로슈어 근거 문항은 이 데이터에 답이 없다 → 비교는 브로슈어 근거 없는 문항 부분집합으로",
        ),
        needs=("v7-page-data",),
        fidelity="historical-reproduction-candidate",
        notes="데이터·청킹 축 단독 비교. V7 원본 데이터 위의 V7 설정 — 과거 운영 V7 의 **재현 후보**이나 현재 main 코드 위에서의 설정 재현이며 Day-2 점수의 재현이 아니다. 브로슈어 포함 쪽 단위 색인은 없다(14쪽 임베딩은 별도 승인, 이번 범위 아님)",
    )
    return arms


def native_arms() -> dict[str, Arm]:
    """매트릭스 N0~N5 중 병목 판별에 쓰는 native 번들(시스템 비교 — 단일 기법 효과로 해석하지 않는다)."""
    return {
        "n_a144": Arm(
            "n_a144",
            "native",
            CFG_BGE_V16,
            changes=("A #144 현구성 그대로",),
            notes="A #144 를 **대표 후보로 선택**했다(실행 비용 절감). #143 과 동치라서 합친 것이 아니다 — 해석된 설정은 api.companion_footnotes 하나만 다르나(#143 하네스는 companion=True 를 하드코딩) 코드 경로가 다르다: #144 는 rows_quota 일 때 행 후보 풀 ×3(rows_pool_factor)과 질문 관련도 행 정렬(order_rows(question))을 쓴다. 현재 main 코드로는 #143 동작을 재현할 수 없어 #143 arm 은 두지 않는다(저장된 #143 기록만 참고)",
            needs=("d1", "facts"),
        ),
        "n_v16cx": Arm(
            "n_v16cx",
            "native",
            CFG_V16CX_D1,
            changes=("V16CX native(lean+CX 옵션, D1)",),
            needs=("d1",),
        ),
        "n_v13cx": Arm(
            "n_v13cx", "native", CFG_V13CX_D1, changes=("V13CX native(sq3nx3, D1)",), needs=("d1",)
        ),
        "n_v15": Arm(
            "n_v15",
            "native",
            CFG_LEAN_V15,
            overrides=dict(D1),
            changes=("V15 lean(D1 연결)",),
            needs=("d1",),
        ),
        "n_b2": Arm(
            "n_b2",
            "native",
            CFG_B2,
            overrides=dict(D1),
            changes=("C B2(v8 lite rw cov, D1 연결)",),
            needs=("d1",),
        ),
    }


def e04_arms() -> dict[str, Arm]:
    """E-04 거부 정책 암: 모두 bge_v16 위에서 정책 요소 하나씩(설정으로 구분 가능). 사이드카 라벨·부분 답변 세트가 있어야 의미가 있다."""
    return {
        "e04_base": Arm("e04_base", "e04", changes=("기준: v16 거부 규칙",), needs=("d1", "facts")),
        "e04_cx": Arm(
            "e04_cx",
            "e04",
            pipe={"prompt": "v16_cx"},
            vs="e04_base",
            changes=("답변 완전성 지침(v16_cx)",),
            needs=("d1", "facts"),
        ),
        "e04_kp": Arm(
            "e04_kp",
            "e04",
            pipe={"partial": True},
            vs="e04_base",
            changes=("keep_partial_answer(부분 답변 유지)",),
            needs=("d1", "facts"),
        ),
        "e04_cx_kp": Arm(
            "e04_cx_kp",
            "e04",
            pipe={"prompt": "v16_cx", "partial": True},
            vs="e04_base",
            changes=("v16_cx + keep_partial",),
            couples=("v16_cx 는 부분 답변 유지를 전제로 한 지침",),
            needs=("d1", "facts"),
        ),
        "e04_tri": Arm(
            "e04_tri",
            "e04",
            overrides={"optimization.reasoning.partial_facts": True},
            vs="e04_base",
            changes=("TRUE/FALSE/UNKNOWN 결정론 추론의 부분 사실 사용(reasoning.partial_facts)",),
            couples=("구조적 검증은 '존재'만 보증 — 의미 검증은 아님(D-10)",),
            needs=("d1", "facts"),
            notes="기능 목록 FALSE 전파는 #143 에서 제거됨. 이 암은 UNKNOWN 을 근거 부족 답변에 반영하는 정도만 본다",
        ),
    }


def completeness_arms() -> dict[str, Arm]:
    """FINAL 생성 완결성 후보(F1·F2·F3). 모두 기준 n_a144(=F0, 기존 #144 구성) 위에 `optimization.generation_completeness.*` 플래그만 켠다.
    F0 는 별도 arm 을 만들지 않는다 — 기존 n_a144 (플래그 키 자체가 없는 설정)가 곧 F0 이고, 저장된 S1 기록을 계약 동일성 확인 뒤 재사용한다."""
    gc = "optimization.generation_completeness"
    f1 = {f"{gc}.requirement_aware.enabled": True}
    f2 = {f"{gc}.relation_check.enabled": True, f"{gc}.relation_check.attach": True}
    f3 = {f"{gc}.selective_verify.enabled": True}
    common = {"needs": ("d1", "facts"), "vs": "n_a144"}
    return {
        "gc_f1": Arm(
            "gc_f1",
            "completeness",
            overrides=f1,
            changes=("F1 요구 항목 점검표(복합 질문에만 질문 뒤 점검표 추가, 호출 0)",),
            **common,
        ),
        "gc_f1_ext": Arm(
            "gc_f1_ext",
            "completeness",
            base_config="configs/final/final_base_ext.yaml",
            changes=(
                "F1_EXT: F1 복합 질문 감지 확장(조건 소거·순서·전제·조건 결합 등, 호출 0, 검색 불변)",
            ),
            vs="gc_f1",
            needs=("d1", "facts"),
            notes="비교 기준 gc_f1 은 저장된 P2a 기록(재사용). 합성 질문 감지 평가만 있고 실제 답변 효과는 미측정",
        ),
        "gc_f1_safe": Arm(
            "gc_f1_safe",
            "completeness",
            base_config="configs/final/final_base_safe.yaml",
            changes=(
                "F1_SAFE: 점검표 머리말이 근거 계약(전부 근거 없음→INSUFFICIENT_EVIDENCE)을 우선(호출 0)",
            ),
            vs="gc_f1",
            needs=("d1", "facts"),
            notes="독립 평가(B)에서 F1 이 근거 없음 정상 거부를 7/8→1/8 로 떨어뜨린 회귀의 보완 후보. 정상 거부 회복은 미입증",
        ),
        "gc_f1_ext_safe": Arm(
            "gc_f1_ext_safe",
            "completeness",
            base_config="configs/final/final_base_ext_safe.yaml",
            changes=("F1_EXT + F1_SAFE 머리말",),
            vs="gc_f1_ext",
            needs=("d1", "facts"),
        ),
        "gc_f2": Arm(
            "gc_f2",
            "completeness",
            overrides=f2,
            changes=("F2 관계 점검 + 인용 근거의 조건 문장 원문 덧붙임(호출 0)",),
            notes="구조적 연결 점검이며 의미 검증이 아니다. 덧붙이는 것은 이미 인용한 청크의 원문 문장뿐",
            **common,
        ),
        "gc_f1f2": Arm(
            "gc_f1f2",
            "completeness",
            overrides={**f1, **f2},
            changes=("F1 + F2",),
            couples=(
                "F2 의 premise/model 점검은 F1 점검표가 있을 때 의미가 커진다 — 결합 효과는 gc_f1·gc_f2 단독과 비교",
            ),
            **common,
        ),
        "gc_f3": Arm(
            "gc_f3",
            "completeness",
            overrides=f3,
            changes=("F3 위험 신호가 있는 질문만 검증 1회 추가(verify_c1, 신호 없으면 호출 0)",),
            notes="F1·F2 없이도 구조 점검 결과로 신호를 만든다. 전체 검증으로 되돌리지 않는다(compound_always 기본 꺼짐)",
            **common,
        ),
        "final_retrieval": Arm(
            "final_retrieval",
            "completeness",
            base_config="configs/final/final_retrieval.yaml",
            changes=(
                "FINAL_BASE(#144+F1) + 기존 selector.term_coverage(기존 후보에서만 핵심어 보충, 호출 0)",
            ),
            vs="gc_f1",
            needs=("d1", "facts"),
            notes="비교 기준 gc_f1 은 저장된 P2a 기록(재사용). 발동 문항이 적어(저장 재생 3.3%) 효과는 발동 문항 단위로만 해석한다",
        ),
        "gc_f1f2f3": Arm(
            "gc_f1f2f3",
            "completeness",
            overrides={**f1, **f2, **f3},
            changes=("F1 + F2 + F3",),
            couples=("F3 신호는 F2 점검 결과를 쓰고, 검증 프롬프트는 F1 점검표를 질문으로 본다",),
            **common,
        ),
    }


def load_arm_library(loader: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Arm]:
    """전체 arm 라이브러리(레거시+CX+native+E-03+E-04+생성 완결성). loader 는 YAML 해석 함수(기본 brag.config.load_config)."""
    if loader is None:
        from brag.config import load_config as loader  # noqa: PLW0127
    lib: dict[str, Arm] = {}
    lib.update(LEGACY)
    lib.update(native_arms())
    lib.update(e04_arms())
    lib.update(completeness_arms())
    lib.update(build_e03_arms(loader(CFG_V7), loader(CFG_LEAN_V16)))
    return lib


# ───────────────────────────── 구성 해석·점검 ─────────────────────────────
def resolve_arm_config(
    arm: Arm,
    loader: Callable[[str], dict[str, Any]],
    asset_roots: Iterable[Path | str] = (),
) -> dict[str, Any]:
    """arm 의 해석된 설정: 기준 YAML + 덮어쓰기. 자산 경로(데이터·색인·facts)는 cwd 에 없으면 asset_roots 에서 찾아 절대경로로 바꾼다.

    경로 해석 때문에 계획 해시가 달라지지 않도록 해시는 `arm_fingerprint` 가 해석 전 설정으로 따로 계산한다.
    """
    cfg = apply_overrides(loader(arm.base_config), arm.overrides)
    roots = [Path(r) for r in asset_roots]
    for key in ("data.chunks", "data.index_dir"):
        _resolve_rel(cfg, key, roots)
    for sec in ("selector", "reasoning", "relation"):
        node = cfg.get("optimization", {}).get(sec)
        if isinstance(node, dict) and isinstance(node.get("facts"), str):
            _resolve_rel(cfg, f"optimization.{sec}.facts", roots)
    return cfg


def _get(cfg: Mapping[str, Any], dotted: str) -> Any:
    node: Any = cfg
    for p in dotted.split("."):
        node = node[p]
    return node


def _resolve_rel(cfg: dict[str, Any], dotted: str, roots: list[Path]) -> None:
    try:
        val = _get(cfg, dotted)
    except (KeyError, TypeError):
        return
    if not isinstance(val, str):
        return
    p = Path(val)
    if p.is_absolute() or p.exists():
        return
    for r in roots:
        if (r / p).exists():
            parts = dotted.split(".")
            node = cfg
            for q in parts[:-1]:
                node = node[q]
            node[parts[-1]] = str(r / p)
            return


def arm_fingerprint(arm: Arm, loader: Callable[[str], dict[str, Any]]) -> str:
    """해석된 설정(자산 경로 해석 전) + 런타임 속성의 해시 — 계획 해시에 쓴다."""
    cfg = apply_overrides(loader(arm.base_config), arm.overrides)
    return canonical_sha256({"cfg": cfg, "pipe": dict(arm.pipe)})


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def verify_inputs(cfg: Mapping[str, Any], needs: Iterable[str] = ()) -> dict[str, Any]:
    """한 arm 의 데이터·색인·facts 점검(읽기 전용). status: READY | MISSING | MISMATCH, problems 목록."""
    problems: list[str] = []
    info: dict[str, Any] = {}
    data = cfg.get("data", {})
    chunks = Path(data["chunks"]) if data.get("chunks") else None
    idx = Path(data.get("index_dir", ""))
    if chunks is not None and not chunks.exists():
        problems.append(f"MISSING 청크 파일 {chunks}")
    elif chunks is not None:
        h = _sha(chunks)
        info["chunks_sha256"] = h
        exp = next(
            (
                v
                for k, v in KNOWN_SHA.items()
                if chunks.as_posix().endswith(k) or k.endswith(chunks.name)
            ),
            None,
        )
        if exp and not h.startswith(exp):
            problems.append(f"MISMATCH 청크 SHA {h[:12]} != 기대 {exp}")
    meta = idx / "index_meta.json"
    if not meta.exists():
        problems.append(f"MISSING 색인 메타 {meta}")
    else:
        m = json.loads(meta.read_text(encoding="utf-8"))
        info["index_dimension"] = m.get("dimension")
        info["index_meta_sha256"] = _sha(meta)
        if m.get("dimension") != EXPECTED_DIM:
            problems.append(f"MISMATCH 색인 차원 {m.get('dimension')} != {EXPECTED_DIM}")
    if "facts" in set(needs):
        for sec in ("selector", "reasoning", "relation"):
            f = cfg.get("optimization", {}).get(sec, {}).get("facts")
            if isinstance(f, str):
                if not Path(f).exists():
                    problems.append(f"MISSING facts {f}")
                else:
                    h = _sha(Path(f))
                    info["facts_sha256"] = h
                    if not h.startswith(KNOWN_SHA[".cache/day5/build/facts.jsonl"]):
                        problems.append(f"MISMATCH facts SHA {h[:12]}")
                break
    if "brochure-embedding" in set(needs):
        problems.append("BLOCKED 브로슈어 포함 쪽 단위 색인 없음 — 14쪽 임베딩은 별도 승인 대상")
    status = (
        "READY"
        if not problems
        else ("MISMATCH" if any(p.startswith("MISMATCH") for p in problems) else "MISSING")
    )
    if not problems:
        # 실행 계약과 같은 자산 해시(청크·색인의 모든 파일·facts) — 승인(plan_sha256)이 실제 데이터 내용에 묶이게 한다.
        # run_resume.asset_manifest 를 재사용(중복 구현 없음)하고 계획 파일에는 개수와 요약 해시만 남긴다
        manifest = asset_manifest(dict(cfg))
        info["assets_manifest_sha256"] = canonical_sha256(manifest)
        info["index_files"] = len(manifest.get("index", {}))
    return {"status": status, "problems": problems, **info}


# ───────────────────────────── 계획·추정 ─────────────────────────────
@dataclass(frozen=True)
class PlanEntry:
    arm: str
    set: str
    qids: tuple[str, ...]
    draw: int


# 문항당 호출 프로파일. lean 은 2026-11-29 저장 #144 실행(max30 60건·dev30 30건)에서 실측, v7 은 과거 보고 기반 가정(이 하네스 실측 아님).
PROFILES: dict[str, dict[str, Any]] = {
    "lean": {
        "chat_typical": 2.0,
        "embedding_typical": 0.87,
        "cost_typical": 0.00051,
        "tokens_typical": 3672,
        "basis": "measured: .cache/final/fix v16 max30 r1·r2 + dev30 (rewrite 1 + generate 1, embedding 0.87/문항, $0.0005/문항)",
    },
    "v7": {
        "chat_typical": 4.0,
        "embedding_typical": 3.0,
        "cost_typical": 0.0033,
        "tokens_typical": 29900,
        "basis": "ASSUMPTION: Day-2 v7 기록(문항당 약 2.9~3.0만 토큰·$0.0033). 이 하네스 실측이 아니므로 보정 시범 실행으로 대체해야 함",
    },
}
JUDGE_PROFILE = {
    "cost_per_call": 9.2e-05,
    "tokens_in": 528,
    "tokens_out": 78,
    "basis": "measured: .cache/final/fix/judge_calls.jsonl 78건 평균",
}
# F3(선택 검증): 신호가 있는 질문만 호출하므로 실제는 일부 문항이지만, 계획·승인 상한은 **전 문항이 검증되는 상한**으로 잡는다
# (저장 #144 기록 재생에서 신호 비율은 MAX30 14%·DEV30 7% — 재생 추정일 뿐 실측이 아니다). 검증 1회 ≈ 생성 1회 규모의 입력
GC_VERIFY_COST_CEILING = 0.0005
COST_MAX_MULT = 3.0  # 가정 최대 = 전형 × 3 (원본 가드 규칙). 상한 비용은 보장값이 아니다


def family_of(cfg: Mapping[str, Any]) -> str:
    opt = cfg.get("optimization", {})
    heavy = bool(opt.get("llm_rerank", {}).get("enabled")) or bool(
        opt.get("verify", {}).get("enabled")
    )
    return "v7" if heavy else "lean"


def gc_verify_enabled(cfg: Mapping[str, Any]) -> bool:
    gc = cfg.get("optimization", {}).get("generation_completeness") or {}
    return bool((gc.get("selective_verify") or {}).get("enabled"))


def chat_stages(cfg: Mapping[str, Any]) -> dict[str, int]:
    """문항당 전형 chat 호출의 단계별 개수(설정의 단계 on/off 에서 도출). 합 == chat_calls_per_question 의 전형."""
    opt = cfg.get("optimization", {})
    stages = {
        "rewrite": int(bool(opt.get("rewrite", {}).get("enabled"))),
        "rerank": int(bool(opt.get("llm_rerank", {}).get("enabled"))),
        "generate": 1,
        "verify": int(bool(opt.get("verify", {}).get("enabled"))),
    }
    if gc_verify_enabled(cfg):  # 켜진 설정에만 키가 생긴다(꺼진 구성의 기존 출력은 그대로)
        stages["gc_verify"] = 1
    return stages


def chat_calls_per_question(cfg: Mapping[str, Any]) -> tuple[float, float]:
    """(전형, 최대) 문항당 chat 호출 수 — 설정의 단계 on/off 와 재시도에서 도출."""
    opt = cfg.get("optimization", {})
    typical = 1.0  # generate
    typical += 1.0 if opt.get("rewrite", {}).get("enabled") else 0.0
    typical += 1.0 if opt.get("llm_rerank", {}).get("enabled") else 0.0
    typical += 1.0 if opt.get("verify", {}).get("enabled") else 0.0
    typical += 1.0 if gc_verify_enabled(cfg) else 0.0  # 상한 가정: 전 문항 검증
    retries = int(cfg.get("max_retries", 1))
    mx = typical * (retries + 1) + (1.0 if opt.get("cite_repair", {}).get("enabled") else 0.0)
    return typical, mx


def reference_profile(run_dirs: Iterable[Path]) -> dict[str, Any]:
    """저장된 실행 기록(records.jsonl)에서 문항당 호출·비용 실측 프로파일을 만든다(읽기 전용)."""
    n = 0
    chat = emb = 0
    cost = 0.0
    tok = 0
    for d in run_dirs:
        f = Path(d) / "records.jsonl"
        if not f.exists():
            continue
        for ln in f.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            n += 1
            for c in r.get("llm_calls", []):
                if c.get("model", "").startswith("text-embedding"):
                    emb += 1
                else:
                    chat += 1
                cost += c.get("cost_usd", 0.0)
                tok += c.get("input_tokens", 0) + c.get("output_tokens", 0)
    if not n:
        raise ValueError("참조 실행 기록이 비어 있다")
    return {
        "chat_typical": chat / n,
        "embedding_typical": emb / n,
        "cost_typical": cost / n,
        "tokens_typical": tok / n,
        "basis": f"measured from {n} stored records",
    }


def count_done(dest: Path) -> set[str]:
    f = Path(dest) / "records.jsonl"
    if not f.exists():
        return set()
    return {json.loads(x)["qid"] for x in f.read_text(encoding="utf-8").splitlines() if x.strip()}


def judge_cache_misses(
    items: Mapping[str, dict], recs: Mapping[str, dict], grader: Any
) -> tuple[int, int]:
    """(채점 대상 고유 답변 수, 캐시 Miss 수) — 기존 기록을 새 채점 계약 지문으로 조회해 정확히 센다. 호출하지 않는다."""
    seen: set[str] = set()
    miss: set[str] = set()
    for q, r in recs.items():
        it = items.get(q)
        if it is None or not it["answerable"] or r.get("status") != "answered":
            continue
        ans = r.get("answer") or ""
        if not ans.strip() or not (it.get("key_facts") or []):
            continue
        k = grader.identity(it, ans)
        seen.add(k)
        if grader.cached(it, ans) is None:
            miss.add(k)
    return len(seen), len(miss)


def estimate_plan(
    entries: list[PlanEntry],
    arm_cfgs: Mapping[str, Mapping[str, Any]],
    items_by_set: Mapping[str, Mapping[str, dict]],
    *,
    out_dir: Path | None = None,
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
    judge_cache_hits: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """실행 전 호출 수·비용 추정(남은 문항만: out_dir 에 이미 기록된 문항은 뺀다). 모두 추정이며 보장값이 아니다.

    - chat: 전형 = 설정 단계 합, 최대 = ×(재시도+1) (+cite_repair)
    - embedding: 전형 = 프로파일, 최대 = 문항당 5×(재시도+1) (검색어 최대 4 + 문서 보장 1, 원본 가드 규칙)
    - judge: 전형 = 남은 정답형 문항 수(캐시 Miss 가정 100%), 최대 = ×(채점 재시도 2 × 클라이언트 재시도+1)
    - cost: 전형 = 프로파일 문항당 비용, 가정 최대 = ×3
    """
    from .llm_grade import MAX_ATTEMPTS

    prof = dict(PROFILES)
    prof.update(profiles or {})
    rows = []
    tot = {
        "questions": 0,
        "chat_calls_typical": 0.0,
        "chat_calls_max": 0,
        "embedding_calls_typical": 0.0,
        "embedding_calls_max": 0,
        "judge_calls_typical": 0,
        "judge_calls_max": 0,
        "cost_usd_typical": 0.0,
        "cost_usd_assumed_max": 0.0,
    }
    for e in entries:
        cfg = arm_cfgs[e.arm]
        fam = family_of(cfg)
        p = prof[fam]
        items = items_by_set[e.set]
        done = count_done(out_dir / e.arm / e.set / f"r{e.draw}") if out_dir else set()
        todo = [q for q in e.qids if q not in done]
        n = len(todo)
        n_ans = sum(1 for q in todo if items[q]["answerable"])
        retries = int(cfg.get("max_retries", 1))
        c_typ, c_max = chat_calls_per_question(cfg)
        chat_typ = n * max(c_typ, 0.0)
        chat_max = int(n * c_max)
        emb_typ = n * p["embedding_typical"]
        emb_max = n * 5 * (retries + 1)
        hits = (judge_cache_hits or {}).get(f"{e.arm}/{e.set}/r{e.draw}", 0)
        j_typ = max(0, n_ans - hits)
        j_max = j_typ * MAX_ATTEMPTS * (retries + 1)
        q_cost = p["cost_typical"] + (GC_VERIFY_COST_CEILING if gc_verify_enabled(cfg) else 0.0)
        cost_typ = n * q_cost + j_typ * JUDGE_PROFILE["cost_per_call"]
        cost_max = n * q_cost * COST_MAX_MULT + j_max * JUDGE_PROFILE["cost_per_call"]
        rows.append(
            {
                "arm": e.arm,
                "set": e.set,
                "draw": e.draw,
                "family": fam,
                "profile_basis": p["basis"],
                "questions_total": len(e.qids),
                "questions_remaining": n,
                "chat_calls_typical": round(chat_typ, 1),
                "chat_by_stage_typical": {k: v * n for k, v in chat_stages(cfg).items()},
                "chat_calls_max": chat_max,
                "embedding_calls_typical": round(emb_typ, 1),
                "embedding_calls_max": emb_max,
                "judge_calls_typical": j_typ,
                "judge_calls_max": j_max,
                "cost_usd_typical": round(cost_typ, 4),
                "cost_usd_assumed_max": round(cost_max, 4),
            }
        )
        tot["questions"] += n
        for k in (
            "chat_calls_typical",
            "embedding_calls_typical",
            "judge_calls_typical",
            "cost_usd_typical",
        ):
            tot[k] += rows[-1][k]
        for k in (
            "chat_calls_max",
            "embedding_calls_max",
            "judge_calls_max",
            "cost_usd_assumed_max",
        ):
            tot[k] += rows[-1][k]
    tot = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in tot.items()}
    return {
        "rows": rows,
        "totals": tot,
        "assumptions": {
            "profiles": {k: {a: b for a, b in v.items()} for k, v in prof.items()},
            "judge": JUDGE_PROFILE,
            "cost_max_multiplier": COST_MAX_MULT,
            "note": "추정이며 보장값이 아니다. 호출 수 상한은 로컬 하드 가드, 비용은 근사(공급자 한도 아님). v7 계열은 가정 프로파일 — 보정 시범 실행 후 갱신",
        },
    }


def plan_sha256(
    entries: list[PlanEntry],
    fingerprints: Mapping[str, str],
    set_sha: Mapping[str, str],
    contract: Mapping[str, Any],
) -> str:
    """승인에 묶는 계획 해시: 어떤 arm(해석된 설정 해시)을 어느 평가셋(파일 해시)의 어느 문항에서 몇 회차 돌리는지 + 채점 계약·실행 모드."""
    return canonical_sha256(
        {
            "entries": [[e.arm, e.set, list(e.qids), e.draw] for e in entries],
            "arms": dict(fingerprints),
            "sets": dict(set_sha),
            "contract": dict(contract),
        }
    )


def summarize_plan_table(estimate: Mapping[str, Any]) -> str:
    lines = [
        f"{'arm':20}{'set':8}{'r':>2}{'남은문항':>8}{'chat(전형/최대)':>16}{'emb(전형/최대)':>15}{'judge(전형/최대)':>17}{'비용$(전형/가정최대)':>22}"
    ]
    for r in estimate["rows"]:
        lines.append(
            f"{r['arm']:20}{r['set']:8}{r['draw']:>2}{r['questions_remaining']:>8}"
            f"{r['chat_calls_typical']:>9.0f}/{r['chat_calls_max']:<6}"
            f"{r['embedding_calls_typical']:>8.0f}/{r['embedding_calls_max']:<6}"
            f"{r['judge_calls_typical']:>9}/{r['judge_calls_max']:<7}"
            f"{r['cost_usd_typical']:>12.4f}/{r['cost_usd_assumed_max']:<8.4f}"
        )
    t = estimate["totals"]
    lines.append(
        f"{'합계':20}{'':8}{'':>2}{t['questions']:>8}{t['chat_calls_typical']:>9.0f}/{t['chat_calls_max']:<6}"
        f"{t['embedding_calls_typical']:>8.0f}/{t['embedding_calls_max']:<6}{t['judge_calls_typical']:>9}/{t['judge_calls_max']:<7}"
        f"{t['cost_usd_typical']:>12.4f}/{t['cost_usd_assumed_max']:<8.4f}"
    )
    return "\n".join(lines)
