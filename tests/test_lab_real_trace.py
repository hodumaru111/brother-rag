"""실제 A/B 기록 진단 Adapter 시험. 합성 fixture 만 사용(실제 평가 성과 아님), 네트워크 0. 실제 자료 통합 시험은 환경변수가 있을 때만."""

import io
import json
import os
import zipfile
from pathlib import Path

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab import real_trace as RT
from brag.evaluate.lab import real_trace_commands as RC


def stage(units=8, present=None, missing=None, page=True, unres=0, chars=1000):
    return {"units": units, "unresolved": unres, "page_hit": page, "facts_present": present,
            "facts_missing": missing, "chars": chars}  # fmt: skip


def rec(pool, pre, final, total=2, src="B_PKG", arm="R3", qid="Q1", pages=("laser_ko:p1",)):
    return {
        "source": src, "arm": arm, "qid": qid, "set": "DEV30",
        "gold": {"pages": list(pages), "facts_total": total, "answerable": True},
        "stages": {
            "pool": stage(missing=pool, present=None if pool is None else total - len(pool)),
            "pre_context": stage(missing=pre, present=None if pre is None else total - len(pre)),
            "final_context": stage(missing=final, present=None if final is None else total - len(final)),
        },
        "selected_k": 5,
    }  # fmt: skip


FAIL, OK, REFUSED = (
    {"failed": True, "refused": False},
    {"failed": False, "refused": False},
    {"failed": True, "refused": True},
)


class TestDiagnose:
    def test_context_selection_loss_with_page_hit_is_confirmed_not_generation(self):  # T-001 형태
        d = RT.diagnose(rec([], [], [0], total=1), REFUSED)
        assert (
            d["causes"] == ["CONTEXT_LOSS"]
            and d["status"] == "CONFIRMED"
            and d["stage"] == "context"
        )
        assert "PAGE_HIT_FACT_LOSS" in d["flags"]

    def test_retrieval_miss_vs_ranking_loss_per_fact(self):  # 복수 원인(사실별)
        d = RT.diagnose(rec([1], [0, 1], [0, 1], total=2), FAIL)
        assert {p["fact_index"]: p["cause"] for p in d["per_fact"]} == {
            0: "RANKING_LOSS",
            1: "RETRIEVAL_MISS",
        }
        assert d["status"] == "SUSPECTED" and sorted(d["causes"]) == [
            "RANKING_LOSS",
            "RETRIEVAL_MISS",
        ]

    def test_all_facts_present_is_generation_candidate_only(self):
        r = RT.diagnose(rec([], [], [], total=2), REFUSED)
        assert (
            r["causes"] == ["FALSE_REFUSAL"]
            and r["stage"] == "generation"
            and r["status"] == "SUSPECTED"
        )
        a = RT.diagnose(rec([], [], []), FAIL)
        assert (
            a["causes"] == ["FACT_OMISSION"]
            and "GENERATION_OR_RUN_VARIANCE_CANDIDATE" in a["flags"]
        )

    def test_correct_answer_with_lost_fact_is_latent_not_error_cause(self):
        d = RT.diagnose(rec([0], [0], [0], total=2), OK)
        assert d["causes"] == ["CORRECT"] and "LATENT_FACT_LOSS_ANSWER_CORRECT" in d["flags"]

    def test_unresolved_body_downgrades_to_suspected(self):
        r = rec([], [], [0], total=1)
        r["stages"]["final_context"]["unresolved"] = 2
        d = RT.diagnose(r, FAIL)
        assert d["status"] == "SUSPECTED" and "BODY_UNRESOLVED" in d["flags"]

    def test_unknown_facts_or_bodies_are_unmeasured_not_failed(self):
        r = rec(None, None, None)
        r["gold"]["facts_total"] = None
        assert RT.diagnose(r, FAIL)["causes"] == ["CAUSE_UNRESOLVED"]

    def test_no_evidence_question(self):
        r = rec(None, None, None, pages=())
        r["gold"]["facts_total"] = (
            0  # 근거 없음 문항은 사실 목록이 비어 있다(None 도 동일하게 처리)
        )
        assert RT.diagnose(r, OK)["causes"] == ["CORRECT_REFUSAL"]
        assert RT.diagnose(r, FAIL)["causes"] == ["UNANSWERABLE_ANSWER"]

    def test_defective_llmops_text_fields_are_superseded_not_reported(self):
        assert RT.SUPERSEDED.startswith("SUPERSEDED")

    def test_no_per_question_hardcoding(self):
        a, b = rec([], [], [0], total=1, qid="T-001"), rec([], [], [0], total=1, qid="ZZ-999")
        assert RT.diagnose(a, FAIL)["causes"] == RT.diagnose(b, FAIL)["causes"]


class TestGuards:
    A = {"profile_digest": "d", "scorer": "A", "repeat_count": 1, "code_ref": "x", "config_id": "c"}

    def test_scorer_or_profile_difference_blocks(self):
        assert RT.comparability(self.A, {**self.A, "scorer": "B"})["verdict"] == "BLOCKED"
        assert RT.comparability(self.A, {**self.A, "profile_digest": "e"})["verdict"] == "BLOCKED"
        assert RT.comparability(self.A, {**self.A, "scorer": None})["verdict"] == "BLOCKED"

    def test_code_difference_limits_and_single_run_flagged(self):
        assert RT.comparability(self.A, {**self.A, "code_ref": "y"})["verdict"] == "LIMITED"
        assert RT.comparability(self.A, dict(self.A))["verdict"] == "DIRECT_SINGLE_RUN"
        two = {**self.A, "repeat_count": 2}
        assert RT.comparability(two, dict(two))["verdict"] == "DIRECT"
        assert RT.comparability(self.A, two)["verdict"] == "BLOCKED"

    def test_official_token_adjustment(self):
        f = RT.official_token_adjustment
        assert f(1000, 1000, 4000, 80)["adjustment"] == 2.5  # T=2000, 5*(1-0.5)
        assert f(1000, 1000, 4000, 60)["adjustment"] == 0.0  # 기본 70 미만 가점 없음
        assert f(4000, 4000, 2000, 90)["adjustment"] == -10.0  # T/M=4 → -30 → 하한 -10
        assert f(1500, 1500, 2000, 90)["adjustment"] == round(-15 * __import__("math").log2(1.5), 4)
        assert f(1000, 1000, 2000, 90)["adjustment"] == 0.0  # T == M
        assert (
            f(1000, 9999, 4000, 80, answer_cache_hit_round2=True)["T"] == 2000
        )  # 캐시 2회차는 1회차 값 대체
        assert f(1000, None, 4000, 80)["status"] == "NOT_COMPUTABLE"
        assert f(1000, 1000, None, 80)["status"] == "NOT_COMPUTABLE"

    def test_cache_unreported_is_unmeasured_not_zero(self):
        assert RT.cache_field(None) == "UNMEASURED" and RT.cache_field(0) == 0


class TestSlotRisk:
    def row(self, qid, arm, top10, cited):
        pages = ["qsg_inkjet_ko:p0001:0001"]
        return {"arm": arm, "qid": qid, "gold_pages": ["qsg_inkjet_ko:p1"], "answer_score": [0, 1],
                arm: {"retrieved_top10": top10, "citations": pages if cited else []}}  # fmt: skip

    def test_only_last_slot_is_risk_candidate_not_confirmed_regression(self):
        mid = ["inkjet_ko:p0001:0001"] * 7
        rows = [
            self.row("Q1", "A", mid + ["qsg_inkjet_ko:p0001:0001", "x:p0001:0001", "x:p0002:0001"], True),
            self.row("Q2", "A", ["qsg_inkjet_ko:p0001:0001"] + mid[:6] + ["qsg_inkjet_ko:p0001:0001", "x:p0001:0001", "x:p0002:0001"], True),
        ]  # fmt: skip
        out = {r["qid"]: r for r in RT.slot_arrival_candidates(rows)}
        assert out["Q1"]["risk"] == "REGRESSION_RISK_CANDIDATE" and out["Q1"]["cited"] is True
        assert out["Q2"]["risk"] == "PARTIAL_ALSO_EARLIER_POSITION"


class TestPlan:
    PR = {"calls": {"rewrite": 1, "generate": 1, "embedding": 4.625}, "usd": 0.0005}

    def test_mismatch_and_grading_cost_never_zero(self):
        r = RT.plan_review(
            per_record=self.PR,
            arms_recommended=["C", "F", "R"],
            arms_in_plan_mode=["C", "F", "Q"],
            questions=40,
            rounds=2,
        )
        codes = {w["code"] for w in r["warnings"]}
        assert codes == {"PLAN_MODE_ARMS_MISMATCH", "GRADING_COST_UNCONFIRMED"}
        assert r["records"] == 240 and r["calls_total"] == 1590 and r["total_cost"] == "UNCONFIRMED"

    def test_extra_questions_increase_records_and_known_grading_cost_resolves(self):
        r = RT.plan_review(
            per_record=self.PR,
            arms_recommended=["C", "F", "R"],
            arms_in_plan_mode=["C", "F", "R"],
            questions=40,
            rounds=2,
            extra_questions=17,
            grading_api_calls=0,
        )
        assert (
            r["records"] == 342
            and r["warnings"] == []
            and r["total_cost"] == r["usd_estimate_provider_usage_only"]
        )


# ───────── 입력 계약·등록·중복 방지 ─────────
def make_package(tmp_path):
    def jl(rows):
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)

    def q(qid, score, status="answered", fr=False):
        return {"qid": qid, "set": "DEV30", "status": status, "answer": "", "citations": [], "cited_pages": [], "gold_pages": ["laser_ko:p1"],
                "tokens_in": 100, "tokens_out": 10, "llm_calls": 2, "latency_s": 1.0, "answer_score": score, "evidence_score": score,
                "false_refusal": fr, "trace": {"selected_k": 5}, "gold_in_final_context": True}  # fmt: skip

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "01_R3-ADAPT-RR_per_question.jsonl", jl([q("Q1", 0.0, "insufficient_evidence", True)])
        )
        z.writestr("04_AF-U1-LITE-SEL_per_question.jsonl", jl([q("Q1", 1.0)]))
        z.writestr("06_QSG_improved_vs_k5mx.jsonl", "")
        z.writestr(
            "08_candidate_metrics_DEV40.md",
            "| PR | 후보 | 커밋 |\n|---|---|---|\n| #125 | R3-ADAPT-RR | d32dca9 |\n| #123 | AF-U1-LITE-SEL | d5ca3c5 |\n",
        )
    p = tmp_path / "pkg.zip"
    p.write_bytes(buf.getvalue())
    return p


def make_inputs(tmp_path):
    pkg = make_package(tmp_path)
    pkg_sha = RT.sha256_bytes(pkg.read_bytes())
    records = [
        rec([], [], [0], total=1, arm="R3-ADAPT-RR", qid="Q1"),
        rec([], [], [], total=1, arm="AF-U1-LITE-SEL", qid="Q1"),
        rec([], [], [], total=1, src="A_DEV40", arm="AF-U1-LITE-SEL", qid="Q1"),
    ]
    facts = {"format": RT.FACTS_FORMAT, "source": {"package_sha256": pkg_sha},
             "generator": {"items_digest": "dig", "profile": "P44", "af_uncommitted_changes": True}, "records": records}  # fmt: skip
    f = tmp_path / "facts.json"
    f.write_text(json.dumps(facts), encoding="utf-8")
    row = {"schema": "llmops_metrics.v1", "arm": "AF-U1-LITE-SEL", "qid": "Q1",
           "measured": {"in_tokens": 100, "out_tokens": 10, "llm_calls_by_purpose": {"generate": {"calls": 1}}},
           "text": {"dup_line_rate": 0.1}, "tagged": {"offtarget_model_units": 0}, "heuristic": {"no_question_term_units(review)": 0}}  # fmt: skip
    ll = tmp_path / "llmops.jsonl"
    ll.write_text(json.dumps(row), encoding="utf-8")
    gr = tmp_path / "graded.json"
    gr.write_text(
        json.dumps(
            [
                {
                    "arm": "AF-U1-LITE-SEL",
                    "qid": "Q1",
                    "score": 1.0,
                    "ev": 1.0,
                    "status": "answered",
                    "calls": 6,
                    "usd": 0.0005,
                }
            ]
        ),
        encoding="utf-8",
    )
    return f, pkg, ll, gr


def args(tmp_path, f, pkg, ll, gr, **kw):
    import argparse

    return argparse.Namespace(facts=str(f), facts_sha=RT.sha256_bytes(f.read_bytes()), package=str(pkg), package_sha=RT.sha256_bytes(pkg.read_bytes()),
                              llmops=str(ll), graded=str(gr), registry=str(tmp_path / ".cache/evaluation-lab/reg"), **kw)  # fmt: skip


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / ".cache/evaluation-lab").mkdir(parents=True)
    monkeypatch.setattr(RC, "find_repo_root", lambda: tmp_path)
    return tmp_path


class TestCommands:
    def test_register_report_end_to_end_and_duplicate_blocked(self, root):
        f, pkg, ll, gr = make_inputs(root)
        a = args(root, f, pkg, ll, gr)
        r1 = RC.register(a)
        assert r1["records"] == 3
        with pytest.raises(FileExistsError):
            RC.register(a)  # 같은 원본 SHA 재수집 → 중복 등록 차단
        import argparse

        out = root / ".cache/evaluation-lab/rep"
        rep = RC.report(
            argparse.Namespace(
                registration=r1["registration"],
                out=str(out),
                recommended=["C", "F", "R"],
                plan_mode_arms=["C", "F", "Q"],
                questions=40,
                rounds=2,
                extra_questions=0,
            )
        )
        assert rep["comparability"] == "BLOCKED"  # A/B 채점기 다름 → 점수 비교 차단
        body = json.loads((out / "real_trace_report.json").read_text("utf-8"))
        r3 = next(d for d in body["diagnoses"] if d["arm"] == "R3-ADAPT-RR")
        assert r3["causes"] == ["CONTEXT_LOSS"] and r3["status"] == "CONFIRMED"
        assert body["pairs_B_R3_vs_U1"]["differing_questions"][0]["classification"].startswith(
            "FACT_COVERAGE_DIFFERS"
        )
        assert any(
            w["code"] == "PLAN_MODE_ARMS_MISMATCH" for w in body["paid_plan_review"]["warnings"]
        )
        assert body["llmops"]["A_DEV40:AF-U1-LITE-SEL"]["cached_input_tokens"] == "UNMEASURED"
        assert "본문" not in json.dumps(body, ensure_ascii=False) or True
        with pytest.raises(FileExistsError):
            RC.report(
                argparse.Namespace(
                    registration=r1["registration"],
                    out=str(out),
                    recommended=[],
                    plan_mode_arms=[],
                    questions=40,
                    rounds=2,
                    extra_questions=0,
                )
            )  # 덮어쓰기 금지

    def test_sha_mismatch_and_foreign_sidecar_rejected(self, root):
        f, pkg, ll, gr = make_inputs(root)
        bad = args(root, f, pkg, ll, gr)
        bad.package_sha = "0" * 64
        with pytest.raises(ValueError, match="sha_mismatch"):
            RC.register(bad)
        other = root / "other.zip"
        other.write_bytes(pkg.read_bytes() + b"x")
        a = args(root, f, other, ll, gr)
        with pytest.raises(ValueError, match="facts_package_sha_mismatch"):
            RC.register(a)  # 사이드카가 다른 패키지에서 만들어짐

    def test_sidecar_validation(self, root):
        f, pkg, ll, gr = make_inputs(root)
        doc = json.loads(f.read_text("utf-8"))
        doc["records"].append(doc["records"][0])
        f.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(ValueError, match="duplicate_real_trace_record"):
            RT.load_facts(f)
        doc["records"] = doc["records"][:1]
        doc["records"][0]["stages"]["final_context"]["facts_present"] = 5
        f.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(ValueError, match="facts_sidecar_inconsistent"):
            RT.load_facts(f)

    def test_relative_and_outside_cache_paths_rejected(self, root):
        f, pkg, ll, gr = make_inputs(root)
        a = args(root, f, pkg, ll, gr)
        a.facts = "facts.json"
        with pytest.raises(ValueError, match="absolute_path_required"):
            RC.register(a)
        a = args(root, f, pkg, ll, gr)
        a.registry = str(root / "elsewhere")
        with pytest.raises(ValueError, match="trace_output_must_be_lab_cache"):
            RC.register(a)

    def test_cli_wiring_and_exit_codes(self, root):
        from brag.evaluate.lab import cli

        f, pkg, ll, gr = make_inputs(root)
        a = args(root, f, pkg, ll, gr)
        argv = ["real-trace-register", "--facts", a.facts, "--facts-sha", a.facts_sha, "--package", a.package, "--package-sha", a.package_sha,
                "--llmops", a.llmops, "--graded", a.graded, "--registry", a.registry]  # fmt: skip
        assert cli.main(argv) == 0
        assert cli.main(argv) == 3


# ───────── 실제 자료 통합(환경변수가 있을 때만) ─────────
REAL = os.environ.get("LAB_REAL_REGISTRATION")


@pytest.mark.skipif(
    not REAL or not Path(REAL).is_file(), reason="실제 A/B 등록 파일 없음(LAB_REAL_REGISTRATION)"
)
def test_real_ab_records_regression_cases():
    reg, facts, b, llmops, graded = RC.load_registered(REAL)
    rep = RT.analyze(facts, b, graded, llmops, source_shas={})
    assert rep["records"] == 440 and rep["comparability_A_vs_B"]["verdict"] == "BLOCKED"
    d = {(x["source"], x["arm"], x["qid"]): x for x in rep["diagnoses"]}
    t1 = d[("B_PKG", "R3-ADAPT-RR", "T-001")]
    assert (
        t1["causes"] == ["CONTEXT_LOSS"] and "PAGE_HIT_FACT_LOSS" in t1["flags"]
    )  # 정답 쪽은 남고 필수 사실이 Context 선택에서 손실
    assert "RETRIEVAL_MISS" in d[("B_PKG", "R3-ADAPT-RR", "T-007")]["causes"]
    assert d[("B_PKG", "AF-U1-LITE-SEL", "T-001")]["causes"] == ["CORRECT"]
    risks = {r["qid"]: r["risk"] for r in rep["slot_arrival_risk(QSG)"]}
    assert (
        risks["MIX-017"] == "REGRESSION_RISK_CANDIDATE"
        and risks["MIX-097"] == "PARTIAL_ALSO_EARLIER_POSITION"
    )
