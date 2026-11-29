"""의미 기반 Answer 채점 (자체 대리 점수, 공식 점수 아님).

11/24 DEV40 A/B 채점 기준(docs 외 .cache/pr88.../FULL_AB_APPROVAL_AND_SCORING.md)을 그대로 따른다:
 정답형은 필수 사실(key_facts) 각각을 1(충족) / 0.5(필수 조건 일부 누락) / 0(미충족·오류)로 평가해 동일 가중 평균을 answer_score 로 쓴다.
 같은 뜻 다른 표기는 인정, 다른 수치·모델·부정 표현은 불인정. 근거 없음 문항은 insufficient_evidence 만 정답. 부당 거부는 0(LLM 미호출).
채점기는 구성 이름·실행 정보를 보지 않는다(질문·key_facts·정답 문장·답변만).
채점 모델 = 생성과 같은 gpt-6-luna(공식 모델) — 자기 채점 편향 가능. 11/25 블라인드 임시 채점과의 일치도를 별도 점검한다.

캐시(schema=2) — 평가 신뢰성 P0-1 (D-01·D-02·D-03):
- 키 = 채점 계약 전체의 지문(`grade_identity`): 스키마·채점 정책·프롬프트 내용(sha256)·판정 모델·effort·max_tokens·질문·정답 문장·
  key_facts(순서 유지)·평가 대상 답변. 하나라도 바뀌면 자동으로 Cache Miss 다. gold_evidence 는 Grader 가 보지 않으므로(Evidence 는
  별도 집계) 키에 넣지 않는다.
- 판정 결과 검증(`validate_scores`): 사실 수와 같은 길이, 각 값은 bool 이 아닌 수이며 유한하고 {0, 0.5, 1}. 위반(파싱 실패·길이 불일치·
  범위 밖·NaN)은 같은 프롬프트로 1회 재시도하고, 그래도 위반이면 점수 None + status="invalid" 로 두며 **캐시에 쓰지 않는다**(0점 대체 금지).
- 옛 형식 행(schema 필드 없음, 키 = 질문+답변)은 삭제·수정하지 않고 기본으로 무시한다. legacy_ok=True(역사적 결과 재현 전용)일 때만 읽으며,
  결과에 legacy=True 를 붙이고 새 캐시에는 쓰지 않는다(신규 점수로 세탁하지 않음). PARSE_FAIL 행은 legacy_ok 여도 항상 거부한다.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROMPT = """당신은 엄격한 채점자입니다. 아래 [질문]에 대한 [모델 답변]이 [필수 사실] 각각을 충족하는지 채점하세요.

채점 기준(사실마다):
- 1: 충족. 수치·단위·모델·조건이 맞다. 같은 뜻의 다른 표기(범위 표기, 띄어쓰기, 조사, 영문/한글 메뉴명)는 인정.
- 0.5: 일부만 충족. 필수 조건(측정 조건, 모델 구분, 단위, 범위의 한쪽 등)이 빠졌지만 틀린 값은 없다.
- 0: 미충족. 해당 사실이 없거나, 다른 수치·다른 모델의 값·부정 표현("없다", "확인되지 않는다")으로 틀리게 답했다.
[정답 문장]은 참고용이다. 답변이 정답 문장과 다르게 쓰였어도 필수 사실을 의미상 충족하면 1이다. 필수 사실에 없는 추가 설명의 정오는 채점하지 않는다.

[질문]
{question}

[필수 사실]
{facts}

[정답 문장(참고)]
{gold}

[모델 답변]
{answer}

JSON 한 줄로만 답하세요: {{"scores":[필수 사실 순서대로 1 또는 0.5 또는 0], "note":"한 문장"}}"""

SCHEMA_VERSION = 2
# 채점 정책 식별자: 점수 규칙(사실별 값·평균 방식·추가 설명 비채점)이 바뀌면 올린다 — 캐시 키에 들어간다.
GRADING_POLICY = "fact-mean-v1:scores{0,0.5,1}:equal-weight:extra-statements-not-graded"
ALLOWED_SCORES = (0.0, 0.5, 1.0)
JUDGE_EFFORT = "low"
JUDGE_MAX_TOKENS = 700
MAX_ATTEMPTS = 2  # 첫 호출 + 재시도 1회


def _key(q: str, a: str) -> str:
    """[legacy] 옛 캐시 키(질문+답변). 새 코드는 grade_identity 를 쓴다 — 옛 행 조회와 호환용으로만 남긴다."""
    return hashlib.sha256((q + "\x00" + a).encode("utf-8")).hexdigest()[:20]


def prompt_sha256(prompt: str | None = None) -> str:
    return hashlib.sha256((PROMPT if prompt is None else prompt).encode("utf-8")).hexdigest()


def grade_identity(
    item: dict,
    answer: str,
    *,
    prompt: str | None = None,
    model: str = "",
    effort: str = JUDGE_EFFORT,
    max_tokens: int = JUDGE_MAX_TOKENS,
) -> str:
    """채점 결과에 영향을 주는 모든 입력의 지문(결정론적 JSON → sha256 앞 32자).

    key_facts 는 순서가 의미(점수 배열이 같은 순서)이므로 정렬하지 않는다. gold_evidence 는 제외한다.
    """
    contract = {
        "schema": SCHEMA_VERSION,
        "policy": GRADING_POLICY,
        "prompt_sha256": prompt_sha256(prompt),
        "judge_model": model,
        "reasoning_effort": effort,
        "max_output_tokens": max_tokens,
        "question": item["question"],
        "gold_answer": item.get("gold_answer"),
        "key_facts": list(item.get("key_facts") or []),
        "answer": answer,
    }
    raw = json.dumps(contract, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def validate_scores(scores: object, n_facts: int) -> str | None:
    """판정 점수 배열이 루브릭 계약을 지키는지 검사한다. 위반 사유(없으면 None)."""
    if n_facts <= 0:
        return "no_key_facts"
    if not isinstance(scores, list):
        return "scores_not_list"
    if len(scores) != n_facts:
        return f"length_mismatch:{len(scores)}!={n_facts}"
    for i, x in enumerate(scores):
        if isinstance(x, bool) or not isinstance(x, int | float):
            return f"bad_type:{i}"
        if not math.isfinite(x):
            return f"not_finite:{i}"
        if float(x) not in ALLOWED_SCORES:
            return f"out_of_range:{i}"
    return None


def parse_judgement(text: str, n_facts: int) -> tuple[list[float] | None, str, str | None]:
    """판정 응답 → (점수, note, 위반 사유). 위반이면 점수는 None."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None, "", "no_json"
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None, "", "bad_json"
    if not isinstance(d, dict) or "scores" not in d:
        return None, "", "missing_scores"
    raw = d["scores"]
    reason = validate_scores(raw, n_facts)
    if reason:
        return None, "", reason
    return [float(x) for x in raw], str(d.get("note", ""))[:200], None


def load_grade_cache(path: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    """(새 형식 행, 옛 형식 행) — 파일은 읽기만 한다. schema 가 다른 행은 어느 쪽에도 넣지 않는다."""
    new: dict[str, dict] = {}
    legacy: dict[str, dict] = {}
    if path.exists():
        for ln in path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            if r.get("schema") == SCHEMA_VERSION:
                new[r["key"]] = r
            elif "schema" not in r:
                legacy[r["key"]] = r
    return new, legacy


def legacy_row_usable(row: dict | None, n_facts: int) -> bool:
    """옛 행을 역사적 재현에 쓸 수 있는가: PARSE_FAIL 아님 + 점수 검증 통과 + answer_score 일치."""
    if not row or str(row.get("note", "")).startswith("PARSE_FAIL"):
        return False
    scores = row.get("scores")
    if validate_scores(scores, n_facts) is not None:
        return False
    return row.get("answer_score") == sum(scores) / len(scores)


class OfflineBackend:
    """호출하면 즉시 실패하는 백엔드 — 캐시 조회·집계만 하는 채점기(키 없이 구성 가능, 유료 호출 불가)."""

    def complete(self, **kw):
        raise RuntimeError(
            "offline Grader: 새 판정이 필요하다(캐시 Miss) — 승인된 실행에서만 호출 가능"
        )


class Grader:
    def __init__(
        self,
        base_cfg: str,
        cache: Path,
        workers: int = 4,
        *,
        legacy_ok: bool = False,
        offline: bool = False,
    ) -> None:
        from brag.config import load_config
        from brag.generate.llm import LLMClient

        cfg = load_config(base_cfg)
        cfg["generation"]["reasoning_effort"] = JUDGE_EFFORT
        cfg["generation"]["max_output_tokens"] = JUDGE_MAX_TOKENS
        cfg["generation"]["reasoning_effort_by_purpose"] = {}
        self.client = LLMClient(cfg, backend=OfflineBackend()) if offline else LLMClient(cfg)
        self.model = str(cfg["generation"].get("model", ""))
        self.legacy_ok = legacy_ok
        self.cache_path = cache
        cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache, self._legacy = load_grade_cache(
            cache
        )  # 옛 행은 읽기 전용(legacy_ok 일 때만 조회)
        self.lock = threading.Lock()
        self.workers = workers
        self.cost = 0.0
        self.tokens = [0, 0]
        self.invalid: list[
            dict
        ] = []  # 채점 실패(재시도 후에도 규칙 위반) 진단 목록 — 점수·캐시에는 없다
        self.legacy_hits = 0  # 이번 실행에서 옛 행을 재사용한 횟수(산출물에 명시)
        self.last_run_invalid: dict[str, str] = {}

    def identity(self, item: dict, answer: str) -> str:
        return grade_identity(
            item,
            answer,
            prompt=PROMPT,
            model=self.model,
            effort=JUDGE_EFFORT,
            max_tokens=JUDGE_MAX_TOKENS,
        )

    def cached(self, item: dict, answer: str) -> str | None:
        """호출 없이 캐시 상태 조회: "new"(새 계약 Hit) | "legacy"(legacy_ok 일 때 옛 행 사용 가능) | None(Miss — 판정 호출 필요)."""
        if self.identity(item, answer) in self.cache:
            return "new"
        if self.legacy_ok and legacy_row_usable(
            self._legacy.get(_key(item["question"], answer)), len(item.get("key_facts") or [])
        ):
            return "legacy"
        return None

    def _invalid(self, key: str, reason: str, snippet: str, attempts: int) -> dict:
        info = {"key": key, "reason": reason, "attempts": attempts, "snippet": snippet[:80]}
        with self.lock:
            self.invalid.append(info)
        return {
            "key": key,
            "scores": None,
            "answer_score": None,
            "status": "invalid",
            "reason": reason,
            "note": "INVALID " + reason,
        }

    def grade_item(self, item: dict, answer: str) -> dict:
        return self._grade_one(item, answer)

    def _grade_one(self, item: dict, answer: str) -> dict:
        from brag.runtime import Deadline

        facts = item.get("key_facts") or []
        key = self.identity(item, answer)
        if key in self.cache:
            return self.cache[key]
        if self.legacy_ok:
            old = self._legacy.get(_key(item["question"], answer))
            if legacy_row_usable(old, len(facts)):
                with self.lock:
                    self.legacy_hits += 1
                return {**old, "legacy": True}
        if not facts:
            return self._invalid(key, "no_key_facts", "", 0)
        prompt = PROMPT.format(
            question=item["question"],
            facts="\n".join(f"{i + 1}. {f}" for i, f in enumerate(facts)),
            gold=item.get("gold_answer", ""),
            answer=answer,
        )
        scores = None
        note = ""
        reason: str | None = "no_attempt"
        text = ""
        attempts = 0
        for _ in range(MAX_ATTEMPTS):
            attempts += 1
            text, calls = self.client.complete(prompt, Deadline(90), purpose="other")
            with self.lock:
                self.cost += sum(c.cost_usd for c in calls)
                self.tokens[0] += sum(c.input_tokens for c in calls)
                self.tokens[1] += sum(c.output_tokens for c in calls)
            scores, note, reason = parse_judgement(text, len(facts))
            if reason is None:
                break
        if reason is not None or scores is None:
            return self._invalid(key, str(reason), text, attempts)
        rec = {
            "schema": SCHEMA_VERSION,
            "key": key,
            "policy": GRADING_POLICY,
            "prompt_sha256": prompt_sha256(PROMPT),
            "model": self.model,
            "n_facts": len(facts),
            "scores": scores,
            "answer_score": sum(scores) / len(scores),
            "note": note,
        }
        with self.lock:
            self.cache[key] = rec
            with self.cache_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def grade_run(self, items: dict, recs: dict) -> dict[str, float | None]:
        """qid → answer_score (정답형: 사실별 의미 채점, 거부: 0, 근거 없음: 상태). 답변 없음·오류는 0.

        채점 실패(재시도 후 규칙 위반)·key_facts 없음은 None 이고 사유는 last_run_invalid 에 남는다 — 0점이 아니다.
        """
        out: dict[str, float | None] = {}
        todo = []
        self.last_run_invalid = {}
        for q, it in items.items():
            r = recs.get(q)
            if r is None:
                continue
            refused = r["status"] == "insufficient_evidence"
            if not it["answerable"]:
                out[q] = 1.0 if refused else 0.0
            elif r["status"] != "answered" or refused or not (r.get("answer") or "").strip():
                out[q] = 0.0
            elif not (it.get("key_facts") or []):
                out[q] = None
                self.last_run_invalid[q] = "no_key_facts"
            else:
                todo.append(q)
        with ThreadPoolExecutor(self.workers) as ex:
            futs = {q: ex.submit(self._grade_one, items[q], recs[q]["answer"]) for q in todo}
            for q, f in futs.items():
                rec = f.result()
                out[q] = rec["answer_score"]
                if rec["answer_score"] is None:
                    self.last_run_invalid[q] = str(rec.get("reason", "invalid"))
        return out
