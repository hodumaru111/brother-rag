"""Competition MVP synthetic integration; no actual Gold/target approval or API calls."""

from __future__ import annotations

import copy
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_phase4_step1 import observation, policy

from brag.evaluate.lab.competition_exam import (
    choose,
    prepare_exam,
    validate_bank,
    verify_gold_review,
)
from brag.evaluate.lab.competition_run import execute, export_results, plan_execution
from brag.evaluate.lab.corpus import digest
from brag.evaluate.lab.policy_registry import PolicyRegistry
from brag.evaluate.self_eval_live.budget import BudgetBlocked, Ledger, guarded_httpx
from brag.evaluate.self_eval_live.transport import MockTransport, VMTransport, validate_target
from brag.models import TARGET_MODELS


class _Response:
    def __init__(self, status_code, *, json):
        self.status_code, self.value = status_code, json
        self.is_success = 200 <= status_code < 300

    def json(self):
        return self.value

    def read(self):
        return None


class _Client:
    def __init__(self, *, transport=None, **kwargs):
        self.transport = transport

    def send(self, request, *args, **kwargs):
        return self.transport(request)

    def post(self, url, *, json, **kwargs):
        parts = urlsplit(url)
        request = SimpleNamespace(
            url=SimpleNamespace(scheme=parts.scheme, host=parts.hostname, path=parts.path),
            method="POST",
            content=__import__("json").dumps(json).encode(),
        )
        return self.send(request, **kwargs)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class _AsyncClient:
    async def send(self, *args, **kwargs):
        raise AssertionError("async network forbidden")


httpx = SimpleNamespace(
    Client=_Client,
    AsyncClient=_AsyncClient,
    Response=_Response,
    MockTransport=lambda function: function,
)


def interval():
    now = datetime.now().astimezone()
    return (now - timedelta(hours=1)).isoformat(), (now + timedelta(hours=1)).isoformat()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), "utf-8")
    return path


def bank(n=3):
    model = next(iter(TARGET_MODELS))
    rows = []
    for i in range(n):
        rows.append(
            {
                "item": {
                    "qid": f"SELF-{i:03}",
                    "question": f"{model} fixture capacity {i}?",
                    "category": "spec",
                    "target_models": [model],
                    "answerable": True,
                    "gold_answer": "12 매",
                    "key_facts": ["12 매"],
                    "gold_evidence": [{"document_id": "inkjet_ko", "page": 1}],
                    "source": "team",
                },
                "difficulty": "하",
                "lab_category": "single_spec",
                "source_id": f"TEST:source-{i}",
                "source_review": "SOURCE_VERIFIED",
                "facts": [
                    {"fact_id": "fact", "text": "12 매", "support_options": [["inkjet_ko#p1"]]}
                ],
            }
        )
    return {
        "schema": "competition-bank-1",
        "scope": "SYNTHETIC_FIXTURE",
        "corpus": {
            "version": "TEST:corpus",
            "manifest_sha256": "a" * 64,
            "chunks_sha256": "b" * 64,
            "chunking_version": "TEST:chunk",
            "index_version": "TEST:index",
        },
        "items": rows,
    }


def review(b):
    a, _ = interval()
    return {
        "scope": b["scope"],
        "bank_fingerprint": digest(b),
        "materials_authorized": True,
        "hidden_materials_excluded": True,
        "reviews": [{"reviewer": "TEST:A", "role": "A", "decision": "APPROVED", "approved_at": a}],
    }


def authority():
    return {
        "scope": "SYNTHETIC_FIXTURE",
        "authorized_reviewers": {"TEST:A": "A"},
        "required_roles": ["A"],
    }


def reply(**changes):
    value = {
        "answer": "12 매",
        "status": "answered",
        "abstained": False,
        "evidence": [{"document_id": "inkjet_ko", "page": 1}],
        "cache_hit": False,
        "usage_complete": True,
        "llm_calls": [],
        "trace": None,
        "retrieval": {},
    }
    value.update(changes)
    return value


@pytest.fixture
def fixture(tmp_path):
    b = bank()
    bp = save(tmp_path / "bank.json", b)
    rp = save(tmp_path / "review.json", review(b))
    ap = save(tmp_path / "authority.json", authority())
    exam = prepare_exam(bp, rp, ap, tmp_path / "exam.json", 3, smoke=True)
    reg = PolicyRegistry(tmp_path / "registry")
    p = policy()
    reg.register(p)
    obs = save(tmp_path / "obs.json", observation(p))
    targets = []
    for label in ("A", "B"):
        targets.append(
            save(
                tmp_path / f"{label}.yaml",
                {"label": label, "kind": "MOCK", "models": ["TEST:model"]},
            )
        )
    limits = {"max_llm_calls": 10, "max_embedding_calls": 10, "max_cost_usd": 1}
    plan = plan_execution(
        tmp_path / "exam.json",
        bp,
        rp,
        ap,
        targets,
        registry=tmp_path / "registry",
        policy_id=p["policy_id"],
        policy_version=p["policy_version"],
        observation_path=obs,
        repeats=2,
        limits=limits,
        out=tmp_path / "plan.json",
    )
    start, end = interval()
    approval = {
        "approval_version": 1,
        "approval_context": "SYNTHETIC_FIXTURE",
        "approver": "TEST:A",
        "approved_at": start,
        "expires_at": end,
        "purpose": plan["binding"]["purpose"],
        "subject_fingerprint": plan["subject_fingerprint"],
        "limits": limits,
        "provider_limits_confirmed": True,
    }
    approval_path = save(tmp_path / "approval.json", approval)
    return plan, approval_path, tmp_path / "run", b, exam


def test_smoke_and_gold_approval_not_invented():
    b = bank()
    with pytest.raises(ValueError, match="unapproved"):
        verify_gold_review(b, {**review(b), "reviews": []}, authority())
    with pytest.raises(ValueError, match="mismatch"):
        verify_gold_review({**b, "scope": "SELF_EVALUATION"}, review(b), authority())
    assert len(choose(b, 3, smoke=True)[0]) == 3
    with pytest.raises(ValueError, match="shortfall:27"):
        choose(b, 30)
    with pytest.raises(ValueError, match="separate"):
        choose(b, 3)


@pytest.mark.parametrize(
    "field",
    ["question", "gold_answer", "target_models", "key_facts", "gold_evidence", "answerable"],
)
def test_gold_approval_invalidated_by_changed_item(field):
    b = bank()
    r = review(b)
    c = copy.deepcopy(b)
    if field == "question":
        c["items"][0]["item"][field] += " changed"
    elif field == "gold_answer":
        c["items"][0]["item"][field] = "13 매"
    elif field == "target_models":
        c["items"][0]["item"][field] = [list(TARGET_MODELS)[-1]]
    elif field == "key_facts":
        c["items"][0]["item"][field] = ["13 매"]
    elif field == "gold_evidence":
        c["items"][0]["item"][field][0]["page"] = 2
    else:
        c["items"][0]["item"][field] = False
    with pytest.raises(ValueError):
        verify_gold_review(c, r, authority())


@pytest.mark.parametrize("n", [30, 50, 100])
def test_full_exam_does_not_relax_shortfall(n):
    with pytest.raises(ValueError, match=f"shortfall:{n - 3}"):
        choose(bank(), n)


def test_hidden_or_unknown_scope_blocked():
    with pytest.raises(ValueError, match="forbidden"):
        validate_bank({**bank(), "scope": "OFFICIAL_HIDDEN"})


def test_ab_independent_rounds_save_grade_export(fixture, tmp_path):
    plan, a, out, _, _ = fixture
    transports = {x["label"]: MockTransport([reply() for _ in range(6)]) for x in plan["targets"]}
    result = execute(
        plan, a, out, transport_factory=lambda t: transports[t["label"]], emit=lambda x: None
    )
    assert result["state"] == "COMPLETED" and result["completed"] == 12
    assert result["budget"]["requests"] == 0
    assert sum(len(t.calls) for t in transports.values()) == 12
    report = export_results(plan, out, tmp_path / "export")
    assert report["completed"] == 12 and report["not_run"] == 0
    assert report["official_score"] is None
    assert all(x["answer_proxy"] == 1 for x in report["groups"].values())
    records = [
        json.loads(x) for x in (tmp_path / "export/records.jsonl").read_text("utf-8").splitlines()
    ]
    assert all(x["score"]["semantic_correctness"] == "HUMAN_REVIEW_REQUIRED" for x in records)
    assert all(x["score"]["causal_trace"] == "NOT_OBSERVED" for x in records)
    assert all("run_record" in x for x in records)
    with pytest.raises(FileExistsError):
        export_results(plan, out, tmp_path / "export")


def test_stop_resume_skips_completed_results(fixture):
    plan, a, out, _, _ = fixture

    def factory(t):
        return MockTransport([reply() for _ in range(6)])

    first = execute(plan, a, out, transport_factory=factory, stop_after=3, emit=lambda x: None)
    assert first["state"] == "STOPPED" and first["completed"] == 3
    calls = []

    class Recording(MockTransport):
        def answer(self, q, c):
            calls.append(c["item_key"])
            return super().answer(q, c)

    result = execute(
        plan,
        a,
        out,
        resume=True,
        transport_factory=lambda t: Recording([reply() for _ in range(6)]),
        emit=lambda x: None,
    )
    assert result["completed"] == 12 and len(calls) == 9
    assert not any(x.startswith("0:A:") for x in calls)


def test_keyboard_interrupt_inflight_not_retried(fixture):
    plan, a, out, _, _ = fixture
    with pytest.raises(KeyboardInterrupt):
        execute(
            plan,
            a,
            out,
            transport_factory=lambda t: MockTransport([KeyboardInterrupt()]),
            emit=lambda x: None,
        )
    with pytest.raises(ValueError, match="inflight"):
        execute(
            plan,
            a,
            out,
            resume=True,
            transport_factory=lambda t: MockTransport([]),
            emit=lambda x: None,
        )


def test_timeout_remains_in_denominator(fixture, tmp_path):
    plan, a, out, _, _ = fixture
    result = execute(
        plan,
        a,
        out,
        transport_factory=lambda t: MockTransport([TimeoutError()]),
        emit=lambda x: None,
    )
    assert result["state"] == "STOPPED_REVIEW_REQUIRED"
    report = export_results(plan, out, tmp_path / "export")
    assert report["completed"] == 1 and report["not_run"] == 11
    assert report["groups"]["A:round0"]["failures"] == 1
    assert report["groups"]["A:round0"]["answer_proxy"] == 0


def test_completed_answer_cache_rejected(fixture):
    plan, a, out, _, _ = fixture
    result = execute(
        plan,
        a,
        out,
        transport_factory=lambda t: MockTransport([reply(cache_hit=True)]),
        emit=lambda x: None,
    )
    assert result["state"] == "STOPPED_REVIEW_REQUIRED"


def test_changed_input_blocks_before_run(fixture):
    plan, a, out, _, _ = fixture
    Path(plan["bank_path"]).write_text("{}", "utf-8")
    with pytest.raises(ValueError, match="input_changed"):
        execute(plan, a, out, transport_factory=lambda t: MockTransport([]), emit=lambda x: None)
    assert not out.exists()


def price():
    return {
        "TEST:model": {
            "verified": True,
            "max_input_tokens": 10000,
            "max_output_tokens": 100,
            "input_usd_per_million": 1,
            "output_usd_per_million": 2,
        }
    }


def ledger(tmp_path, **limits):
    caps = {"max_llm_calls": 2, "max_embedding_calls": 2, "max_cost_usd": 1}
    caps.update(limits)
    return Ledger(tmp_path / "budget.sqlite", {"subject": "fixture", "limits": caps}, lambda: None)


def test_request_guard_real_boundary_and_retries_counted(tmp_path):
    led = ledger(tmp_path, max_llm_calls=1)
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with guarded_httpx(led, price(), "q"):
            kwargs = {
                "model": "TEST:model",
                "messages": [{"role": "user", "content": "hello"}],
                "max_completion_tokens": 10,
            }
            assert (
                client.post("https://api.openai.com/v1/chat/completions", json=kwargs).status_code
                == 200
            )
            with pytest.raises(BudgetBlocked, match="call_budget"):
                client.post("https://api.openai.com/v1/chat/completions", json=kwargs)
    assert len(seen) == 1 and led.snapshot()["llm_calls"] == 1
    led.close()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(429, json={"error": "rate_limited"}),
        httpx.Response(200, json={"usage": None}),
        httpx.Response(200, json={"usage": {"prompt_tokens": None, "completion_tokens": 1}}),
    ],
)
def test_unknown_usage_reservation_survives_restart(tmp_path, response):
    led = ledger(tmp_path)
    contract = led.contract
    with httpx.Client(transport=httpx.MockTransport(lambda req: response)) as client:
        with guarded_httpx(led, price(), "q"):
            with pytest.raises(BudgetBlocked):
                client.post(
                    "https://api.openai.com/v1/chat/completions",
                    json={"model": "TEST:model", "messages": [], "max_tokens": 10},
                )
    assert led.snapshot()["uncertain_requests"] == 1
    assert float(led.snapshot()["unconfirmed_reserved_usd"]) > 0
    led.close()
    restored = Ledger(tmp_path / "budget.sqlite", contract, lambda: None)
    with pytest.raises(BudgetBlocked, match="reconciliation"):
        restored.reserve("q2", "llm", "TEST:model", 0, llm=1)
    restored.close()


def test_cost_limit_reserves_before_request(tmp_path):
    led = ledger(tmp_path, max_cost_usd=0)
    called = []
    with httpx.Client(transport=httpx.MockTransport(lambda req: called.append(req))) as client:
        with guarded_httpx(led, price(), "q"):
            with pytest.raises(BudgetBlocked, match="cost_budget"):
                client.post(
                    "https://api.openai.com/v1/chat/completions",
                    json={"model": "TEST:model", "messages": [], "max_tokens": 10},
                )
    assert not called and led.snapshot()["requests"] == 0
    led.close()


def test_embedding_and_llm_use_same_ledger(tmp_path):
    led = ledger(tmp_path, max_embedding_calls=1)
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"usage": {"prompt_tokens": 7}})
        )
    ) as client:
        with guarded_httpx(led, price(), "q"):
            client.post(
                "https://api.openai.com/v1/embeddings",
                json={"model": "TEST:model", "input": ["hello"]},
            )
    assert led.snapshot()["embedding_calls"] == 1 and led.snapshot()["llm_calls"] == 0
    led.close()


def test_vm_standard_endpoint_capability_is_not_assumed():
    start, end = interval()
    t = {
        "kind": "VM",
        "self_evaluation_approved": True,
        "official_evaluation_inactive": True,
        "checked_at": start,
        "valid_until": end,
        "prices": price(),
        "models": ["TEST:model"],
        "timeout_s": 1,
        "endpoint": "https://self-eval.example/agent/invoke",
    }
    with pytest.raises(ValueError, match="unverified"):
        validate_target(t)


def test_vm_missing_usage_holds_full_bound_no_retry(tmp_path):
    led = ledger(tmp_path)
    contract = led.contract
    led.close()
    t = {
        "endpoint": "https://self-eval.example/agent/invoke",
        "timeout_s": 1,
        "deployment_sha": "test",
        "per_request_bounds": {"max_llm_calls": 1, "max_embedding_calls": 1, "max_cost_usd": 0.1},
        "auth_scheme": "none",
    }
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(
            200, json={"answer": "answer", "abstained": False, "evidence": [], "usage": {}}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        vm = VMTransport(t, client)
        ctx = {
            "ledger": str(tmp_path / "budget.sqlite"),
            "budget_contract": contract,
            "approval_check": lambda: None,
            "item_key": "q",
            "request_id": "self-mvp-test",
        }
        with pytest.raises(BudgetBlocked, match="usage_missing"):
            vm.answer("own fixture question", ctx)
    assert seen == [{"question": "own fixture question", "request_id": "self-mvp-test"}]
    led = Ledger(tmp_path / "budget.sqlite", contract, lambda: None)
    assert led.snapshot()["uncertain_requests"] == 1
    led.close()


def test_cli_help_and_candidates_no_approval(tmp_path, capsys):
    from brag.evaluate.lab.cli import main

    with pytest.raises(SystemExit) as e:
        main(["competition-run", "--help"])
    assert e.value.code == 0
    assert "--approve-paid" in capsys.readouterr().out
    p = save(tmp_path / "bank.json", bank())
    assert main(["competition-candidates", "--bank", str(p)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["approved_count"] == 0


@pytest.fixture(autouse=True)
def fake_sdk_httpx_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "httpx", httpx)


@pytest.mark.parametrize("n", [30, 50, 100])
@pytest.mark.parametrize("difficulty", ["상", "중", "하"])
def test_existing_profile_success_for_sizes_and_difficulty(tmp_path, n, difficulty):
    from test_lab_exam_profiles import CONFIG

    cfg = copy.deepcopy(CONFIG)
    for profile in cfg["profiles"]:
        profile["category_weights"] = [100, 0, 0, 0, 0, 0, 0, 0]
    path = save(tmp_path / "profiles.yaml", cfg)
    b = bank(n)
    for row in b["items"]:
        row["difficulty"] = difficulty
    selected, info = choose(b, n, profiles=path, difficulty=difficulty)
    assert len(selected) == n and info["requested"] == n


def test_gold_author_cannot_self_approve():
    b = bank()
    b["scope"] = "SELF_EVALUATION"
    for row in b["items"]:
        row["item"]["author"] = "actual-author"
    r = review(b)
    r["reviews"][0]["reviewer"] = "actual-author"
    a = {
        "scope": "SELF_EVALUATION",
        "authorized_reviewers": {"actual-author": "A"},
        "required_roles": ["A"],
    }
    with pytest.raises(ValueError, match="independent"):
        verify_gold_review(b, r, a)


def test_answer_refusal_and_and_or_are_separate():
    from brag.evaluate.lab.competition_grade import score

    row = bank()["items"][0]

    def grade(row, response):
        return score(row, response, run_id="fixture", round_index=0, scope="SYNTHETIC_FIXTURE")

    assert grade(row, reply(abstained=True, status="insufficient_evidence"))["false_refusal"]
    partial = copy.deepcopy(row)
    partial["item"]["key_facts"].append("다른 조건")
    partial["facts"].append(
        {"fact_id": "second", "text": "다른 조건", "support_options": [["inkjet_ko#p2"]]}
    )
    result = grade(partial, reply())
    assert result["answer_proxy"] == 0.5 and result["fact_page_coverage_proxy"] == 0.5
    alternative = copy.deepcopy(row)
    alternative["facts"][0]["support_options"].append(["inkjet_ko#p2"])
    result = grade(alternative, reply(evidence=[{"document_id": "inkjet_ko", "page": 2}]))
    assert result["strict_gold_evidence"] is False and result["fact_page_coverage_proxy"] == 1
    refusal = copy.deepcopy(row)
    refusal["item"].update(
        answerable=False, key_facts=[], gold_evidence=[], gold_answer=None, category="no_evidence"
    )
    refusal["facts"] = []
    assert grade(refusal, reply(abstained=True, status="insufficient_evidence"))["correct_refusal"]


def test_local_transport_sends_only_question_and_runtime_metadata(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from brag.evaluate.self_eval_live.transport import LocalTransport

    seen = []
    response = {
        "result": {"answer": "response", "status": "answered", "cache_hit": False, "llm_calls": []},
        "abstained": False,
        "evidence": [],
        "usage_complete": True,
    }

    def run(*args, **kwargs):
        seen.append(json.loads(kwargs["input"]))
        return SimpleNamespace(returncode=0, stdout=json.dumps(response))

    monkeypatch.setattr("brag.evaluate.self_eval_live.transport.subprocess.run", run)
    local = LocalTransport({"python": "python", "repo": str(tmp_path), "timeout_s": 1})
    local.answer("public question only", {"item_key": "q", "approval_check": lambda: None})
    assert seen[0]["question"] == "public question only"
    assert not any(
        x in seen[0]
        for x in ["gold", "key_facts", "answerable", "previous_answer", "approval_check"]
    )


def test_vm_complete_usage_settled_with_shared_limits(tmp_path):
    led = ledger(tmp_path)
    contract = led.contract
    led.close()
    t = {
        "endpoint": "https://self-eval.example/agent/invoke",
        "timeout_s": 1,
        "deployment_sha": "test",
        "config_fingerprint": "cfg",
        "prices": price(),
        "per_request_bounds": {"max_llm_calls": 1, "max_embedding_calls": 1, "max_cost_usd": 0.1},
        "auth_scheme": "none",
    }
    audit = {
        "complete": True,
        "deployment_sha": "test",
        "config_fingerprint": "cfg",
        "calls": [
            {
                "kind": "llm",
                "requests": 1,
                "model": "TEST:model",
                "input_tokens": 10,
                "output_tokens": 2,
            }
        ],
    }
    with httpx.Client(
        transport=lambda req: httpx.Response(
            200,
            json={
                "answer": "answer",
                "abstained": False,
                "evidence": [],
                "usage": {"cache_hit": False},
                "self_eval_usage": audit,
            },
        )
    ) as client:
        result = VMTransport(t, client).answer(
            "own question",
            {
                "ledger": str(tmp_path / "budget.sqlite"),
                "budget_contract": contract,
                "approval_check": lambda: None,
                "item_key": "q",
                "request_id": "self-mvp-test",
            },
        )
    assert result["usage_complete"]
    led = Ledger(tmp_path / "budget.sqlite", contract, lambda: None)
    assert led.snapshot()["uncertain_requests"] == 0 and led.snapshot()["llm_calls"] == 1
    assert led.snapshot()["embedding_calls"] == 0
    led.close()


def test_approval_expiry_checked_before_every_request(tmp_path):
    def expired():
        raise BudgetBlocked("approval_expired")

    led = Ledger(
        tmp_path / "budget.sqlite",
        {"limits": {"max_llm_calls": 1, "max_embedding_calls": 1, "max_cost_usd": 1}},
        expired,
    )
    with pytest.raises(BudgetBlocked, match="expired"):
        led.reserve("q", "llm", "TEST:model", 0.1, llm=1)
    assert led.snapshot()["requests"] == 0
    led.close()


def test_unknown_price_and_unapproved_endpoint_block_before_send(tmp_path):
    from brag.evaluate.self_eval_live.budget import validate_prices

    with pytest.raises(BudgetBlocked, match="unverified"):
        validate_prices({"model": {"verified": False}})
    led = ledger(tmp_path)
    seen = []
    with httpx.Client(transport=lambda req: seen.append(req)) as client:
        with guarded_httpx(led, price(), "q"):
            with pytest.raises(BudgetBlocked, match="unapproved"):
                client.post("https://other.example/v1/chat/completions", json={})
    assert not seen and not led.snapshot()["requests"]
    led.close()


def test_changed_target_cannot_keep_old_approval_subject(fixture):
    from brag.evaluate.lab.competition_run import verify_plan

    plan, _, _, _, _ = fixture
    plan = copy.deepcopy(plan)
    plan["targets"][0]["models"] = ["OTHER:model"]
    plan["fingerprint"] = digest({k: v for k, v in plan.items() if k != "fingerprint"})
    with pytest.raises(ValueError, match="subject_internal"):
        verify_plan(plan)


def test_paid_flag_is_required_before_any_real_execution(fixture, monkeypatch):
    import brag.evaluate.lab.competition_run as runner

    plan, a, out, _, _ = fixture
    plan = {**plan, "scope": "SELF_EVALUATION"}
    monkeypatch.setattr(runner, "verify_plan", lambda p: p)
    with pytest.raises(ValueError, match="explicit_paid"):
        execute(plan, a, out)
    assert not out.exists()


def test_cached_observed_answer_is_preserved(fixture, tmp_path):
    plan, a, out, _, _ = fixture
    execute(
        plan,
        a,
        out,
        transport_factory=lambda t: MockTransport([reply(cache_hit=True)]),
        emit=lambda x: None,
    )
    export_results(plan, out, tmp_path / "export")
    row = json.loads((tmp_path / "export/records.jsonl").read_text("utf-8").splitlines()[0])
    assert row["response"]["answer"] == reply()["answer"] and row["response"]["cache_hit"] is True
    assert row["score"]["failed"]


def test_priority_reuses_existing_engine(fixture, tmp_path):
    plan, a, out, _, _ = fixture
    execute(
        plan,
        a,
        out,
        transport_factory=lambda t: MockTransport([TimeoutError()]),
        emit=lambda x: None,
    )
    from dataclasses import asdict

    from test_lab_phase3_step3 import priority_policy

    policy_path = save(tmp_path / "priority.yaml", asdict(priority_policy()))
    export_results(plan, out, tmp_path / "export", priority_policy=policy_path)
    assert (tmp_path / "export/owner_handoffs.json").is_file()


def test_full_cli_workflow_is_copyable(fixture, tmp_path, monkeypatch, capsys):
    from brag.evaluate.lab.cli import main

    plan, a, out, _, _ = fixture
    root = tmp_path / "cli-repo"
    (root / ".git").mkdir(parents=True)
    cache = root / ".cache/evaluation-lab"
    cache.mkdir(parents=True)
    monkeypatch.chdir(root)
    plan_path = tmp_path / "plan.json"
    replies = save(tmp_path / "replies.json", {k: [reply() for _ in range(6)] for k in ["A", "B"]})
    preflight_path = cache / "preflight.json"
    assert (
        main(
            [
                "competition-preflight",
                "--plan",
                str(plan_path),
                "--approval",
                str(a),
                "--out",
                str(preflight_path),
            ]
        )
        == 0
    )
    run = cache / "run"
    args = [
        "competition-run",
        "--plan",
        str(plan_path),
        "--approval",
        str(a),
        "--out",
        str(run),
        "--mock-replies",
        str(replies),
    ]
    assert main(args) == 0
    assert (
        main(
            [
                "competition-report",
                "--plan",
                str(plan_path),
                "--run",
                str(run),
                "--out",
                str(cache / "export"),
            ]
        )
        == 0
    )
    assert main(["competition-stop", "--run", str(run)]) == 0
    assert main([*args, "--resume", "--clear-stop"]) == 0
    assert main(args) == 2
    assert "TEST:unit-secret-never-print" not in capsys.readouterr().out


def test_local_citation_conversion_reuses_target_api_page_start():
    from test_api import STORE, _answered, _cfg

    from brag.evaluate.self_eval_live.worker import adapt_result

    lookup = dict(STORE)
    cid = "laser_ko:p0622:0001"
    lookup[cid] = lookup[cid].model_copy(update={"page_end": 623})
    response = adapt_result(_answered(), _cfg()["api"], lookup.get)
    assert any(x["page"] == 622 for x in response["evidence"])
    assert not any(x["page"] == 623 for x in response["evidence"])
    assert lookup[cid].text not in json.dumps(response, ensure_ascii=False)
    assert response["dropped_citations"] >= 1


def test_live_guard_source_is_part_of_approval_fingerprint(fixture, monkeypatch):
    import brag.evaluate.lab.competition_run as runner

    plan, _, _, _, _ = fixture
    real_sha = runner.file_sha

    def changed(path):
        return "0" * 64 if Path(path).name == "budget.py" else real_sha(path)

    monkeypatch.setattr(runner, "file_sha", changed)
    with pytest.raises(ValueError, match="execution_code_changed"):
        runner.verify_plan(plan)
