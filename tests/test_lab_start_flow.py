"""Start-button flow with the REAL plan / approval / preflight logic; only the final process launch is replaced. No paid API call.

Integration tests need the local XRR20K5MX assets (skipped elsewhere).
"""

import json
import shutil
import sys
import uuid
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "competition_mvp" / "ui"))
import discover as D  # noqa: E402
import flow as F  # noqa: E402
import lab_ui as L  # noqa: E402

BANKS = ROOT / "scripts" / "competition_mvp" / "banks"
SRC_TARGET = (
    ROOT
    / ".cache"
    / "evaluation-lab"
    / "competition-mvp"
    / "blocker-resolution-20261126"
    / "local-target-xrr20k5mx.yaml"
)
HAVE_LOCAL = (
    SRC_TARGET.exists()
    and Path(yaml.safe_load(SRC_TARGET.read_text(encoding="utf-8"))["repo"]).exists()
    if SRC_TARGET.exists()
    else False
)
needs_local = pytest.mark.skipif(not HAVE_LOCAL, reason="local XRR20K5MX assets not present")


def test_labels_fit_engine_limit_and_depend_on_identity():
    base = {k: "x" for k in F.IDENTITY_KEYS}
    base["code_sha"] = "2072370" + "0" * 33
    a = F.target_identity(base)
    b = F.target_identity({**base, "config_fingerprint": "other"})
    assert len(F.target_label(a)) <= 12 and len(F.target_label(b)) <= 12
    assert F.target_label(a) != F.target_label(
        b
    )  # same SHA, different config -> never the same target


def test_cost_limit_is_exact_and_scaled_to_exam_size():
    lim = F.default_limits(112)
    assert lim == {
        "llm": 1120,
        "emb": 2016,
        "usd": 18.2,
    }  # no hidden margin; display == stored == approved
    assert F.default_limits(4)["usd"] == 0.65


def test_engine_codes_become_korean_explanations_and_unknown_codes_stay_unclassified():
    e = F.explain("plan", ValueError("configuration_label_too_long"))
    assert "12자" in str(e) and "실행 계획 생성" in str(e)
    u = F.explain("plan", ValueError("/Users/x/secret key=sk-123 something odd and very long " * 3))
    assert "sk-123" not in str(u) and "분류되지 않은 오류" in str(u)


@pytest.fixture()
def ui_work(monkeypatch):
    d = ROOT / ".cache" / "evaluation-lab" / f"pytest-ui-{uuid.uuid4().hex[:8]}"
    for s in ("targets", "exams", "plans", "runs", "exports", "logs"):
        (d / s).mkdir(parents=True)
    monkeypatch.setattr(L, "WORK", d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def make_exam(ui_work, bank_id, *extra):
    out = ui_work / "exams" / f"exam-{bank_id}.json"
    trip = [
        str(BANKS / f"{bank_id}.bank.json"),
        str(BANKS / f"{bank_id}.review.json"),
        str(BANKS / "GOLD_AUTHORITY_A_ONLY.json"),
    ]
    code, o, e = L.cli(
        "competition-prepare",
        "--bank",
        trip[0],
        "--gold-review",
        trip[1],
        "--authority",
        trip[2],
        "--out",
        out,
        *extra,
    )
    assert code == 0, o + e
    (ui_work / "exams" / f"{out.stem}.bank.json").write_text(json.dumps(trip), encoding="utf-8")
    return out, trip


def make_target(ui_work, label="2072370-ab12"):
    t = yaml.safe_load(SRC_TARGET.read_text(encoding="utf-8"))
    t["label"] = label
    p = ui_work / "targets" / f"{label}.yaml"
    p.write_text(yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8")
    F.approve_target(p, True, True)
    return p


class FakeProc:
    pid = 4242


@needs_local
@pytest.mark.parametrize(
    "bank_id,extra",
    [("V6_DEV112", ["--full-bank"]), ("MIX100_V2", ["--qids", "MIX2-001,MIX2-002,MIX2-091"])],
)
def test_real_plan_approval_preflight_then_mocked_launch(ui_work, bank_id, extra):
    exam, trip = make_exam(ui_work, bank_id, *extra)
    target = make_target(ui_work)
    n = len(json.loads(exam.read_text(encoding="utf-8"))["items"])
    launched = {}

    def fake_launch(cmd, env, log):
        launched.update(cmd=cmd, key_in_env=bool(env.get("OPENAI_API_KEY")))
        return FakeProc()

    r = F.start_run(
        exam, target, trip, "tester", F.default_limits(n), "DUMMY-KEY", launch=fake_launch
    )
    assert r["pid"] == 4242 and launched["key_in_env"] and "--approve-paid" in launched["cmd"]
    assert Path(r["plan"]).exists() and Path(r["plan"]).with_suffix(".preflight.json").exists()
    assert json.loads(Path(r["plan"]).read_text(encoding="utf-8"))["total_runs"] == n
    assert not Path(r["run_dir"]).exists()  # nothing was run


@needs_local
def test_plan_failure_is_explained_in_korean(ui_work):
    exam, trip = make_exam(ui_work, "MIX100_V2", "--qids", "MIX2-001")
    target = make_target(
        ui_work, label="a-very-long-target-label"
    )  # > 12 chars: the real engine rejects it
    with pytest.raises(F.StartError) as e:
        F.start_run(
            exam, target, trip, "tester", F.default_limits(1), "DUMMY", launch=lambda *a: FakeProc()
        )
    assert "12자" in str(e.value) and "실행 계획 생성" in str(e.value)


@needs_local
def test_start_button_in_the_web_ui_reaches_progress_screen(ui_work, monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("pandas")
    from streamlit.testing.v1 import AppTest

    exam, _trip = make_exam(ui_work, "V6_DEV112", "--full-bank")
    target = make_target(ui_work)
    monkeypatch.setattr(F, "_launch", lambda cmd, env, log: FakeProc())
    monkeypatch.setattr(
        D,
        "discover_env",
        lambda s: {
            "rag_python": [],
            "hf_cache": [],
            "site_packages": [],
            "env_file": [],
            "asset_sources": [],
            "api_key": False,
            "notes": [],
            "python_ok": {},
        },
    )
    at = AppTest.from_file(
        str(ROOT / "scripts" / "competition_mvp" / "ui" / "app.py"), default_timeout=120
    )
    at.session_state["page"], at.session_state["step"] = "새 모의고사", 4
    at.session_state["target"], at.session_state["exam"] = str(target), str(exam)
    at.run()
    assert not at.exception
    at.text_input[0].set_value("tester").run()
    for c in at.checkbox:
        if not c.label.startswith("API 키를 직접"):
            c.check()
    at.run()
    key_in = [t for t in at.text_input if t.label.startswith("OPENAI_API_KEY")][0]
    key_in.set_value("DUMMY-KEY").run()
    [b for b in at.button if b.label.startswith("🚀")][0].click().run()
    assert not at.error, [e.value for e in at.error]
    assert at.session_state["step"] == 5 and Path(at.session_state["run_dir"]).name.startswith(
        "run-"
    )
    [b for b in at.button if b.label.startswith("📊")][0].click().run()
    assert (
        at.session_state["page"] == "내 성적표·오답노트"
    )  # navigation button works (no widget-state error)


@needs_local
def test_mode1_runs_in_the_web_ui_without_any_key_or_approval(ui_work, monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("pandas")
    from streamlit.testing.v1 import AppTest

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    exam, _ = make_exam(ui_work, "MIX100_V2", "--qids", "MIX2-001,MIX2-005,MIX2-091")
    target = make_target(ui_work)
    monkeypatch.setattr(
        D,
        "discover_env",
        lambda s: {
            "rag_python": [],
            "hf_cache": [],
            "site_packages": [],
            "env_file": [],
            "asset_sources": [],
            "api_key": False,
            "notes": [],
            "python_ok": {},
        },
    )
    at = AppTest.from_file(
        str(ROOT / "scripts" / "competition_mvp" / "ui" / "app.py"), default_timeout=120
    )
    at.session_state["page"], at.session_state["step"], at.session_state["mode"] = (
        "새 모의고사",
        4,
        1,
    )
    at.session_state["target"], at.session_state["exam"] = str(target), str(exam)
    at.run()
    assert not at.exception
    assert not [t for t in at.text_input if "API_KEY" in t.label]  # no key requested
    [b for b in at.button if b.label.startswith("데이터 품질 검사 실행")][0].click().run()
    assert not at.exception and at.session_state["off_last"]
    d = json.loads(Path(at.session_state["off_last"]).read_text(encoding="utf-8"))
    assert (
        d["mode"] == 1 and d["n"] == 2 and d["api_calls"] == {"llm": 0, "embedding": 0}
    )  # MIX2-091 is a refusal item -> not in the denominator


@needs_local
def test_mode2_reports_missing_assets_instead_of_faking_results(ui_work, monkeypatch):
    pytest.importorskip("streamlit")
    pytest.importorskip("pandas")
    from streamlit.testing.v1 import AppTest

    exam, _ = make_exam(ui_work, "MIX100_V2", "--qids", "MIX2-001,MIX2-005")
    target = make_target(ui_work)
    t = yaml.safe_load(Path(target).read_text(encoding="utf-8"))
    t["repo"] = str(ui_work)  # a checkout without any stored query vectors
    Path(target).write_text(
        yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    monkeypatch.setattr(
        D,
        "discover_env",
        lambda s: {
            "rag_python": [],
            "hf_cache": [],
            "site_packages": [],
            "env_file": [],
            "asset_sources": [],
            "api_key": False,
            "notes": [],
            "python_ok": {},
        },
    )
    at = AppTest.from_file(
        str(ROOT / "scripts" / "competition_mvp" / "ui" / "app.py"), default_timeout=120
    )
    at.session_state["page"], at.session_state["step"], at.session_state["mode"] = (
        "새 모의고사",
        4,
        2,
    )
    at.session_state["target"], at.session_state["exam"] = str(target), str(exam)
    at.run()
    assert any("자산 부족" in e.value for e in at.error)
    assert not [
        b for b in at.button if b.label.startswith("오프라인 검색 평가 실행")
    ]  # cannot run without vectors
