"""Mock 평가 대상. 정답·채점 기준을 받지 않고 `PublicQuestion` 만으로 합성 문제를 푼다.

- 이 모듈은 시험지 생성기(`exam`)와 채점기(`grading`)를 import 하지 않는다: 질문 파서·상수를 자체
  보유하므로 Gold 의 key_facts 와 응답 설명이 같은 코드로 만들어지지 않는다(독립 검증 가능).
- 오류는 (seed, 라운드, qid) 해시 기반 결정론적 주입이며 특정 qid 를 하드코딩하지 않는다.
- LLM·네트워크를 호출하지 않으며 실제 토큰/호출 수는 항상 0, 합성 토큰은 별도 필드다.
"""

from __future__ import annotations

import hashlib
import re

from ..config import MockProfile
from ..contracts import (
    AdapterError,
    AdapterPermanentError,
    AdapterResponse,
    AdapterTimeout,
    PublicQuestion,
)

ADAPTER_VERSION = "mock-3"
_U = "단위"
_PASSAGE = re.compile(
    r"\[(SYN-DOC-\d\d#p\d+(?:-fn)?)\]\s*(.*?)(?=\s\[SYN-DOC-\d\d#p\d+(?:-fn)?\]|$)", re.S
)
_VAL = re.compile(r"코드 (K-\d{4})(?:=값 |: 값=)(\d+)" + _U)
_STEPS = re.compile(r"절차 (W-\d+): 1단계=([^;]+); 2단계=([^;]+); 3단계=([^;]+);")
_ERR = re.compile(r"오류 (E-\d+): 조치=([^;]+);")
_FOOT = re.compile(r"각주: 코드 (K-\d{4}) 는 (모드[A-D]) 일 때 (\d+)" + _U)
_ENT = re.compile(r"[KWE]-\d+|모드[A-D]|\d단계")


def _split(question: str) -> tuple[list[tuple[str, str]], str]:
    head, _, ask = question.partition(" 질문: ")
    return _PASSAGE.findall(head), ask


def entities(ask: str) -> list[str]:
    out: list[str] = []
    for m in _ENT.findall(ask):
        if m not in out:
            out.append(m)
    return out


def solve(question: str) -> tuple[str, list[str]] | None:
    """규칙 풀이. (값, 사용한 passage id 목록) 또는 자료에 근거가 없으면 None."""
    passages, ask = _split(question)
    vals: dict[str, tuple[int, str]] = {}
    for pid, t in passages:
        m = _VAL.search(t)
        if m:
            vals[m.group(1)] = (int(m.group(2)), pid)
    ents = entities(ask)
    codes = [e for e in ents if e.startswith("K-")]
    if "의 값의 합은" in ask:
        if all(c in vals for c in codes) and len(codes) == 2:
            return f"{sum(vals[c][0] for c in codes)}{_U}", [vals[c][1] for c in codes]
        return None
    if "값이 더 큰 코드" in ask:
        if all(c in vals for c in codes) and len(codes) == 2:
            return max(codes, key=lambda c: vals[c][0]), [vals[c][1] for c in codes]
        return None
    m = re.search(r"절차 (W-\d+) 의 (\d)단계는", ask)
    if m:
        for pid, t in passages:
            s = _STEPS.search(t)
            if s and s.group(1) == m.group(1):
                return s.group(1 + int(m.group(2))), [pid]
        return None
    m = re.search(r"오류 (E-\d+) 의 조치는", ask)
    if m:
        for pid, t in passages:
            for code, act in _ERR.findall(t):
                if code == m.group(1):
                    return act, [pid]
        return None
    m = re.search(r"(모드[A-D]) 일 때 코드 (K-\d{4}) 의 값은", ask)
    if m:
        foot = [(pid, _FOOT.search(t)) for pid, t in passages if _FOOT.search(t)]
        foot = [(pid, f) for pid, f in foot if f.group(1) == m.group(2)]
        if m.group(2) in vals and foot:
            fpid, f = foot[0]
            v = vals[m.group(2)][0] + (int(f.group(3)) if f.group(2) == m.group(1) else 0)
            return f"{v}{_U}", [vals[m.group(2)][1], fpid]
        return None
    if codes and "의 값은" in ask:
        c = codes[0]
        return (f"{vals[c][0]}{_U}", [vals[c][1]]) if c in vals else None
    return None


def _roll(seed: int, q: PublicQuestion, salt: str) -> int:
    h = hashlib.sha256(f"{seed}|{q.round_index}|{q.qid}|{salt}".encode()).digest()
    return int.from_bytes(h[:4], "big") % 100


_KINDS = (
    "transient_error",
    "permanent_error",
    "timeout",
    "partial",
    "wrong",
    "false_refusal",
    "unsupported",
    "evidence_mismatch",
    "review",
)


class MockAdapter:
    name = "mock"
    version = ADAPTER_VERSION
    is_mock = True

    def __init__(self, profile: MockProfile, seed: int):
        self.p = profile
        self.seed = seed

    def _kind(self, q: PublicQuestion) -> str:
        r, acc = _roll(self.seed, q, "inject"), 0
        for k in _KINDS:
            acc += getattr(self.p, k)
            if r < acc:
                return k
        return "correct"

    def answer(self, q: PublicQuestion, attempt: int) -> AdapterResponse:
        kind = self._kind(q)
        if kind == "transient_error":
            if attempt == 0:
                raise AdapterError("mock transient error")
            kind = "correct"
        if kind == "permanent_error":
            raise AdapterPermanentError("mock permanent error")
        if kind == "timeout":
            raise AdapterTimeout("mock timeout")

        solved = solve(q.question)
        ents = entities(q.question.partition(" 질문: ")[2])
        syn = (len(q.question) + 40) // 2  # 합성 추정 토큰(실제 아님)

        def resp(text: str, refused: bool = False, cites: list[str] | None = None):
            return AdapterResponse(
                answer=text, refused=refused, citations=cites or [], synthetic_tokens=syn
            )

        if solved is None:  # 자료에 근거 없음
            if kind in ("wrong", "unsupported"):
                return resp("최종답: 99단위\n설명: 자료에 없지만 추정함")
            return resp("자료에서 근거를 찾을 수 없어 답변을 거부합니다.", refused=True)
        value, used = solved
        if kind == "false_refusal":
            return resp("자료가 부족해 답변을 거부합니다.", refused=True)
        expl = f"설명: {' '.join(ents)} -> {value}"
        if kind == "wrong":
            bad = value[::-1] if value[::-1] != value else value + "x"
            return resp(f"최종답: {bad}\n설명: {' '.join(ents)} -> {bad}", cites=used)
        if kind == "partial":
            return resp(f"최종답: {value}\n설명: 요약 생략", cites=used)
        if kind == "evidence_mismatch":
            pids = [pid for pid, _ in _split(q.question)[0] if pid not in used]
            return resp(f"최종답: {value}\n{expl}", cites=pids[:1] or ["SYN-DOC-00#p0"])
        if kind == "review":
            return resp(f"값은 대략 {value} 정도로 보입니다", cites=used)
        return resp(f"최종답: {value}\n{expl}", cites=used)
