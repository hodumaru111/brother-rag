"""합성 시험지 생성과 무결성(SHA-256).

실제 Brother 문서·제품 사양을 쓰지 않는다. 모든 문항은 질문 안에 passage 들을 담고 있어
규칙으로 풀 수 있으며, 외부 API 없이 재현된다. 합성 값은 실제 제품 정보가 아니다.

공개/비공개 구분 (generator v2)
- 공개(질문): passage 본문과 각 passage 의 식별자 `[SYN-DOC-xx#pN]`. 식별자는 정답 근거 표시가
  아니라 모든 passage(정답 근거 + 방해 passage)에 붙는 공개 라벨이다.
- 비공개(Gold): 기대 정답값, 핵심 사실, **어느 passage 가 근거인지**(gold_evidence).
- 단, 가장 쉬운 난이도에는 passage 가 하나뿐이라 근거가 자명하다. 정답값도 passage 에 적힌 값을
  조회하는 폐쇄형 합성 문제이므로 '문제 풀이에 필요한 입력'이 공개되는 것은 불가피하다.
  이것은 함수 인자 수준 분리일 뿐 프로세스 수준 데이터 격리가 아니다.
- Gold 의 key_facts 는 생성기 내부 변수로 직접 만든다(Mock 응답기의 파서와 코드를 공유하지 않는다).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from dataclasses import asdict

from .config import LabConfig, allocation_targets
from .contracts import CATEGORIES, EXAM_GENERATOR_VERSION, ExamItem, GoldItem

UNIT = "단위"
_WORDS = ("알파", "베타", "감마", "델타", "엡실", "제타", "에타", "세타", "요타", "카파", "람다")
_ACTIONS = ("재시작", "점검", "교체", "청소", "대기", "초기화", "재연결", "보정")
_CONDS = ("모드A", "모드B", "모드C", "모드D")
_N_DISTRACT = {"하": 0, "중": 1, "상": 3}


def derive_seed(seed: int, round_index: int) -> int:
    h = hashlib.sha256(f"{seed}:{round_index}".encode()).digest()
    return int.from_bytes(h[:8], "big")


def round_seed(cfg: LabConfig, round_index: int) -> int:
    """라운드의 실제 시험지 seed (reuse_exam 이면 모든 라운드가 라운드 0 의 seed)."""
    return derive_seed(cfg.seed, 0 if cfg.reuse_exam else round_index)


def norm_question(q: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", q)).strip().lower()


def question_hash(q: str) -> str:
    return hashlib.sha256(norm_question(q).encode("utf-8")).hexdigest()


class _Ids:
    """passage 식별자 발급(질문 안에서 유일)."""

    def __init__(self, rng: random.Random):
        self.rng, self.used = rng, set()

    def new(self) -> str:
        while True:
            i = f"SYN-DOC-{self.rng.randint(1, 9):02d}#p{self.rng.randint(1, 40)}"
            if i not in self.used:
                self.used.add(i)
                return i


def _code(rng: random.Random, used: set[str], prefix: str = "K", lo: int = 1000, hi: int = 9999):
    while True:
        c = f"{prefix}-{rng.randint(lo, hi)}"
        if c not in used:
            used.add(c)
            return c


def _assemble(label: str, passages: list[tuple[str, str]], ask: str, rng: random.Random) -> str:
    rng.shuffle(passages)  # 근거 passage 의 위치가 단서가 되지 않게 섞는다
    body = " ".join(f"[{pid}] {text}" for pid, text in passages)
    return f"[{label}] {body} 질문: {ask}"


def _make(category: str, difficulty: str, rng: random.Random):
    """(question, expected_value|None, evidence tuple, facts tuple)."""
    ids, used = _Ids(rng), set()
    nd = _N_DISTRACT[difficulty]

    def distractors() -> list[tuple[str, str]]:
        return [
            (ids.new(), f"코드 {_code(rng, used)}: 값={rng.randint(1, 99)}{UNIT};")
            for _ in range(nd)
        ]

    if category in ("single_spec", "qsg"):
        a, v = _code(rng, used), rng.randint(1, 99)
        pid = ids.new()
        q = _assemble(
            "QSG 합성 자료" if category == "qsg" else "합성 자료",
            [(pid, f"코드 {a}: 값={v}{UNIT};"), *distractors()],
            f"코드 {a} 의 값은?",
            rng,
        )
        return q, f"{v}{UNIT}", (pid,), (a, f"{v}{UNIT}")
    if category == "model_compare":
        a, b = _code(rng, used), _code(rng, used)
        v = rng.randint(1, 99)
        w = rng.choice([x for x in range(1, 100) if x != v])
        pa, pb = ids.new(), ids.new()
        q = _assemble(
            "합성 자료",
            [(pa, f"코드 {a}: 값={v}{UNIT};"), (pb, f"코드 {b}: 값={w}{UNIT};"), *distractors()],
            f"코드 {a} 와 코드 {b} 중 값이 더 큰 코드는?",
            rng,
        )
        win = a if v > w else b
        return q, win, (pa, pb), tuple(dict.fromkeys((a, b, win)))
    if category == "usage_setup":
        proc = _code(rng, used, "W", 10, 99)
        steps = rng.sample(_WORDS, 3)
        n = rng.randint(1, 3)
        pid = ids.new()
        extra = []
        for _ in range(nd):
            other = _code(rng, used, "W", 10, 99)
            s = [rng.choice(_WORDS) for _ in range(3)]
            extra.append((ids.new(), f"절차 {other}: 1단계={s[0]}; 2단계={s[1]}; 3단계={s[2]};"))
        q = _assemble(
            "합성 자료",
            [(pid, f"절차 {proc}: 1단계={steps[0]}; 2단계={steps[1]}; 3단계={steps[2]};"), *extra],
            f"절차 {proc} 의 {n}단계는?",
            rng,
        )
        return q, steps[n - 1], (pid,), (proc, f"{n}단계", steps[n - 1])
    if category == "table_footnote_exception":
        a, v, d = _code(rng, used), rng.randint(1, 80), rng.randint(1, 15)
        cond = rng.choice(_CONDS)
        asked = cond if difficulty != "상" else rng.choice([c for c in _CONDS if c != cond])
        pt, pf = ids.new(), ids.new() + "-fn"
        q = _assemble(
            "합성 자료",
            [
                (pt, f"표: 코드 {a}=값 {v}{UNIT};"),
                (pf, f"각주: 코드 {a} 는 {cond} 일 때 {d}{UNIT} 가산."),
                *distractors(),
            ],
            f"{asked} 일 때 코드 {a} 의 값은?",
            rng,
        )
        val = f"{v + d if asked == cond else v}{UNIT}"
        return q, val, (pt, pf), (a, asked, val)
    if category == "troubleshooting":
        n = 2 if difficulty == "하" else 4
        codes = list(dict.fromkeys(f"E-{rng.randint(100, 999)}" for _ in range(n)))
        acts = rng.sample(_ACTIONS, len(codes))
        pids = [ids.new() for _ in codes]
        k = rng.randrange(len(codes))
        q = _assemble(
            "합성 자료",
            [(p, f"오류 {c}: 조치={a};") for p, c, a in zip(pids, codes, acts, strict=True)],
            f"오류 {codes[k]} 의 조치는?",
            rng,
        )
        return q, acts[k], (pids[k],), (codes[k], acts[k])
    if category == "multi_evidence":
        a, b = _code(rng, used), _code(rng, used)
        v, w = rng.randint(1, 60), rng.randint(1, 60)
        pa, pb = ids.new(), ids.new()
        q = _assemble(
            "합성 자료",
            [(pa, f"코드 {a}: 값={v}{UNIT};"), (pb, f"코드 {b}: 값={w}{UNIT};"), *distractors()],
            f"코드 {a} 와 코드 {b} 의 값의 합은?",
            rng,
        )
        return q, f"{v + w}{UNIT}", (pa, pb), (a, b, f"{v + w}{UNIT}")
    if category == "no_evidence":
        a, z = _code(rng, used), _code(rng, used)
        q = _assemble(
            "합성 자료",
            [(ids.new(), f"코드 {a}: 값={rng.randint(1, 99)}{UNIT};"), *distractors()],
            f"코드 {z} 의 값은?",
            rng,
        )
        return q, None, (), ()
    raise ValueError(category)


def build_exam(
    cfg: LabConfig, round_index: int, *, category_targets=None, difficulty_targets=None
) -> tuple[list[ExamItem], list[GoldItem]]:
    """라운드별 시험지. 같은 (seed, round, 설정, 생성기 버전)이면 항상 동일."""
    rng = random.Random(round_seed(cfg, round_index))
    category_target, difficulty_target = allocation_targets(
        cfg.questions, cfg.difficulty, category_targets, difficulty_targets
    )
    cats: list[str] = []
    for c, n in category_target.items():
        cats += [c] * n
    diffs: list[str] = []
    for d, n in difficulty_target.items():
        diffs += [d] * n
    rng.shuffle(cats)
    rng.shuffle(diffs)
    exam: list[ExamItem] = []
    gold: list[GoldItem] = []
    seen: set[str] = set()
    for i, (cat, dif) in enumerate(zip(cats, diffs, strict=True), 1):
        for _ in range(200):
            q, val, ev, facts = _make(cat, dif, rng)
            h = question_hash(q)
            if h not in seen:
                seen.add(h)
                break
        else:  # pragma: no cover - 확률적으로 도달 불가
            raise RuntimeError("중복 없는 문항 생성 실패")
        qid = f"Q{i:03d}"
        exam.append(ExamItem(qid, q, cat, dif, h))
        gold.append(GoldItem(qid, val is not None, val, facts, ev))
    return exam, gold


def duplicate_questions(items: list[ExamItem]) -> list[str]:
    seen: set[str] = set()
    dup = []
    for it in items:
        h = question_hash(it.question)
        if h in seen:
            dup.append(it.qid)
        seen.add(h)
    return dup


# ── 정규 직렬화(SHA-256 은 이 바이트 기준. export 도 같은 바이트를 쓴다) ──


def _line(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def exam_jsonl(rounds: dict[int, list[ExamItem]]) -> str:
    return "".join(
        _line({"round": r, **asdict(it)}) + "\n" for r in sorted(rounds) for it in rounds[r]
    )


def gold_jsonl(rounds: dict[int, list[GoldItem]]) -> str:
    out = []
    for r in sorted(rounds):
        for g in rounds[r]:
            d = asdict(g)
            d["key_facts"] = list(g.key_facts)
            d["gold_evidence"] = list(g.gold_evidence)
            out.append(_line({"round": r, **d}) + "\n")
    return "".join(out)


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha256_file_text(raw: bytes) -> str:
    """줄바꿈 정규화(CRLF→LF) 후 해시: 편집기·텍스트 모드의 줄바꿈 변환을 변조로 오탐하지 않는다."""
    return sha256_text(raw.decode("utf-8").replace("\r\n", "\n"))


def verify_unique_ids(items: list[ExamItem]) -> None:
    ids = [i.qid for i in items]
    if len(ids) != len(set(ids)):
        raise ValueError("문항 ID 중복")
    if any(i.category not in CATEGORIES for i in items):
        raise ValueError("알 수 없는 유형")


__all__ = ["EXAM_GENERATOR_VERSION", "build_exam"]
