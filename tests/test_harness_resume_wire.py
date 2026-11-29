"""P0-3 회귀 시험: 재개 원자성·설정 불변(D-05)과 평가-API 응답 동치(D-06). 합성 fixture·가짜 파이프라인만 — LLM·임베딩·네트워크 호출 0.

Codex 재현 시험의 결함 동작(잘리기 전 원문 채점, 오류 상태 내부 잔여 답 채점, records 만 있는 문항 건너뛰기로 api 행 영구 누락,
시작마다 config.json 덮어쓰기)을 '결함 동작 없음' 단언으로 뒤집었다.
"""

from __future__ import annotations

import copy
import json
import socket
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from brag.app.convert import MAX_RESPONSE_BYTES
from brag.config import load_config
from brag.generate.store import ChunkStore
from brag.schemas import Chunk, EvalItem, PipelineResult, RetrievalHit, RunRecord, Stage, Status
from exp_day5 import final_live, run_resume
from exp_day5.api_replay import api_record
from exp_day5.run_resume import (
    ResumeBlockedError,
    ResumeConfigMismatchError,
    prepare_run_dir,
    reconcile_run,
)

SHA = "a" * 40
MODEL = "MFC-L2805DW"
API_CFG = load_config("configs/base.yaml")["api"]


def chunk(text="Synthetic text"):
    return Chunk(
        chunk_id="laser_ko:p0001:0001",
        document_id="laser_ko",
        document_type="laser_manual",
        applicable_models=[MODEL],
        model_tag_source="section",
        title="Synthetic fixture",
        page_start=1,
        page_end=1,
        source_url="",
        version="synthetic",
        collected_at=datetime(2026, 11, 29),
        text=text,
    )


def hit():
    return RetrievalHit(
        chunk_id="laser_ko:p0001:0001",
        rank=1,
        score=1.0,
        document_id="laser_ko",
        page_start=1,
        page_end=1,
        applicable_models=[MODEL],
    )


def raw_record(qid="q1", status=Status.ANSWERED, answer="alpha", run_id="synthetic"):
    return RunRecord(
        run_id=run_id,
        qid=qid,
        config_name="synthetic",
        git_sha=SHA,
        started_at=datetime(2026, 11, 29),
        latency_ms=1,
        answer=answer,
        status=status,
        citations=["laser_ko:p0001:0001"],
        detected_models=[MODEL],
        retrieval={Stage.VECTOR: [hit()]},
    ).model_dump(mode="json")


def convert(raw, **kw):
    kw = {"companion": False, "attach": False, **kw}
    return api_record(raw, API_CFG, ChunkStore([chunk()]), **kw)


# ═════════════ D-06: 평가 채점 대상 = 운영 응답 답변 ═════════════
def test_long_answer_is_graded_as_the_truncated_wire_answer():
    out, resp, _ = convert(raw_record(answer="A" * 70000 + "TAIL_FACT"))
    assert (
        out["answer"] == resp.answer
    )  # Codex 재현 반전: 이전에는 out["answer"] 가 잘리기 전 원문이었다
    assert "TAIL_FACT" not in out["answer"] and "TAIL_FACT" in out["answer_internal"]
    assert out["answer_truncated"] is True
    assert len(resp.model_dump_json().encode()) < MAX_RESPONSE_BYTES


def test_short_answer_is_unchanged_and_internal_text_preserved():
    out, resp, _ = convert(raw_record(answer="alpha"))
    assert out["answer"] == resp.answer == "alpha"
    assert out["answer_internal"] == "alpha" and out["answer_truncated"] is False
    assert out["abstained"] is False


def test_answer_with_surrounding_whitespace_is_stripped_like_the_wire():
    out, resp, _ = convert(raw_record(answer="  alpha \n"))
    assert out["answer"] == resp.answer == "alpha" and out["answer_internal"] == "  alpha \n"
    assert out["answer_truncated"] is False


def test_multibyte_korean_answer_is_cut_by_bytes_not_characters():
    long_ko = "가" * 30000 + "꼬리사실"  # UTF-8 로 약 90KB
    out, resp, _ = convert(raw_record(answer=long_ko))
    assert out["answer"] == resp.answer and out["answer_truncated"] is True
    assert "꼬리사실" not in out["answer"] and "꼬리사실" in out["answer_internal"]
    assert len(resp.model_dump_json().encode()) < MAX_RESPONSE_BYTES
    ok = "가" * 15000 + "끝"  # 약 45KB — 제한 이내
    out2, resp2, _ = convert(raw_record(answer=ok))
    assert out2["answer"] == ok and out2["answer_truncated"] is False


def test_error_status_is_graded_as_the_abstain_message_not_internal_residue():
    out, resp, _ = convert(raw_record(status=Status.GENERATION_ERROR, answer="internal residual"))
    assert resp.abstained and out["answer"] == resp.answer == API_CFG["abstain_message"]
    assert out["answer_internal"] == "internal residual" and out["abstained"] is True
    assert out["status"] == "generation_error"  # 상태는 그대로 — 점수는 0


def test_attach_is_applied_before_conversion_and_short_answer_matches_footnote_notes():
    raw = raw_record(answer="alpha")
    with patch("exp_day5.api_replay.footnote_notes", lambda ans, cited: ans + "\n[각주] X"):
        out, resp, _ = convert(raw, attach=True)
        assert out["answer"] == resp.answer == "alpha\n[각주] X"
        # 긴 답: 각주는 답변 끝에 붙으므로 운영과 같이 변환(잘림) 이후엔 사라진다 — 평가도 같은 결과를 채점한다
        big = convert(raw_record(answer="A" * 70000), attach=True)
        assert big[0]["answer"] == big[1].answer and not big[0]["answer"].endswith("[각주] X")
        assert big[0]["answer_internal"] == "A" * 70000  # 각주 적용 전 원문


def test_conversion_does_not_change_other_fields_and_is_idempotent():
    raw = raw_record(answer="alpha")
    before = copy.deepcopy(raw)
    out1, _, _ = convert(raw)
    out2, _, _ = convert(raw)
    assert raw == before and out1 == out2
    assert {
        k: v
        for k, v in out1.items()
        if k not in ("citations", "answer_internal", "answer_truncated", "abstained")
    } == {k: v for k, v in before.items() if k != "citations"}


def test_grader_receives_the_wire_answer_not_the_untrimmed_original(tmp_path):
    from tests.test_grade_cache_identity import MockJudge, item, make_grader

    out, _, _ = convert(raw_record(answer="A" * 70000 + "TAIL_FACT"))
    judge = MockJudge()
    g = make_grader(tmp_path / "c.jsonl", judge)
    g.grade_run({"q1": item()}, {"q1": out})
    assert judge.calls == 1 and "TAIL_FACT" not in judge.prompts[0]


# ═════════════ D-05: 재개 판정·복구·설정 불변 (run_resume 단위) ═════════════
def write_rows(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def make_run(tmp, qids=("q1", "q2"), *, trace=True, api=True, name="run"):
    d = tmp / name
    write_rows(d / "records.jsonl", [raw_record(q) for q in qids])
    if trace:
        write_rows(d / "trace.jsonl", [{"qid": q, "context": []} for q in qids])
    if api:
        write_rows(d / "api" / "records.jsonl", [convert(raw_record(q))[0] for q in qids])
    return d


def count(path):
    return len(run_resume.read_rows(path))


def test_complete_run_reconciles_without_changes(tmp_path):
    d = make_run(tmp_path)
    before = (d / "api" / "records.jsonl").read_bytes()
    rep = reconcile_run(d, lambda raw: pytest.fail("복구 대상이 없어야 한다"))
    assert rep["repaired_api"] == [] and rep["done"] == ["q1", "q2"]
    assert (d / "api" / "records.jsonl").read_bytes() == before


def test_missing_api_row_is_repaired_from_stored_records_without_llm(tmp_path):
    d = make_run(tmp_path)
    rows = run_resume.read_rows(d / "api" / "records.jsonl")
    write_rows(d / "api" / "records.jsonl", rows[:1])  # q2 의 api 행이 없는 중단 상태
    records_before = (d / "records.jsonl").read_bytes()
    trace_before = (d / "trace.jsonl").read_bytes()
    calls = []

    def conv(raw):
        calls.append(raw["qid"])
        return convert(raw)[0]

    rep = reconcile_run(d, conv)
    assert calls == ["q2"] and rep["repaired_api"] == ["q2"] and rep["n_api_after"] == 2
    assert [r["qid"] for r in run_resume.read_rows(d / "api" / "records.jsonl")] == ["q1", "q2"]
    assert (d / "records.jsonl").read_bytes() == records_before and (
        d / "trace.jsonl"
    ).read_bytes() == trace_before
    again = reconcile_run(d, conv)  # 반복 복구는 중복을 만들지 않는다
    assert (
        again["repaired_api"] == [] and count(d / "api" / "records.jsonl") == 2 and calls == ["q2"]
    )


def test_all_api_rows_missing_are_repaired(tmp_path):
    d = make_run(tmp_path, api=False)
    rep = reconcile_run(d, lambda raw: convert(raw)[0])
    assert rep["repaired_api"] == ["q1", "q2"] and count(d / "api" / "records.jsonl") == 2


def test_records_without_trace_is_blocked_and_nothing_is_fabricated(tmp_path):
    d = make_run(tmp_path, trace=False, api=False)
    with pytest.raises(ResumeBlockedError, match="trace 없는 문항"):
        reconcile_run(d, lambda raw: pytest.fail("원자료가 모자라면 변환하지 않는다"))
    assert not (d / "api" / "records.jsonl").exists()


def test_api_or_trace_only_qid_is_blocked(tmp_path):
    d = make_run(tmp_path)
    write_rows(d / "api" / "records.jsonl", [convert(raw_record(q))[0] for q in ("q1", "q2", "q9")])
    with pytest.raises(ResumeBlockedError, match="records 에 없는 qid"):
        reconcile_run(d, lambda raw: convert(raw)[0])
    d2 = make_run(tmp_path, name="run2")
    write_rows(d2 / "trace.jsonl", [{"qid": q} for q in ("q1", "q2", "q9")])
    with pytest.raises(ResumeBlockedError):
        reconcile_run(d2, lambda raw: convert(raw)[0])


def test_duplicate_qid_and_torn_line_are_blocked_without_modifying_files(tmp_path):
    d = make_run(tmp_path)
    write_rows(d / "records.jsonl", [raw_record("q1"), raw_record("q1")])
    with pytest.raises(ResumeBlockedError, match="중복"):
        reconcile_run(d, lambda raw: convert(raw)[0])
    d2 = make_run(tmp_path, name="run2")
    with (d2 / "api" / "records.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"qid": "q3", "sta')  # 끊긴 쓰기
    torn = (d2 / "api" / "records.jsonl").read_bytes()
    with pytest.raises(ResumeBlockedError, match="훼손"):
        reconcile_run(d2, lambda raw: convert(raw)[0])
    assert (d2 / "api" / "records.jsonl").read_bytes() == torn  # 삭제·수정하지 않는다


SNAP = {"generation": {"prompt_version": "v16"}, "k": 1}
CON = {"set": "max30", "eval_set_sha256": "e" * 64, "git_sha": SHA, "grade_contract": {"schema": 2}}


def test_prepare_creates_snapshot_once_and_resume_compares_only(tmp_path):
    d = tmp_path / "r1"
    assert prepare_run_dir(d, SNAP, CON) == "created"
    cfg_bytes, con_bytes = (d / "config.json").read_bytes(), (d / "contract.json").read_bytes()
    assert not list(d.glob("*.tmp"))
    assert prepare_run_dir(d, copy.deepcopy(SNAP), copy.deepcopy(CON)) == "resumed"
    assert (d / "config.json").read_bytes() == cfg_bytes and (
        d / "contract.json"
    ).read_bytes() == con_bytes


def test_config_change_blocks_resume_and_preserves_the_snapshot(tmp_path):
    d = tmp_path / "r1"
    prepare_run_dir(d, SNAP, CON)
    before = (d / "config.json").read_bytes()
    with pytest.raises(ResumeConfigMismatchError, match="새 --out"):
        prepare_run_dir(d, {**SNAP, "k": 2}, CON)
    assert (d / "config.json").read_bytes() == before  # Codex 재현 반전: 덮어쓰지 않는다


@pytest.mark.parametrize(
    "change",
    [
        {"eval_set_sha256": "f" * 64},
        {"set": "dev30"},
        {"grade_contract": {"schema": 3}},
        {"index_meta_sha256": "1" * 64},
    ],
)
def test_contract_change_blocks_resume(tmp_path, change):
    d = tmp_path / "r1"
    prepare_run_dir(d, SNAP, CON)
    with pytest.raises(ResumeConfigMismatchError, match="평가 계약"):
        prepare_run_dir(d, SNAP, {**CON, **change})


def test_git_sha_change_blocks_unless_explicitly_allowed(tmp_path):
    d = tmp_path / "r1"
    prepare_run_dir(d, SNAP, CON)
    with pytest.raises(ResumeConfigMismatchError, match="allow-git-change"):
        prepare_run_dir(d, SNAP, {**CON, "git_sha": "b" * 40})
    assert (
        prepare_run_dir(d, SNAP, {**CON, "git_sha": "b" * 40}, allow_git_change=True) == "resumed"
    )
    with pytest.raises(ResumeConfigMismatchError):  # git 만 허용한 것이지 다른 계약 변경은 아니다
        prepare_run_dir(d, SNAP, {**CON, "git_sha": "b" * 40, "set": "x"}, allow_git_change=True)


def test_records_without_snapshot_cannot_be_verified(tmp_path):
    d = make_run(tmp_path)
    with pytest.raises(ResumeBlockedError, match="config.json 이 없어"):
        prepare_run_dir(d, SNAP, CON)


def test_legacy_run_without_contract_is_not_resumed_nor_given_a_retroactive_contract(tmp_path):
    """독립 검수 반영(이전 판은 config 비교만 하고 resumed 를 돌려줬다): 계약 없는 기록은 정식 평가로 이어 쓰지 않는다."""
    d = make_run(tmp_path)
    (d / "config.json").write_text(json.dumps(SNAP), encoding="utf-8")
    before = {f.name: f.read_bytes() for f in d.rglob("*") if f.is_file()}
    with pytest.raises(ResumeBlockedError, match="contract.json 이 없다"):
        prepare_run_dir(d, SNAP, CON)
    assert not (d / "contract.json").exists()  # 없던 계약을 사실처럼 소급 생성하지 않는다
    assert {f.name: f.read_bytes() for f in d.rglob("*") if f.is_file()} == before  # 기존 기록 불변


# ═════════════ final_live.main 통합: 가짜 파이프라인으로 중단·재개 ═════════════
class FakePipe:
    def __init__(self, cfg, answers=None, explode=False):
        self.cfg, self.selector, self.store = (
            copy.deepcopy(cfg),  # 하네스가 pipe.cfg 를 바꿔도 시험의 설정 원본이 오염되지 않게
            SimpleNamespace(coverage=False),
            ChunkStore([chunk()]),
        )
        self.prompt_version, self.answers, self.explode, self.calls = (
            "v16",
            answers or {},
            explode,
            [],
        )

    def answer(self, question, deadline, trace=None):
        if self.explode:
            raise AssertionError("재개 복구에서 생성 파이프라인을 호출하면 안 된다")
        self.calls.append(question)
        if trace is not None:
            trace["context"] = ["laser_ko:p0001:0001"]
        return PipelineResult(
            status=Status.ANSWERED,
            answer=self.answers.get(question, "alpha"),
            citations=["laser_ko:p0001:0001"],
            detected_models=[MODEL],
            retrieval={Stage.VECTOR: [hit()]},
            llm_calls=[],
        )


class MiniGrader:
    """Grader 대역: 채점에 쓰인 답변을 기록하고 LLM 은 부르지 않는다."""

    def __init__(self):
        self.cost, self.tokens, self.model, self.legacy_hits = 0, [0, 0], "judge-x", 0
        self.client = SimpleNamespace(complete=lambda *a, **k: pytest.fail("채점 LLM 호출 금지"))
        self.last_run_invalid, self.seen = {}, []

    cache: dict = {}  # report 단계의 사전 계산: 모든 답변이 캐시에 있다고 가정(채점 호출 0)

    def identity(self, item, answer):
        return f"{item['qid']}:{answer}"

    def cached(self, item, answer):
        return "new"

    def grade_run(self, items, recs):
        self.seen += [r["answer"] for r in recs.values()]
        return {q: 1.0 if r["status"] == "answered" else 0.0 for q, r in recs.items()}


def eval_items(*qids):
    return [
        EvalItem(
            qid=q,
            question=f"Synthetic question {q}",
            category="spec",
            target_models=[MODEL],
            answerable=True,
            gold_answer="alpha",
            key_facts=["alpha"],
            gold_evidence=[{"document_id": "laser_ko", "page": 1}],
            source="team",
        ).model_dump(mode="json")
        for q in qids
    ]


@pytest.fixture
def env(tmp_path):
    idx = tmp_path / "idx"
    idx.mkdir()
    (idx / "index_meta.json").write_text('{"dimension":1536}')
    ev = tmp_path / "eval.jsonl"
    ev.write_text("\n".join(json.dumps(x) for x in eval_items("q1", "q2")), encoding="utf-8")
    cfg = {
        "data": {"index_dir": str(idx)},
        "generation": {"model": "gen-x"},
        "optimization": {"selector": {}, "subq": {}},
        "api": API_CFG,
        "timeout_s": 60,
        "pricing": {"models": {"gen-x": {"input": 0.1, "output": 0.5}}},
    }
    return SimpleNamespace(tmp=tmp_path, ev=ev, cfg=cfg, out=tmp_path / "out", grader=MiniGrader())


def approval_for(plan, path, scale=10, extra=None):
    """dry-run 이 쓴 계획 해시·총량 위에 충분한 상한의 승인 기록을 만든다(시험 전용 — 실제 승인은 사람이 쓴다)."""
    t = plan["estimate"]["totals"]
    extra = (10 if scale > 1 else 0) if extra is None else extra
    path.write_text(
        json.dumps(
            {
                "approved_by": "test",
                "approved_at": "2026-11-29",
                "plan_sha256": plan["plan_sha256"],
                "max_chat_calls": t["chat_calls_max"] * scale + extra,
                "max_judge_calls": t["judge_calls_max"] * scale + extra,
                "max_embedding_calls": t["embedding_calls_max"] * scale + extra,
                "max_cost_usd": 100.0,
                "embedding_price_per_1m_usd": 0.02,
                "provider_limit_status": "enforced",
                "provider_hard_limit_usd": 100.0,
                "provider_hard_limit_confirmed_by": "test",
                "official_scoring_status": "closed",
            }
        ),
        encoding="utf-8",
    )
    return path


def run_main(env, pipe, *extra, sha=SHA, execute=True, argv=None):
    base = ["--phase", "full", "--out", str(env.out)]
    with (
        patch.object(final_live, "SETS", {"max30": str(env.ev)}),
        patch.object(final_live, "load_dotenv"),
        patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
        patch.object(final_live, "build_pipeline", return_value=pipe),
        patch.object(final_live, "Grader", return_value=env.grader),
        patch.object(final_live, "embedding_meter", return_value=nullcontext()),
        patch.object(final_live.subprocess, "check_output", return_value=sha.encode()),
        patch.object(socket.socket, "connect", side_effect=AssertionError("네트워크 호출 금지")),
    ):
        if not execute:
            final_live.main(base + list(extra))
            return
        final_live.main(
            base + [a for a in extra if a != "--allow-git-change"]
        )  # dry-run: 계획만(호출 0)
        plan = json.loads((env.out / "plan.dry-run.json").read_text(encoding="utf-8"))
        ap = approval_for(plan, env.tmp / "approval.json")
        final_live.main(base + list(extra) + ["--execute", "--approval", str(ap)])


def runs(env):
    return [env.out / "v16" / "max30" / f"r{i}" for i in (1, 2)]


def test_fresh_run_writes_three_consistent_files_snapshot_and_contract(env):
    pipe = FakePipe(env.cfg)
    run_main(env, pipe)
    assert len(pipe.calls) == 4  # 2문항 × 2회차
    for d in runs(env):
        assert [count(d / f) for f in ("records.jsonl", "trace.jsonl", "api/records.jsonl")] == [
            2,
            2,
            2,
        ]
        con = json.loads((d / "contract.json").read_text(encoding="utf-8"))
        assert (
            con["set"] == "max30"
            and con["git_sha"] == SHA
            and con["grade_contract"]["judge_model"] == "judge-x"
        )
        assert (
            len(con["eval_set_sha256"]) == 64
            and json.loads((d / "config.json").read_text(encoding="utf-8"))["generation"][
                "prompt_version"
            ]
            == "v16"
        )


def test_interrupted_after_trace_resumes_by_repairing_api_without_any_llm_call(env):
    run_main(env, FakePipe(env.cfg))
    r1 = runs(env)[0]
    rows = run_resume.read_rows(r1 / "api" / "records.jsonl")
    write_rows(r1 / "api" / "records.jsonl", rows[:1])  # q2 변환 직전에 끊긴 상태
    snap_before = (r1 / "config.json").read_bytes()
    con_before = (r1 / "contract.json").read_bytes()
    rec_before = (r1 / "records.jsonl").read_bytes()
    env.grader.seen.clear()
    pipe = FakePipe(env.cfg, explode=True)  # 생성 호출이 일어나면 AssertionError
    run_main(env, pipe)
    assert pipe.calls == []
    assert count(r1 / "api" / "records.jsonl") == 2  # Codex 재현 반전: 영구 누락되지 않는다
    assert (r1 / "config.json").read_bytes() == snap_before and (
        r1 / "contract.json"
    ).read_bytes() == con_before
    assert (r1 / "records.jsonl").read_bytes() == rec_before
    run_main(env, pipe)  # 한 번 더 재개해도 중복 없음
    assert count(r1 / "api" / "records.jsonl") == 2


def test_resume_continues_only_unfinished_questions(env):
    run_main(env, FakePipe(env.cfg))
    r2 = runs(env)[1]
    for f in (
        "records.jsonl",
        "trace.jsonl",
        "api/records.jsonl",
    ):  # r2 의 q2 를 통째로 제거(아직 시작 안 함)
        write_rows(r2 / f, run_resume.read_rows(r2 / f)[:1])
    pipe = FakePipe(env.cfg)
    run_main(env, pipe)
    assert pipe.calls == ["Synthetic question q2"]
    assert [count(r2 / f) for f in ("records.jsonl", "trace.jsonl", "api/records.jsonl")] == [
        2,
        2,
        2,
    ]


def test_resume_blocked_when_trace_is_missing(env):
    run_main(env, FakePipe(env.cfg))
    r1 = runs(env)[0]
    write_rows(r1 / "trace.jsonl", run_resume.read_rows(r1 / "trace.jsonl")[:1])
    api_before = (r1 / "api" / "records.jsonl").read_bytes()
    with pytest.raises(ResumeBlockedError):
        run_main(env, FakePipe(env.cfg, explode=True))
    assert (r1 / "api" / "records.jsonl").read_bytes() == api_before


def test_resume_with_changed_config_is_blocked_and_snapshot_preserved(env):
    run_main(env, FakePipe(env.cfg))
    before = {d.name: (d / "config.json").read_bytes() for d in runs(env)}
    env.cfg["generation"]["model"] = "gen-y"  # 설정 변경
    env.cfg["pricing"]["models"]["gen-y"] = {"input": 0.1, "output": 0.5}
    with pytest.raises(
        SystemExit, match="다른 실험 계획"
    ):  # 계획 수준 차단(실험 계획 해시가 달라짐)
        run_main(env, FakePipe(env.cfg, explode=True))
    assert {d.name: (d / "config.json").read_bytes() for d in runs(env)} == before
    (env.out / "plan.json").unlink()  # 계획 파일이 없는 구형 폴더라도 run 수준 스냅샷 비교가 막는다
    with pytest.raises(ResumeConfigMismatchError):
        run_main(env, FakePipe(env.cfg, explode=True))
    assert {d.name: (d / "config.json").read_bytes() for d in runs(env)} == before


def test_resume_with_changed_eval_set_or_git_is_blocked(env):
    run_main(env, FakePipe(env.cfg))
    with pytest.raises(ResumeConfigMismatchError, match="git_sha"):
        run_main(env, FakePipe(env.cfg, explode=True), sha="c" * 40)
    run_main(env, FakePipe(env.cfg, explode=True), "--allow-git-change", sha="c" * 40)  # 명시 허용
    env.ev.write_text(
        "\n".join(json.dumps(x) for x in eval_items("q1", "q2", "q3")), encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="다른 실험 계획"):  # 평가셋이 바뀌면 계획 해시가 달라진다
        run_main(env, FakePipe(env.cfg, explode=True), "--allow-git-change")
    (env.out / "plan.json").unlink()
    with pytest.raises(ResumeConfigMismatchError, match="eval_set_sha256"):
        run_main(env, FakePipe(env.cfg, explode=True), "--allow-git-change")


def test_graded_text_is_the_wire_answer_and_original_is_kept_in_records(env):
    big = "A" * 70000 + "TAIL_FACT"
    pipe = FakePipe(env.cfg, answers={"Synthetic question q1": big})
    run_main(env, pipe)
    r1 = runs(env)[0]
    assert "TAIL_FACT" in run_resume.read_rows(r1 / "records.jsonl")[0]["answer"]  # 내부 원문 보존
    api = run_resume.read_rows(r1 / "api" / "records.jsonl")[0]
    assert (
        api["answer_truncated"] is True
        and "TAIL_FACT" not in api["answer"]
        and "TAIL_FACT" in api["answer_internal"]
    )
    assert env.grader.seen and all(
        "TAIL_FACT" not in a for a in env.grader.seen
    )  # 채점기에는 운영 응답 답변이 전달됐다


def test_summary_is_not_issued_for_incomplete_runs_but_run_continues(env, capsys):
    run_main(env, FakePipe(env.cfg))
    r1 = runs(env)[0]
    for f in ("records.jsonl", "trace.jsonl", "api/records.jsonl"):
        write_rows(r1 / f, run_resume.read_rows(r1 / f)[:1])
    # 보고만 다시(phase=report): 불완전 회차가 있으면 정식 점수 대신 INTEGRITY 알림
    with (
        patch.object(final_live, "SETS", {"max30": str(env.ev)}),
        patch.object(final_live, "load_dotenv"),
        patch.object(final_live, "load_config", side_effect=lambda *_: copy.deepcopy(env.cfg)),
        patch.object(final_live, "Grader", return_value=env.grader),
        patch.object(final_live.subprocess, "check_output", return_value=SHA.encode()),
        patch("sys.argv", ["final_live", "--phase", "report", "--out", str(env.out)]),
    ):
        final_live.main()
    assert "INTEGRITY" in capsys.readouterr().out
    summary = (
        json.loads((env.out / "report_summary.json").read_text(encoding="utf-8"))
        if (env.out / "report_summary.json").exists()
        else {}
    )
    assert all(v.get("score_status") != "COMPLETE_STRICT" for v in summary.values())
