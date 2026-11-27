"""의미 기반 Answer 채점 (자체 대리 점수, 공식 점수 아님).

11/24 DEV40 A/B 채점 기준(docs 외 .cache/pr88.../FULL_AB_APPROVAL_AND_SCORING.md)을 그대로 따른다:
 정답형은 필수 사실(key_facts) 각각을 1(충족) / 0.5(필수 조건 일부 누락) / 0(미충족·오류)로 평가해 동일 가중 평균을 answer_score 로 쓴다.
 같은 뜻 다른 표기는 인정, 다른 수치·모델·부정 표현은 불인정. 근거 없음 문항은 insufficient_evidence 만 정답. 부당 거부는 0(LLM 미호출).
채점기는 구성 이름·실행 정보를 보지 않는다(질문·key_facts·정답 문장·답변만). 같은 (질문, 답변) 은 디스크 캐시를 재사용한다.
채점 모델 = 생성과 같은 gpt-6-luna(공식 모델) — 자기 채점 편향 가능. 11/25 블라인드 임시 채점과의 일치도를 별도 점검한다.
"""

from __future__ import annotations

import hashlib
import json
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


def _key(q: str, a: str) -> str:
    return hashlib.sha256((q + "\x00" + a).encode("utf-8")).hexdigest()[:20]


class Grader:
    def __init__(self, base_cfg: str, cache: Path, workers: int = 4) -> None:
        from brag.config import load_config
        from brag.generate.llm import LLMClient

        cfg = load_config(base_cfg)
        cfg["generation"]["reasoning_effort"] = "low"
        cfg["generation"]["max_output_tokens"] = 700
        cfg["generation"]["reasoning_effort_by_purpose"] = {}
        self.client = LLMClient(cfg)
        self.cache_path = cache
        cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache: dict[str, dict] = {}
        if cache.exists():
            for ln in cache.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    r = json.loads(ln)
                    self.cache[r["key"]] = r
        self.lock = threading.Lock()
        self.workers = workers
        self.cost = 0.0
        self.tokens = [0, 0]

    def _grade_one(self, item: dict, answer: str) -> dict:
        from brag.runtime import Deadline

        key = _key(item["question"], answer)
        if key in self.cache:
            return self.cache[key]
        facts = item.get("key_facts") or []
        prompt = PROMPT.format(
            question=item["question"],
            facts="\n".join(f"{i + 1}. {f}" for i, f in enumerate(facts)),
            gold=item.get("gold_answer", ""),
            answer=answer,
        )
        text, calls = self.client.complete(prompt, Deadline(90), purpose="other")
        with self.lock:
            self.cost += sum(c.cost_usd for c in calls)
            self.tokens[0] += sum(c.input_tokens for c in calls)
            self.tokens[1] += sum(c.output_tokens for c in calls)
        m = re.search(r"\{.*\}", text, re.S)
        scores = None
        note = ""
        if m:
            try:
                d = json.loads(m.group(0))
                scores = [float(x) for x in d["scores"]]
                note = str(d.get("note", ""))[:200]
            except Exception:  # noqa: BLE001
                scores = None
        if not scores or len(scores) != len(facts):
            scores = [0.0] * len(facts)
            note = "PARSE_FAIL " + text[:80]
        rec = {
            "key": key,
            "scores": scores,
            "answer_score": sum(scores) / len(scores) if scores else None,
            "note": note,
        }
        with self.lock:
            self.cache[key] = rec
            with self.cache_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec

    def grade_run(self, items: dict, recs: dict) -> dict[str, float | None]:
        """qid → answer_score (정답형: 사실별 의미 채점, 거부: 0, 근거 없음: 상태). 답변 없음·오류는 0."""
        out: dict[str, float | None] = {}
        todo = []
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
            else:
                todo.append(q)
        with ThreadPoolExecutor(self.workers) as ex:
            futs = {q: ex.submit(self._grade_one, items[q], recs[q]["answer"]) for q in todo}
            for q, f in futs.items():
                out[q] = f.result()["answer_score"]
        return out
