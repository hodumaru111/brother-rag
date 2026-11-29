"""생성 완결성 후보 F1(점검표)·F2(관계 점검)·F3(선택 검증) 오프라인 검증 — 가짜 검색기·가짜 LLM·합성 청크. API 호출·네트워크 0.

가짜 LLM 시험은 '배선'(어떤 입력이 생성기에 들어가고 어떤 단계가 언제 호출되는지)만 검증한다. 모델이 실제로 더 완전하게 답하는지는
유료 비교 실험의 몫이며 여기서 주장하지 않는다.
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from brag.completeness import CompletenessConfig
from brag.completeness import relation as rel
from brag.completeness import selective as sel
from brag.completeness.spec import analyze_question, render_checklist
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.store import ChunkStore
from brag.pipeline import RagPipeline
from brag.runtime import Deadline
from brag.schemas import Chunk, Status
from tests.test_pipeline import FakeRetriever, _cfg, _hit

M1, M2, M3 = "DCP-T730DW", "DCP-T830DW", "MFC-T930DW"
ROOT = Path(__file__).resolve().parent.parent


def mk(cid, title, models, text, src="section"):
    doc, page, _ = cid.split(":")
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="inkjet_manual",
        applicable_models=list(models),
        model_tag_source=src,
        title=title,
        page_start=int(page[1:]),
        page_end=int(page[1:]),
        source_url="https://example.invalid/inkjet.pdf",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text=text,
    )


A = mk("inkjet_ko:p0001:0001", "사양", (M1,), "무게 8.6kg")
B = mk("inkjet_ko:p0002:0001", "사양", (M2,), "무게 9.6kg")
C = mk("inkjet_ko:p0003:0001", "사양", (M3,), "무게 9.7kg")
TRAY = mk(
    "inkjet_ko:p0004:0001",
    "용지함",
    (M1,),
    "다용도 용지함 용량은 80매입니다.\n다용도 용지함에는 Letter/A4 크기 이상의 용지를 한 번에 1매만 넣을 수 있습니다.",
)
NOISE = mk(
    "inkjet_ko:p0005:0001",
    "소음",
    (M1,),
    "§ 소음\n속성 | 소음 | 48 dB(A)\n각주 (1): ISO 7779 기준으로 측정한 값입니다. 자세한 내용은 설명서를 참조하세요.",
)
STORE = ChunkStore([A, B, C, TRAY, NOISE])
ALL_OFF = {
    "requirement_aware": {"enabled": False},
    "relation_check": {"enabled": False},
    "selective_verify": {"enabled": False},
}


def cfg_with(gc):
    cfg = _cfg()
    opt = dict(cfg.get("optimization") or {})
    if gc is not None:
        opt["generation_completeness"] = gc
    cfg["optimization"] = opt
    return cfg


def run(gc, question, answer, verified=None, chunks=(A, B), spy=None):
    """answer = 초안, verified = 검증 호출에 돌려줄 답(None 이면 초안 그대로). (결과, 프롬프트 목록, 파이프라인)."""
    prompts: list[str] = []

    def respond(user: str) -> str:
        prompts.append(user)
        if "[초안]" in user:
            return verified if verified is not None else answer
        return answer

    cfg = cfg_with(gc)
    pipe = RagPipeline(
        cfg,
        retriever=FakeRetriever([_hit(c, i + 1) for i, c in enumerate(chunks)]),
        store=STORE,
        llm=LLMClient(cfg, backend=FakeBackend(respond)),
    )
    trace: dict = {}
    res = pipe.answer(question, Deadline(5), trace)
    return res, prompts, trace


def on(**kw):
    return {
        "requirement_aware": {"enabled": kw.get("f1", False)},
        "relation_check": {"enabled": kw.get("f2", False), "attach": kw.get("attach", False)},
        "selective_verify": {"enabled": kw.get("f3", False)},
    }


QC = f"{M1}와 {M2}의 무게는 각각 얼마인가요?"


# ───────────── 질문 분석·점검표(F1 재료) ─────────────
def test_simple_lookup_gets_no_checklist_and_compound_gets_model_item_grid():
    simple = analyze_question(f"{M1}의 무게는 얼마인가요?", [M1])
    assert not simple.needs_checklist and render_checklist(simple) == ""
    comp = analyze_question(f"{M1}, {M2}, {M3} 중 가장 무거운 모델과 그 무게는?", [M1, M2, M3])
    assert comp.multi_model and comp.comparison
    block = render_checklist(comp)
    assert all(m in block for m in (M1, M2, M3)) and "비교" in block
    assert "근거에 없는 값은 만들지 마세요" in block  # 근거 공백을 지어내지 않도록 명시


def test_confirmation_question_lists_the_values_the_question_asserts():
    spec = analyze_question(f"{M2}가 400mm x 350mm x 170mm에 7.0kg이라던데 맞나요?", [M2])
    assert spec.confirmation and spec.premise == ("400mm", "350mm", "170mm", "7.0kg")
    block = render_checklist(spec)
    assert "7.0kg" in block and "해당 모델의 값이 아님" in block


# ───────────── F1 배선 ─────────────
def test_f1_appends_the_checklist_only_when_enabled_and_only_for_compound_questions():
    _, off, _ = run(None, QC, "답 [1]")
    _, p1, tr = run(on(f1=True), QC, "답 [1]")
    assert "[답변 점검표]" not in off[0] and "[답변 점검표]" in p1[0]
    assert M1 in p1[0] and M2 in p1[0] and tr["gc"]["checklist_chars"] > 0
    _, simple, tr2 = run(on(f1=True), f"{M1}의 무게는 얼마인가요?", "8.6kg [1]", chunks=(A,))
    assert "[답변 점검표]" not in simple[0] and tr2["gc"]["checklist_chars"] == 0


def test_f1_wiring_lets_a_compliant_model_cover_every_model():
    """가짜 모델이 점검표가 있을 때만 모든 모델을 쓰도록 만든 배선 시험(실제 모델 효과의 증거가 아님)."""

    def respond_factory():
        return lambda u: (
            "DCP-T730DW 8.6kg [1]. DCP-T830DW 9.6kg [2]."
            if "[답변 점검표]" in u
            else "DCP-T730DW 8.6kg [1]."
        )

    results = {}
    for flag in (False, True):
        cfg = cfg_with(on(f1=flag))
        pipe = RagPipeline(
            cfg,
            retriever=FakeRetriever([_hit(A, 1), _hit(B, 2)]),
            store=STORE,
            llm=LLMClient(cfg, backend=FakeBackend(respond_factory())),
        )
        results[flag] = pipe.answer(QC, Deadline(5)).answer
    assert "9.6kg" not in results[False] and "9.6kg" in results[True]


# ───────────── F2 점검 ─────────────
def spec_for(q, models):
    return analyze_question(q, models)


def test_f2_flags_a_sentence_that_cites_evidence_of_another_model():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    found = rel.check(spec_for(QC, [M1, M2]), draft, [A, B], QC)
    mism = [f for f in found if f.code == "sentence_model_mismatch"]
    assert len(mism) == 1 and M2 in mism[0].detail and mism[0].kind == "structural"
    ok = "DCP-T830DW 무게는 9.6kg입니다 [2]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    assert not [
        f
        for f in rel.check(spec_for(QC, [M1, M2]), ok, [A, B], QC)
        if f.code == "sentence_model_mismatch"
    ]


def test_f2_ignores_document_level_model_tags_for_mismatch():
    doc = mk("inkjet_ko:p0009:0001", "전체", (M1,), "무게 8.6kg", src="document")
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]."
    found = rel.check(spec_for(QC, [M1, M2]), draft, [doc, B], QC)
    assert not [f for f in found if f.code == "sentence_model_mismatch"]


def test_f2_reports_missing_model_in_answer_and_missing_evidence_for_a_model():
    found = rel.check(spec_for(QC, [M1, M2]), "DCP-T730DW 8.6kg [1].", [A], QC)
    codes = {(f.code, f.detail) for f in found}
    assert ("model_not_in_answer", M2) in codes and ("model_without_context", M2) in codes
    assert ("model_not_in_answer", M1) not in codes


def test_f2_finds_unlinked_condition_footnote_and_premise_and_attaches_only_source_sentences():
    q = f"{M1}의 다용도 용지함에는 A4 용지를 몇 매 넣을 수 있나요?"
    found = rel.check(analyze_question(q, [M1]), "80매입니다 [1].", [TRAY], q)
    cond = [f for f in found if f.code == "condition_unlinked"]
    assert len(cond) == 1 and "1매만" in cond[0].sentence
    out = rel.append_conditions("80매입니다.", found)
    assert out.endswith(f"※ 근거 조건: {cond[0].sentence}") and cond[0].sentence in TRAY.text
    covered = rel.check(
        analyze_question(q, [M1]), "80매이며 한 번에 1매만 넣을 수 있습니다 [1].", [TRAY], q
    )
    assert not [f for f in covered if f.code == "condition_unlinked"]
    qn = f"{M1}의 인쇄 소음은 얼마인가요?"
    fn = rel.check(analyze_question(qn, [M1]), "48 dB(A)입니다 [1].", [NOISE], qn)
    assert [f for f in fn if f.code == "footnote_unlinked"]
    qp = f"{M2}가 400mm에 7.0kg이라던데 맞나요?"
    pr = rel.check(analyze_question(qp, [M2]), "아닙니다. 9.6kg입니다 [1].", [B], qp)
    assert {f.detail for f in pr if f.code == "premise_unaddressed"} == {"7.0kg"} or {
        f.detail for f in pr if f.code == "premise_unaddressed"
    } == {"400mm", "7.0kg"}


# ───────────── F3 신호·검증 ─────────────
def test_risk_signals_are_generic_and_simple_questions_only_react_to_strong_ones():
    simple = analyze_question(f"{M1}의 무게는?", [M1])
    assert sel.risk_signals(simple, [], "8.6kg") == []
    assert sel.risk_signals(simple, [rel.Finding("footnote_unlinked")], "8.6kg") == []
    assert sel.risk_signals(simple, [rel.Finding("condition_unlinked")], "x") == [
        "condition_unlinked"
    ]
    comp = analyze_question(f"{M1}, {M2}, {M3} 중 가장 무거운 모델과 무게는?", [M1, M2, M3])
    sig = sel.risk_signals(comp, [rel.Finding("model_not_in_answer", M2)], "A는 확인되지 않습니다")
    assert {"compound_requirements", "partial_not_found", "model_not_in_answer"} <= set(sig)
    assert sel.risk_signals(comp, [], "x", enabled=("premise_check",)) == []


def test_ungrounded_numbers_are_rejected_but_numbers_from_draft_or_evidence_pass():
    assert sel.ungrounded_numbers("8.6kg [1]", "8.6kg [1]", [A]) == []
    assert sel.accept_verified("8.6kg", "8.6kg 와 9.6kg", [A, B])
    assert sel.ungrounded_numbers("8.6kg 와 12.3kg [1]", "8.6kg [1]", [A, B]) == ["12.3"]
    assert not sel.accept_verified("8.6kg", "8.6kg, 12.3kg", [A, B])


def test_f3_verifies_only_when_signals_exist_and_applies_a_grounded_correction():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    fixed = "DCP-T830DW 무게는 9.6kg입니다 [2]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, prompts, tr = run(on(f1=True, f2=True, f3=True), QC, draft, verified=fixed)
    assert len(prompts) == 2 and "검수자" in prompts[1] and "[답변 점검표]" in prompts[1]
    assert res.status == Status.ANSWERED and "9.6" in res.answer
    assert res.citations == [B.chunk_id, A.chunk_id]
    assert tr["gc"]["verify"] is True and "sentence_model_mismatch" in tr["gc"]["signals"]
    assert tr["gc"]["verified"] is True and "verify_rejected" not in tr["gc"]
    clean = "DCP-T830DW 무게는 9.6kg입니다 [2]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res2, prompts2, tr2 = run(on(f1=True, f2=True, f3=True), QC, clean)
    assert len(prompts2) == 1 and tr2["gc"]["verify"] is False  # 신호가 없으면 검증 호출 0


def test_compound_alone_does_not_trigger_verification_unless_compound_always():
    comp = analyze_question(f"{M1}, {M2}, {M3} 중 가장 무거운 모델과 무게는?", [M1, M2, M3])
    sig = sel.risk_signals(comp, [], "A 8.6kg [1] B 9.6kg [2] C 9.7kg [3]")
    assert sig == ["compound_requirements"]
    assert not sel.should_verify(sig) and sel.should_verify(sig, compound_always=True)
    assert sel.should_verify(["footnote_unlinked"]) and not sel.should_verify([])
    cfg = CompletenessConfig.from_opt(
        {
            "generation_completeness": {
                "selective_verify": {"enabled": True, "compound_always": True}
            }
        }
    )
    assert cfg.compound_always and cfg.selective_verify


def test_f3_alone_still_finds_structural_signals_without_the_f2_flag():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    fixed = "DCP-T830DW 무게는 9.6kg입니다 [2]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, prompts, tr = run(on(f3=True), QC, draft, verified=fixed)
    assert len(prompts) == 2 and "9.6" in res.answer and tr["gc"]["verified"] is True
    assert "[답변 점검표]" not in prompts[0]  # F1 은 꺼져 있다 — 독립 플래그


def test_f3_rejects_a_verification_that_invents_a_number_and_keeps_the_draft():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    invented = "DCP-T830DW 무게는 12.3kg입니다 [2]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, prompts, tr = run(on(f2=True, f3=True), QC, draft, verified=invented)
    assert len(prompts) == 2 and tr["gc"]["verify_rejected"] == "ungrounded_number"
    assert "12.3" not in res.answer and res.status == Status.ANSWERED


def test_f3_keeps_existing_citation_policy_when_the_verified_answer_cites_a_missing_evidence():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    bad = "DCP-T830DW 무게는 9.6kg입니다 [9]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, _, _ = run(on(f2=True, f3=True), QC, draft, verified=bad)
    assert res.status == Status.ANSWERED and res.citations == [A.chunk_id]  # 초안으로 되돌림


def test_f3_off_never_calls_verification_even_with_signals():
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, prompts, tr = run(on(f1=True, f2=True), QC, draft)
    assert len(prompts) == 1 and tr["gc"]["verify"] is False
    assert any(f["code"] == "sentence_model_mismatch" for f in tr["gc"]["findings"])


def test_normal_refusal_is_retained_and_costs_no_extra_call():
    res, prompts, _ = run(on(f1=True, f2=True, f3=True), QC, "INSUFFICIENT_EVIDENCE")
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(prompts) == 1


def test_simple_question_keeps_the_f0_path_even_with_all_flags_on():
    q = f"{M1}의 무게는 얼마인가요?"
    base, base_prompts, _ = run(None, q, "8.6kg입니다 [1].", chunks=(A,))
    full, full_prompts, tr = run(on(f1=True, f2=True, f3=True), q, "8.6kg입니다 [1].", chunks=(A,))
    assert full_prompts == base_prompts and full.answer == base.answer
    assert full.citations == base.citations and len(full.llm_calls) == len(base.llm_calls) == 1
    assert tr["gc"]["verify"] is False


def test_attach_adds_source_condition_only_when_enabled_and_keeps_citations():
    q = f"{M1}의 다용도 용지함에는 A4 용지를 몇 매 넣을 수 있나요?"
    off, _, _ = run(on(f2=True), q, "80매입니다 [1].", chunks=(TRAY,))
    att, _, _ = run(on(f2=True, attach=True), q, "80매입니다 [1].", chunks=(TRAY,))
    assert "※" not in off.answer and "※ 근거 조건:" in att.answer and "1매만" in att.answer
    assert att.citations == off.citations == [TRAY.chunk_id]


# ───────────── 플래그 전부 꺼짐 == F0 ─────────────
@pytest.mark.parametrize("gc", [None, {}, ALL_OFF])
def test_all_flags_off_is_identical_to_f0(gc, monkeypatch):
    import brag.pipeline as pl

    seen = []
    real = pl.generate_answer
    monkeypatch.setattr(
        pl, "generate_answer", lambda *a, **k: (seen.append(set(k)), real(*a, **k))[1]
    )
    draft = "DCP-T830DW 무게는 8.6kg입니다 [1]. DCP-T730DW 무게는 8.6kg입니다 [1]."
    res, prompts, tr = run(gc, QC, draft)
    assert len(prompts) == 1 and "[답변 점검표]" not in prompts[0]
    assert not ({"draft_gate", "gate_verify_prompt", "verify_accept"} & seen[0])
    assert "gc" not in tr
    assert res.answer == draft.replace(" [1]", "") and res.citations == [A.chunk_id]
    cc = CompletenessConfig.from_opt({"generation_completeness": gc} if gc is not None else {})
    assert not cc.any and not cc.relation_attach


def test_default_config_files_do_not_enable_any_candidate():
    for name in ("configs/base.yaml", "configs/final_preparation/bge_v16.yaml"):
        from brag.config import load_config

        assert not CompletenessConfig.from_opt(
            load_config(ROOT / name).get("optimization") or {}
        ).any


def test_enabling_selective_verify_requires_an_existing_prompt_file():
    bad = on(f3=True)
    bad["selective_verify"]["prompt"] = "no_such_prompt"
    with pytest.raises(FileNotFoundError):
        run(bad, QC, "x")


# ───────────── 평가 정보 비유입·하드코딩 금지 ─────────────
def test_completeness_api_takes_no_gold_keyfacts_or_question_ids():
    forbidden = re.compile(r"gold|key_fact|qid|expected|answerable|eval", re.I)
    for fn in (
        analyze_question,
        render_checklist,
        rel.check,
        rel.append_conditions,
        sel.risk_signals,
    ):
        assert not [p for p in inspect.signature(fn).parameters if forbidden.search(p)], fn.__name__
    import brag.pipeline as pl

    assert list(inspect.signature(pl.RagPipeline.answer).parameters) == [
        "self",
        "question",
        "deadline",
        "trace",
    ]


def test_sources_and_prompt_contain_no_eval_ids_or_eval_question_text():
    files = list((ROOT / "src/brag/completeness").glob("*.py")) + [
        ROOT / "src/brag/generate/prompts/verify_c1.md"
    ]
    text = "\n".join(f.read_text(encoding="utf-8") for f in files)
    assert not re.search(r"\b(?:D5|T|MIX|DEV)-\d{2,3}\b", text)
    assert not re.search(r"key_facts|gold_evidence", text)
    questions = [
        json.loads(x)["question"]
        for x in (ROOT / "eval/dev_team.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    assert questions and not [q for q in questions if len(q) >= 10 and q in text]


# ───────────── 실험 구성(arm)·계획 ─────────────
def _lib():
    from brag.config import load_config
    from exp_day5 import experiment_plan as ep

    return ep, ep.load_arm_library(load_config)


def test_completeness_arms_differ_from_f0_only_in_their_flags():
    import copy

    from brag.config import load_config

    ep, lib = _lib()
    base = ep.resolve_arm_config(lib["n_a144"], load_config)
    assert (
        "generation_completeness" not in base["optimization"]
    )  # F0 = 기존 n_a144, 플래그 키 자체가 없다
    expect = {
        "gc_f1": (True, False, False, False),
        "gc_f2": (False, True, True, False),
        "gc_f1f2": (True, True, True, False),
        "gc_f3": (False, False, False, True),
        "gc_f1f2f3": (True, True, True, True),
    }
    for name, (f1, f2, att, f3) in expect.items():
        cfg = ep.resolve_arm_config(lib[name], load_config)
        got = CompletenessConfig.from_opt(cfg["optimization"])
        assert (
            got.requirement_aware,
            got.relation_check,
            got.relation_attach,
            got.selective_verify,
        ) == (
            f1,
            f2,
            att,
            f3,
        ), name
        rest = copy.deepcopy(cfg)
        rest["optimization"].pop("generation_completeness")
        assert rest == base, name  # 그 밖의 설정은 F0 와 완전히 같다
        assert lib[name].vs == "n_a144" and lib[name].pipe == {}


def test_plan_estimate_counts_the_f3_verification_call_only_for_f3_arms():
    from brag.config import load_config

    ep, lib = _lib()
    f0 = ep.chat_stages(ep.resolve_arm_config(lib["n_a144"], load_config))
    f1 = ep.chat_stages(ep.resolve_arm_config(lib["gc_f1"], load_config))
    f3 = ep.chat_stages(ep.resolve_arm_config(lib["gc_f3"], load_config))
    assert "gc_verify" not in f0 and f1 == f0 and f3 == {**f0, "gc_verify": 1}
    typ = lambda n: ep.chat_calls_per_question(ep.resolve_arm_config(lib[n], load_config))[0]  # noqa: E731
    assert typ("gc_f3") == typ("n_a144") + 1 and typ("gc_f1") == typ("n_a144")


def test_a_failure_inside_the_optional_check_falls_back_to_the_f0_path(monkeypatch):
    import brag.pipeline as pl

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(pl, "analyze_question", boom)
    res, prompts, tr = run(on(f1=True, f2=True, f3=True), QC, "DCP-T730DW 8.6kg [1].")
    assert res.status == Status.ANSWERED and len(prompts) == 1 and "[답변 점검표]" not in prompts[0]
    assert "synthetic failure" in tr["gc"]["error"]
