"""Real user-flow tests for the wizard's RAG selection (Streamlit AppTest: clicks + session_state). No network, no API."""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "ui"))
import discover as D  # noqa: E402
import lab_ui as L  # noqa: E402

pytest.importorskip(
    "streamlit"
)  # optional UI dependency (requirements-ui.txt); skipped where it is not installed
pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "ui" / "app.py")
CFG = "configs/experiments/B_hybrid_v10_xrr20_k5.yaml"
CFG_MX = "configs/experiments/B_hybrid_v10_xrr20_k5_mx.yaml"


def pr(number, title, login, state="MERGED", files=(), body=""):
    return {
        "number": number,
        "title": title,
        "body": body,
        "state": state,
        "author": {"login": login},
        "headRefName": f"b{number}",
        "headRefOid": f"{number:040x}",
        "mergeCommit": {"oid": f"{number + 1000:040x}"} if state == "MERGED" else None,
        "isDraft": False,
        "updatedAt": "",
        "mergedAt": None,
        "files": [{"path": p} for p in files],
    }


PRS = [
    pr(
        122,
        "feat(retrieve): local rerank",
        "hodumaru111",
        files=["src/brag/pipeline.py", CFG, CFG_MX],
    ),
    pr(
        125,
        "AF Ultimate + #122 integration",
        "wjs0951467-wq",
        files=["af_ultimate/live.py", "configs/experiments/AF_C1.yaml"],
        body="제출 구성(#122 xrr20_k5_mx) 기반",
    ),
    pr(127, "fix: AF table header", "wjs0951467-wq", files=["af_ultimate/relidx.py"]),
    pr(
        111,
        "feat(ingest): universal ingest p2",
        "wjs0951467-wq",
        state="OPEN",
        files=["src/brag/ingest/x.py"],
    ),
    pr(
        130,
        "feat(retrieve): bm25 tuning",
        "lsh0555",
        state="OPEN",
        files=["src/brag/retrieve/bm25.py", "configs/experiments/B_bm25.yaml"],
    ),
    pr(99, "docs: notice", "wjs0951467-wq", files=["docs/a.md"]),
]


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "WORK", tmp_path / "ui")
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "github_cache.json").write_text(
        json.dumps(
            {
                "v": 2,
                "fetched_at": time.time(),
                "repo": "x/y",
                "main": {"sha": "a" * 40, "date": "", "message": "m"},
                "prs": PRS,
                "branches": [],
            }
        ),
        encoding="utf-8",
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
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["page"] = "새 모의고사"
    at.session_state["step"] = 1
    return at.run()


def numbers(at):
    return sorted(
        {
            int(b.key.split("-")[1])
            for b in at.button
            if b.key and b.key.startswith("pick-") and b.key != "pick-main"
        }
    )


def test_default_lists_all_rag_candidates_and_hides_docs_pr(app):
    assert numbers(app) == [
        111,
        122,
        125,
        127,
        130,
    ]  # docs-only #99 hidden, nothing forced to one recommendation


def test_owner_filter_shows_that_owners_candidates(app):
    app.selectbox(key="f_role").select("A").run()
    assert numbers(app) == [111, 125, 127]
    app.selectbox(key="f_role").select("B").run()
    assert numbers(app) == [130]
    app.selectbox(key="f_role").select("C").run()
    assert numbers(app) == [122]


def test_search_by_number_and_title_with_reset_and_empty_state(app):
    app.text_input(key="f_q").set_value("127").run()
    assert numbers(app) == [127]
    app.text_input(key="f_q").set_value("bm25").run()
    assert numbers(app) == [130]
    app.text_input(key="f_q").set_value("zzz-no-match").run()
    assert numbers(app) == [] and any("조건에 맞는 PR 이 없습니다" in i.value for i in app.info)
    [b for b in app.button if b.label == "필터 초기화"][0].click().run()
    assert numbers(app) == [111, 122, 125, 127, 130]


def test_selecting_a_pr_stores_state_shows_status_and_survives_rerun(app):
    app.text_input(key="f_q").set_value("127").run()
    app.button(key="pick-127").click().run()
    assert app.session_state["sel"]["number"] == 127
    assert any("선택됨: PR #127" in m.value for m in app.markdown)
    assert any(
        "AF Ultimate" in e.value for e in app.error
    )  # unsupported reason shown, not silently linked to a YAML
    app.run()
    assert app.session_state["sel"]["number"] == 127  # rerun keeps the selection


def test_switching_pr_clears_previous_config_and_target(app):
    app.session_state["cfg"], app.session_state["target"], app.session_state["wt"] = (
        "old.yaml",
        "old-target",
        "old-wt",
    )
    app.button(key="pick-130").click().run()
    app.button(key="pick-122").click().run()
    assert app.session_state["sel"]["number"] == 122
    for k in ("cfg", "target", "wt"):
        assert k not in app.session_state


def test_unsupported_and_data_dependent_prs_show_exact_reason(app):
    app.button(key="pick-125").click().run()
    assert any("monkeypatch" in e.value for e in app.error)
    app.button(key="pick-111").click().run()
    assert any("새로 만든 청크·색인" in w.value for w in app.warning)


def test_pr122_shows_related_configs_and_evidence_based_recommendation_without_yaml_dump(
    app, tmp_path
):
    wt = tmp_path / "wt"
    for c in (CFG, CFG_MX, "configs/base.yaml"):
        (wt / c).parent.mkdir(parents=True, exist_ok=True)
        (wt / c).write_text("x: 1\n", encoding="utf-8")
    app.button(key="pick-122").click().run()
    app.session_state["wt"], app.session_state["sha"] = str(wt), "b" * 40
    app.run()
    texts = " ".join(m.value for m in app.markdown) + " ".join(c.value for c in app.caption)
    assert (
        "추천" in texts and "xrr20_k5_mx" in texts
    )  # evidence comes from #125's text, nothing hard-coded
    assert app.session_state["cfg"] == CFG_MX  # single unambiguous recommendation is auto-selected
    assert not any(
        "configs/base.yaml" in (o or "") for s in app.selectbox for o in s.options
    )  # no full YAML list by default
    [b for b in app.button if b.label.startswith("다음: 시험 선택")][0].click().run()
    assert app.session_state["step"] == 2


def test_no_related_config_means_no_default_config(app, tmp_path):
    wt = tmp_path / "wt2"
    (wt / "configs").mkdir(parents=True)
    (wt / "configs" / "base.yaml").write_text("x: 1\n", encoding="utf-8")
    app.button(key="pick-111").click().run()
    app.session_state["wt"], app.session_state["sha"] = str(wt), "c" * 40
    app.run()
    assert "cfg" not in app.session_state
