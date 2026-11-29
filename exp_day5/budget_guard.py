"""유료 호출 예산 가드 + 승인 기록 검증 — 기존 V7 회귀 도구(`brag-a-v7-regression/v7_regression.py`, 11/24, 저장소 밖 도구)의
`Budget`·`install_*`·승인 스키마 v2 검증을 **재사용(이식)**한 것이다. 새 기능을 만든 것이 아니라 다음만 일반화했다:
- 호출 종류를 chat(파이프라인)·judge(채점기)·embedding 으로 나누고 각각 호출 수 상한을 둔다(원본: chat·embedding).
- 승인 기록을 특정 단계(stage)·청크 해시 대신 **계획 해시(plan_sha256)** 에 묶는다 — 다른 계획에 승인을 재사용할 수 없다.
- 호출별 이벤트 원장(start→end, 문항 scope 포함)이 정본이다. 중단 후 재개하면 원장에서 다시 계산해 **누적**으로 상한을 적용하고, 응답을 못 받은 호출은 사용량 UNKNOWN 으로 센다(추정 금지).
- 비용 상한이 호출 전 최악 추정으로 한 번 더 막는다(원본 방식 그대로).

한계(원본과 같음): 이 가드는 **공급자가 강제하는 지출 한도가 아니다**. 호출 수는 로컬 하드 상한, 비용은 근사다. 시간 초과·실패·SDK 숨은
재시도의 사용량은 셀 수 없다(SDK 재시도는 `install_no_sdk_retry` 로 끈 상태에서 쓴다). 승인 없이는 어떤 유료 호출도 만들지 않는다.

`BudgetAbort` 는 BaseException 이다 — 파이프라인의 `except Exception` 에 삼켜져 '오류 문항'으로 기록되지 않고 하네스까지 올라온다.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .scope_ctx import current_scope


class BudgetAbort(BaseException):
    """예산·정지·429·사용량 불명으로 실행을 중단한다. 이 문항의 결과는 기록하지 않는다(하네스가 폐기)."""


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()


# ───────────────────────────── 승인 기록 검증 (스키마 v2 이식) ─────────────────────────────
def _provider_limit_problems(a: dict) -> list[str]:
    """공급자 지출 한도 상태: enforced | not_enforced | unknown. '한도 없음'을 임의 금액으로 바꾸지 않는다(원본 규칙 그대로)."""
    status = a.get("provider_limit_status")
    if status is None:
        status = (
            "enforced"
            if _num(a.get("provider_hard_limit_usd")) and a.get("provider_hard_limit_usd", 0) > 0
            else "unknown"
        )
    if status == "enforced":
        if (
            not _num(a.get("provider_hard_limit_usd"))
            or a["provider_hard_limit_usd"] <= 0
            or not str(a.get("provider_hard_limit_confirmed_by", "")).strip()
        ):
            return [
                "공급자 하드 비용 한도 상태가 enforced 인데 양수 provider_hard_limit_usd 와 provider_hard_limit_confirmed_by 가 없음(BLOCKED)"
            ]
        return []
    if status == "not_enforced":
        probs = []
        if (
            not str(a.get("provider_limit_absence_confirmed_by", "")).strip()
            or not str(a.get("provider_limit_absence_evidence", "")).strip()
        ):
            probs.append("공급자 하드 비용 한도 미적용(not_enforced) 확인자·근거가 없음 — BLOCKED")
        ra = a.get("risk_acceptance_approved_by")
        names = {str(x).strip() for x in ra} if isinstance(ra, list) else set()
        names.discard("")
        if (
            len(names) < 2
            or not str(a.get("risk_acceptance_at", "")).strip()
            or not str(a.get("risk_acceptance_basis", "")).strip()
        ):
            probs.append(
                "하드 한도 미적용 위험 수용 승인(서로 다른 2명 이상 + at + basis)이 없음 — BLOCKED"
            )
        if not str(a.get("key_owner_consent", "")).strip():
            probs.append("API 키 소유자의 사용 동의 기록(key_owner_consent)이 없음 — BLOCKED")
        if _num(a.get("provider_hard_limit_usd")) and a["provider_hard_limit_usd"] > 0:
            probs.append("not_enforced 인데 provider_hard_limit_usd 가 양수임(모순)")
        return probs
    return ["공급자 하드 비용 한도 상태가 확인되지 않음(provider_limit_status) — BLOCKED"]


def _official_scoring_problems(a: dict) -> list[str]:
    """공식 채점 보호(원본 규칙 그대로). API 사용 허가·키 소유자 동의는 공식 채점 무영향 확인이 아니다."""
    st = a.get("official_scoring_status")
    if st == "closed":
        return []
    if st == "risk_accepted_unconfirmed":
        probs = []
        for k in (
            "official_scoring_risk_accepted_by",
            "official_scoring_risk_accepted_at",
            "official_scoring_risk_basis",
        ):
            if not str(a.get(k, "")).strip():
                probs.append(f"risk_accepted_unconfirmed 에는 {k} 가 필요함")
        if a.get("official_scoring_verified") is not False:
            probs.append("risk_accepted_unconfirmed 에는 official_scoring_verified=false 가 필요함")
        if (
            str(a.get("official_scoring_confirmed_by", "")).strip()
            or str(a.get("official_scoring_basis", "")).strip()
        ):
            probs.append("risk_accepted_unconfirmed 와 확인자·무영향 근거는 함께 쓸 수 없음(모순)")
        return probs
    if st == "not_affected_confirmed":
        probs = []
        if not str(a.get("official_scoring_confirmed_by", "")).strip():
            probs.append("not_affected_confirmed 에는 official_scoring_confirmed_by 가 필요함")
        if not str(a.get("official_scoring_basis", "")).strip():
            probs.append("not_affected_confirmed 에는 official_scoring_basis 가 필요함")
        if not str(a.get("shared_api_limits_checked_by", "")).strip():
            probs.append("not_affected_confirmed 에는 shared_api_limits_checked_by 가 필요함")
        if (
            not str(a.get("run_window", "")).strip()
            or not str(a.get("run_window_agreed_by", "")).strip()
        ):
            probs.append("not_affected_confirmed 에는 run_window 와 run_window_agreed_by 가 필요함")
        return probs
    return [
        "공식 채점 보호 상태(official_scoring_status = closed | not_affected_confirmed | risk_accepted_unconfirmed)가 없음"
    ]


def validate_approval(a: dict, plan: Mapping[str, Any]) -> list[str]:
    """승인 기록이 이 계획(plan_sha256)을 실제로 덮는지 검사한다. 문제 목록(비어 있어야 실행 가능).

    plan: `experiment_plan.estimate_plan` 결과 — plan_sha256, totals{chat_calls_max, judge_calls_max, embedding_calls_max, cost_usd_assumed_max}.
    승인된 호출 수·비용 상한은 계획의 최대 이상이어야 한다(승인이 모자라면 BLOCKED; 상한을 자동으로 올리지 않는다).
    """
    probs: list[str] = []
    for k in ("approved_by", "approved_at"):
        if not str(a.get(k, "")).strip():
            probs.append(f"승인 기록에 {k} 가 없음")
    if a.get("plan_sha256") != plan.get("plan_sha256"):
        probs.append(
            "승인 기록의 plan_sha256 이 이 실행 계획과 다름(승인은 계획에 묶인다 — 다른 계획에 재사용 불가)"
        )
    tot = plan["totals"]
    for key, need in (
        ("max_chat_calls", tot["chat_calls_max"]),
        ("max_judge_calls", tot["judge_calls_max"]),
        ("max_embedding_calls", tot["embedding_calls_max"]),
    ):
        v = a.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            probs.append(f"승인 기록에 {key}(0 이상 정수)가 없음")
        elif v < need:
            probs.append(f"승인된 {key} {v} < 계획 최대 {need}")
    mc = a.get("max_cost_usd")
    if not _num(mc) or mc <= 0:
        probs.append("승인 기록에 max_cost_usd 가 없음")
    elif mc < tot["cost_usd_assumed_max"]:
        probs.append(f"승인된 최대 비용 ${mc} < 계획 가정 최대 ${tot['cost_usd_assumed_max']}")
    if not _num(a.get("embedding_price_per_1m_usd")) or a["embedding_price_per_1m_usd"] <= 0:
        probs.append("임베딩 단가(embedding_price_per_1m_usd, 사람이 공식 가격표에서 확인)가 없음")
    probs += _provider_limit_problems(a)
    probs += _official_scoring_problems(a)
    return probs


def load_approval(path: Path | None, plan: Mapping[str, Any]) -> tuple[dict | None, list[str]]:
    if not path or not Path(path).exists():
        return None, ["유료 호출 승인 기록 파일이 없음(--approval)"]
    try:
        a = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        return None, [f"승인 파일을 읽을 수 없음: {e}"]
    return a, validate_approval(a, plan)


# ───────────────────────────── 실행 중 예산 ─────────────────────────────
def _usage_missing(kind: str, input_tokens: int, output_tokens: int, tokens: int) -> bool:
    """성공 응답인데 사용량이 없는가(chat/judge: 입력·출력 모두 0, embedding: tokens 0)."""
    if kind == "embedding":
        return tokens <= 0
    return input_tokens <= 0 and output_tokens <= 0


class Budget:
    """chat/judge/embedding 호출 수는 로컬 하드 상한, 비용은 로컬 근사 가드. **공급자가 강제하는 지출 한도가 아니다.**

    안전장치(원본 이식): 호출 전 최악 비용 검증, 직렬 호출(전역 락), 정지 파일 감지, HTTP 429 중단, 사용량 확인 불가 시 이후 호출 차단.
    추가(평가 하네스용):
    - 호출 종류별 상한, 호출별 이벤트 원장(start → end), 문항 scope 귀속(`scope_ctx`).
    - **원장이 정본**이다. 재개할 때 원장에서 호출 수·비용·토큰을 다시 계산한다(상태 파일은 캐시일 뿐 — 원장과 다르면 원장을 따른다).
      start 만 있고 end 가 없는 호출(응답을 받기 전에 끊김·시간 초과)은 **사용량 UNKNOWN** 으로 센다. 비용은 추정해서 더하지 않고,
      호출 직전에 계산해 둔 최악 상한을 `reserved_unknown_usd` 로 **따로 예약**해 비용 상한 검사에만 쓴다(측정값 `cost` 와 섞지 않는다).
    - 실패한 호출(예외)은 end(error) 로 남긴다 — 제공사가 이미 처리했을 수 있어 사용량은 UNKNOWN(failed_calls).
    """

    KINDS = ("chat", "judge")

    def __init__(
        self,
        *,
        max_chat_calls: int | None,
        max_judge_calls: int | None,
        max_embedding_calls: int | None,
        max_cost: float | None,
        in_price: float = 0.0,
        out_price: float = 0.0,
        emb_price: float = 0.0,
        max_output_cap: int | None = None,
        stop_file: Path | None = None,
        state_path: Path | None = None,
        ledger_path: Path | None = None,
    ) -> None:
        self.max = {
            "chat": max_chat_calls,
            "judge": max_judge_calls,
            "embedding": max_embedding_calls,
        }
        self.max_cost = max_cost
        self.in_price, self.out_price, self.emb_price = in_price, out_price, emb_price
        self.max_output_cap = max_output_cap
        self.stop_file = Path(stop_file) if stop_file else None
        self.state_path = Path(state_path) if state_path else None
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.calls = {"chat": 0, "judge": 0, "embedding": 0}
        self.cost_by = {"chat": 0.0, "judge": 0.0, "embedding": 0.0}
        self.tokens = {"in": 0, "out": 0, "emb": 0}
        self.unknown_usage_calls = 0  # end 가 없는 start(사용량 UNKNOWN)
        self.reserved_unknown_usd = 0.0  # 위 호출들의 호출 직전 최악 상한 합(예약, 측정값 아님)
        self.failed_calls = 0  # 예외로 끝난 호출(사용량 UNKNOWN)
        self.reconciled_from_ledger = False
        self.lock = threading.RLock()
        self.rate_limited = False
        self.usage_unavailable = False
        self.stopped_by_flag = False
        self.aborted: str | None = None
        self._local = threading.local()
        self._seq = 0
        self._open: dict[str, float] = {}  # 진행 중 호출 id → 최악 상한
        if self.ledger_path is not None and self.ledger_path.exists():
            self._rebuild_from_ledger()
        elif self.state_path is not None and self.state_path.exists():
            self._load_prior()

    # ── 상태·원장 ──
    def _load_prior(self) -> None:
        prior = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
        for k in self.calls:
            self.calls[k] = int(prior.get("calls", {}).get(k, 0))
        for k in self.cost_by:
            self.cost_by[k] = float(prior.get("cost_usd_by", {}).get(k, 0.0))
        for k in self.tokens:
            self.tokens[k] = int(prior.get("tokens", {}).get(k, 0))

    def _rebuild_from_ledger(self) -> None:
        """원장(start/end 이벤트)에서 사용량을 다시 계산한다. 상태 파일이 있고 다르면 원장을 따르고 reconciled 로 표시한다."""
        rows = [
            json.loads(x)
            for x in Path(self.ledger_path).read_text(encoding="utf-8").splitlines()
            if x.strip()
        ]
        ends = {r["id"]: r for r in rows if r.get("event") == "end"}
        legacy_rows = [r for r in rows if "event" not in r]  # 이전 형식(호출 후 한 줄) 호환
        for r in legacy_rows:
            k = r.get("kind", "chat")
            self.calls[k] += 1
            self.cost_by[k] += float(r.get("cost_usd", 0.0))
            self.tokens["in"] += int(r.get("in", 0))
            self.tokens["out"] += int(r.get("out", 0))
            self.tokens["emb"] += int(r.get("tokens", 0)) if k == "embedding" else 0
        for r in rows:
            if r.get("event") != "start":
                continue
            self._seq = (
                max(self._seq, int(r["id"].split("-")[-1]) + 1) if "-" in r["id"] else self._seq
            )
            self.calls[r["kind"]] += 1
            e = ends.get(r["id"])
            if e is None:
                self.unknown_usage_calls += 1
                self.reserved_unknown_usd += float(r.get("worst_usd", 0.0))
            elif e.get("error"):
                self.failed_calls += 1
            else:
                # 사용량 없는 응답(usage_unavailable)은 재시작 후에도 다음 호출을 막는다 — 비용 0 으로 정상 복구하지 않는다(F-01)
                if e.get("usage_unavailable") or _usage_missing(
                    r["kind"], int(e.get("in", 0)), int(e.get("out", 0)), int(e.get("tokens", 0))
                ):
                    self.usage_unavailable = True
                self.cost_by[r["kind"]] += float(e.get("cost_usd", 0.0))
                self.tokens["in"] += int(e.get("in", 0))
                self.tokens["out"] += int(e.get("out", 0))
                self.tokens["emb"] += int(e.get("tokens", 0)) if r["kind"] == "embedding" else 0
        if self.state_path is not None and self.state_path.exists():
            prior = json.loads(Path(self.state_path).read_text(encoding="utf-8"))
            if (
                prior.get("calls") != self.calls
                or abs(prior.get("cost_usd", 0.0) - round(self.cost, 6)) > 1e-6
            ):
                self.reconciled_from_ledger = (
                    True  # 상태 파일이 원장과 달랐다(중단 시점 차이) — 원장 기준으로 되돌렸다
                )

    def snapshot(self) -> dict:
        return {
            "calls": dict(self.calls),
            "max": dict(self.max),
            "cost_usd": round(self.cost, 6),
            "cost_usd_by": {k: round(v, 6) for k, v in self.cost_by.items()},
            "max_cost_usd": self.max_cost,
            "tokens": dict(self.tokens),
            "unknown_usage_calls": self.unknown_usage_calls,
            "reserved_unknown_usd": round(self.reserved_unknown_usd, 6),
            "failed_calls": self.failed_calls,
            "reconciled_from_ledger": self.reconciled_from_ledger,
            "aborted": self.aborted,
            "rate_limited": self.rate_limited,
            "usage_unavailable": self.usage_unavailable,
            "stopped_by_flag": self.stopped_by_flag,
            "note": "로컬 근사 가드 — 공급자가 강제하는 지출 한도가 아님. unknown_usage_calls·failed_calls 의 사용량은 UNKNOWN(추정하지 않음)",
        }

    def persist(self) -> None:
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _ledger(self, row: dict) -> None:
        if self.ledger_path is None:
            return
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()

    def _start(self, kind: str, worst: float) -> str:
        """호출 직전: start 이벤트를 먼저 남긴다(호출 중에 끊겨도 흔적이 남는다)."""
        with self.lock:
            cid = f"c-{self._seq}"
            self._seq += 1
            self._open[cid] = worst
        self._ledger(
            {
                "event": "start",
                "id": cid,
                "kind": kind,
                "scope": current_scope(),
                "worst_usd": worst,
            }
        )
        return cid

    def end_call(
        self,
        cid: str,
        kind: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        tokens: int = 0,
        error: str | None = None,
    ) -> None:
        """호출 직후: end 이벤트(응답 사용량 또는 오류)를 남기고 측정값을 누적한다."""
        with self.lock:
            self._open.pop(cid, None)
            if error:
                self.failed_calls += 1
                self._ledger({"event": "end", "id": cid, "error": error[:200]})
                self.persist()
                return
            if kind == "embedding":
                if tokens <= 0:
                    self.usage_unavailable = True
                self.tokens["emb"] += max(0, tokens)
                c = tokens * self.emb_price / 1_000_000
            else:
                if input_tokens <= 0 and output_tokens <= 0:
                    self.usage_unavailable = True
                self.tokens["in"] += max(0, input_tokens)
                self.tokens["out"] += max(0, output_tokens)
                c = (input_tokens * self.in_price + output_tokens * self.out_price) / 1_000_000
            self.cost_by[kind] += c
            self._ledger(
                {
                    "event": "end",
                    "id": cid,
                    "in": input_tokens,
                    "out": output_tokens,
                    "tokens": tokens,
                    "cost_usd": c,
                    # 응답은 받았지만 사용량이 없다 → 이후 호출 차단 상태. 재시작 때 원장만으로 복원하려고 명시한다(상태 파일 유실에도 안전)
                    "usage_unavailable": _usage_missing(kind, input_tokens, output_tokens, tokens),
                }
            )
            self.persist()

    @property
    def cost(self) -> float:
        return sum(self.cost_by.values())

    def _abort(self, msg: str) -> None:
        self.aborted = msg
        self.persist()
        raise BudgetAbort(msg)

    # ── 점검 ──
    def check_stop(self) -> None:
        if self.stop_file is not None and self.stop_file.exists():
            self.stopped_by_flag = True
            self._abort(
                f"정지 파일 감지({self.stop_file.name}): 수동 중단 — 다음 API 호출 전에 중단"
            )
        if self.rate_limited:
            self._abort("HTTP 429 발생 이후 추가 호출 차단")
        if self.usage_unavailable:
            self._abort("사용량 확인 불가 이후 추가 호출 차단")
        if self.aborted:
            raise BudgetAbort(self.aborted)

    def _guard_cost(self, worst: float) -> None:
        # 측정 비용 + UNKNOWN 호출의 예약 상한 + 진행 중 호출의 최악 상한 + 이번 호출의 최악 추정
        in_flight = sum(self._open.values())
        total = self.cost + self.reserved_unknown_usd + in_flight + worst
        if self.max_cost is not None and total > self.max_cost:
            self._abort(
                f"비용 보호: 누적 ${self.cost:.4f} + UNKNOWN 예약 ${self.reserved_unknown_usd:.4f} + 진행 중 최악 ${in_flight:.4f} + 다음 호출 최악 추정 ${worst:.4f} > 한도 ${self.max_cost}"
            )

    def _kind(self) -> str:
        return "judge" if getattr(self._local, "judge", False) else "chat"

    def as_judge(self):
        """with 블록 안의 chat 호출을 채점(judge) 호출로 센다(스레드별)."""
        budget = self

        class _Ctx:
            def __enter__(self_inner):
                budget._local.judge = True

            def __exit__(self_inner, *exc):
                budget._local.judge = False

        return _Ctx()

    def before_chat(
        self, user_chars: int, max_tokens: int, kind: str | None = None
    ) -> tuple[str, str]:
        """(종류, 호출 id). 재시도도 백엔드 호출마다 이 검사를 통과해야 한다(재시도 = 새 호출)."""
        kind = kind or self._kind()
        with self.lock:
            self.check_stop()
            cap = self.max[kind]
            if cap is not None and self.calls[kind] >= cap:
                self._abort(f"{kind} 호출 예산 {cap} 소진")
            if self.max_output_cap is not None and max_tokens > self.max_output_cap:
                self._abort(
                    f"출력 토큰 상한 초과 요청: max_tokens {max_tokens} > 승인된 상한 {self.max_output_cap}"
                )
            worst = (user_chars * self.in_price + max_tokens * self.out_price) / 1_000_000
            self._guard_cost(worst)
            self.calls[kind] += 1
            return kind, self._start(kind, worst)

    def before_embedding(self, chars: int) -> str:
        with self.lock:
            self.check_stop()
            cap = self.max["embedding"]
            if cap is not None and self.calls["embedding"] >= cap:
                self._abort(f"embedding 호출 예산 {cap} 소진")
            worst = chars * self.emb_price / 1_000_000
            self._guard_cost(worst)
            self.calls["embedding"] += 1
            return self._start("embedding", worst)

    # 이전 시그니처 호환(시험·외부 호출): 원장 id 없이 누적만 한다
    def add_chat_usage(self, kind: str, input_tokens: int, output_tokens: int) -> None:
        cid = self._start(kind, 0.0)
        self.end_call(cid, kind, input_tokens=input_tokens, output_tokens=output_tokens)

    def add_embedding_usage(self, tokens: int) -> None:
        cid = self._start("embedding", 0.0)
        self.end_call(cid, "embedding", tokens=tokens)

    def note_exception(self, e: BaseException) -> None:
        if getattr(e, "status_code", None) == 429 or type(e).__name__ == "RateLimitError":
            self.rate_limited = True
            self._abort("HTTP 429(요청·토큰 한도) 발생: 실험 중단, 사용량 기록 보존")

    def call(self, fn, *a, **k):
        """직렬화·429 처리 공통 래퍼(동시에 두 호출이 겹치면 두 번째는 락에서 기다린다)."""
        with self.lock:
            try:
                return fn(*a, **k)
            except Exception as e:  # noqa: BLE001
                self.note_exception(e)
                raise


def install_backend_budget(llm_client: Any, budget: Budget, *, kind: str | None = None) -> None:
    """LLMClient 백엔드 호출을 호출 전에 센다(재시도도 백엔드 호출마다). kind="judge" 면 채점 호출, None 이면 스레드의 as_judge 상태를 따른다."""
    backend = llm_client.backend
    orig = backend.complete

    def counted(**kw):
        def run():
            k, cid = budget.before_chat(
                len(kw.get("user", "")) + len(kw.get("system") or ""),
                int(kw.get("max_tokens") or 0),
                kind,
            )
            try:
                comp = orig(**kw)
            except Exception as e:
                budget.end_call(cid, k, error=f"{type(e).__name__}: {e}")
                raise
            budget.end_call(
                cid, k, input_tokens=comp.input_tokens, output_tokens=comp.output_tokens
            )
            return comp

        return budget.call(run)

    backend.complete = counted  # type: ignore[method-assign]


def install_embedding_guard(budget: Budget, target: Any = None):
    """openai 임베딩 호출(`Embeddings.create`)을 클래스 수준에서 감싼다. 복원 함수를 돌려준다.

    embedding_meter(쿼리 벡터 파일 캐시)보다 **먼저** 설치해야 캐시 적중이 호출로 세어지지 않는다.
    """
    if target is None:
        from openai.resources.embeddings import Embeddings as target  # noqa: N813
    orig = target.create

    def guarded(self, *a, **kw):
        def run():
            inp = kw.get("input")
            chars = sum(len(x) for x in inp) if isinstance(inp, list) else len(inp or "")
            cid = budget.before_embedding(chars)
            try:
                resp = orig(self, *a, **kw)
            except Exception as e:
                budget.end_call(cid, "embedding", error=f"{type(e).__name__}: {e}")
                raise
            usage = getattr(resp, "usage", None)
            budget.end_call(cid, "embedding", tokens=int(getattr(usage, "total_tokens", 0) or 0))
            return resp

        return budget.call(run)

    target.create = guarded
    return lambda: setattr(target, "create", orig)


def install_no_sdk_retry():
    """openai 클라이언트 생성 시 max_retries 기본값을 0 으로(명시값 유지) — SDK 숨은 재시도 제거. 복원 함수 반환."""
    import openai

    orig = openai.OpenAI.__init__

    def init(self, *a, **k):
        k.setdefault("max_retries", 0)
        orig(self, *a, **k)

    openai.OpenAI.__init__ = init  # type: ignore[method-assign]
    return lambda: setattr(openai.OpenAI, "__init__", orig)
