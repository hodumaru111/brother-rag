"""AF-13 근거 충족·출력 형식 검증 (결정적, LLM 호출 없음). 평가셋의 정답·Gold·채점 메타데이터는 입력으로 받지 않는다.
- verify_context: 생성 전에 컨텍스트가 질문이 요구한 모델 수·수치·절차를 담는지 점검 → 압축 실패 시 원본 fallback 판단에 사용.
- verify_answer: 생성 후 숫자+단위가 인용 근거에 있는지, 요구한 모델 수가 답변에 나왔는지, 명시된 출력 형식을 지켰는지 점검(사후 진단).
- normalize_format: 사실을 바꾸지 않는 결정적 후처리(번호 목록 줄바꿈·마크다운 장식 제거 등)만 허용. 의미 누락을 새 값으로 보완하지 않는다."""

from __future__ import annotations

import json
import re

from .rules import classify, output_formats, question_models
from .text import MODEL, STEP, norm, unit_atoms


def _covered(models, unit_models, tag, text, n_models):
    return [
        m for m in models if m in unit_models and (tag == "table_row" or m in text or n_models == 1)
    ]


def verify_context(question: str, units) -> dict:
    """units: [(applicable_models, model_tag_source, text), ...]. 반환 {'ok': bool, 'issues': [...]}."""
    c = classify(question)
    issues = []
    models = c["models"]
    cov = set()
    for am, tag, text in units:
        cov.update(_covered(models, set(am), tag, text, len(models)))
    miss = [m for m in models if m not in cov]
    if miss:
        issues.append(f"model_not_covered:{miss}")
    if c["type"] in ("spec", "compare", "complex") and not any(
        re.search(r"\d", MODEL.sub("", t)) for _, _, t in units
    ):
        issues.append("no_numeric_evidence")
    if c["type"] in ("howto", "troubleshoot") and not any(
        any(STEP.match(ln_) for ln_ in t.split("\n")) for _, _, t in units
    ):
        issues.append("no_step_evidence")
    return {"ok": not issues, "issues": issues, "type": c["type"]}


def _fmt_ok(fmt, ans):
    if fmt == "json":
        m = re.search(r"\{.*\}|\[.*\]", ans, re.S)
        try:
            json.loads(m.group(0)) if m else None
            return bool(m)
        except Exception:
            return False
    if fmt == "table":
        return "|" in ans and ans.count("\n") >= 1
    if fmt == "one_line":
        return "\n" not in ans.strip()
    if fmt == "numbered":
        return len(re.findall(r"^\s*\d+[.)]", ans, re.M)) >= 2
    return True


def verify_answer(question: str, answer: str, evidence_texts: list[str]) -> dict:
    """사후 진단. evidence_texts: 인용된 근거 텍스트들. 반환 {'issues': [...], 'details': {...}}."""
    issues = []
    ev = "\n".join(evidence_texts)
    norm(ev)
    atoms = unit_atoms(
        re.sub(r"\[\s*\d+(?:\s*[,，]\s*\d+)*\s*\]", "", answer)
    )  # 인용 번호 [1] 은 사실이 아님, 단위 화이트리스트만
    unsupported = sorted(a for a in atoms if a not in unit_atoms(ev))
    if unsupported:
        issues.append("number_unit_not_in_evidence")
    models = question_models(question)
    if len(models) >= 2:
        absent = [m for m in models if m not in answer]
        if absent:
            issues.append("requested_model_missing_in_answer")
    bad_fmt = [f for f in output_formats(question) if not _fmt_ok(f, answer)]
    if bad_fmt:
        issues.append("format_not_followed")
    return {
        "issues": issues,
        "details": {
            "unsupported_atoms": unsupported[:8],
            "models_requested": models,
            "bad_formats": bad_fmt,
            "formats_requested": output_formats(question),
        },
    }


def normalize_format(question: str, answer: str) -> str:
    """사실 불변 후처리: (1) 한 줄 요구 시 줄바꿈을 공백으로, (2) 번호 목록 요구 시 한 줄에 이어진 '1) … 2) …' 를 줄바꿈으로. 그 외는 변경하지 않는다."""
    fm = output_formats(question)
    out = answer
    if "one_line" in fm and "\n" in out.strip():
        out = re.sub(r"\s*\n\s*", " ", out.strip())
    if (
        "numbered" in fm
        and len(re.findall(r"^\s*\d+[.)]", out, re.M)) < 2
        and len(re.findall(r"\d+[.)]\s", out)) >= 2
    ):
        out = re.sub(r"\s+(?=\d+[.)]\s)", "\n", out.strip())
    return out
