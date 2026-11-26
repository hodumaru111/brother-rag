"""Evaluation Lab - 모의고사 서비스 (local Streamlit). Run:  .venv\\Scripts\\streamlit run scripts\\competition_mvp\\ui\\app.py --server.address 127.0.0.1

Guided flow: RAG 선택 -> 시험 선택 -> 환경 점검 -> 시험 시작 -> 성적표. Reuses the existing Competition MVP CLI; no engine changes.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discover as D  # noqa: E402
import flow as F  # noqa: E402
import lab_ui as L  # noqa: E402
import offline_modes as O  # noqa: E402

st.set_page_config(page_title="Evaluation Lab · 모의고사", page_icon="📝", layout="wide")
st.markdown(
    """<style>
.block-container{max-width:1100px;padding-top:1.6rem}
div[data-testid="stVerticalBlockBorderWrapper"]{border-radius:12px}
.stepbar{display:flex;gap:8px;margin:4px 0 18px}
.step{flex:1;padding:8px 10px;border-radius:10px;background:#eef1f6;color:#6b7280;font-weight:600;text-align:center;font-size:14px}
.step.on{background:#2563eb;color:#fff}.step.done{background:#dcfce7;color:#166534}
</style>""",
    unsafe_allow_html=True,
)
for d in ("targets", "exams", "plans", "runs", "exports", "logs"):
    (L.WORK / d).mkdir(parents=True, exist_ok=True)
SETTINGS = L.WORK / "settings.json"
S = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
S.setdefault("roles", dict(D.DEFAULT_ROLES))


def save_settings():
    SETTINGS.write_text(
        json.dumps(S, ensure_ascii=False), encoding="utf-8"
    )  # never contains API keys


def files(d, pat):
    return sorted((L.WORK / d).glob(pat))


ss = st.session_state
ss.setdefault("page", "홈")
ss.setdefault("step", 1)


def render_offline():
    offs = sorted((L.WORK / "offline").glob("mode*.json")) if (L.WORK / "offline").exists() else []
    if not offs:
        st.info("무과금·검색 평가 결과가 없습니다. 새 모의고사 ②에서 모드 1~3을 선택하세요.")
    for p in offs[::-1][:10]:
        d = json.loads(p.read_text(encoding="utf-8"))
        with st.expander(f"모드 {d['mode']} · {d['target']} · {d['created_at']}"):
            st.caption(
                d["mode_label"] + " · 다른 모드 점수와 합치지 않습니다 · 답변 생성 지표는 미측정"
            )
            if d["mode"] == 1:
                st.write(f"통과 {d['pass']}/{d['n']}")
            else:
                st.dataframe(pd.DataFrame(d["table"]), hide_index=True, width="stretch")


GLOSSARY = "용어: **평가에 사용할 문서 데이터(Corpus)** = 설명서를 잘라 만든 청크 파일, **문서 검색 색인(Index)** = 그 청크를 빠르게 찾기 위한 벡터 파일, **Gold** = 사람이 검수한 정답."
MENU = ["홈", "새 모의고사", "내 성적표·오답노트", "성능 비교", "문제 은행", "환경 및 고급 설정"]
if ss.get(
    "_goto"
):  # navigation requested by a button: applied before the radio widget exists (Streamlit forbids changing it afterwards)
    ss["page"] = ss.pop("_goto")
page = st.sidebar.radio("메뉴", MENU, key="page")
st.sidebar.caption(
    "자체 진단용(공식 점수 아님). API 키는 저장하지 않고 실행 프로세스에만 전달합니다."
)


def go(p, step=None):
    ss["_goto"] = p
    if step:
        ss["step"] = step


def gh_data(force=False):
    try:
        return L.sync_github(force=force)
    except Exception as exc:  # noqa: BLE001
        st.error(f"GitHub 조회 실패: {exc}. 터미널에서 `gh auth login` 후 다시 시도하세요.")
        return None


def get_env(force=False):
    if force or "env" not in ss:
        with st.spinner("내 PC 환경을 찾는 중입니다 (이 저장소 주변 폴더만 확인)…"):
            ss["env"] = D.discover_env(S)
    return ss["env"]


def pick(label, options, key, saved_key):
    """Auto-select if exactly one candidate; ask only when several."""
    if not options:
        return None
    if len(options) == 1:
        S[saved_key] = options[0]
        return options[0]
    cur = S.get(saved_key) if S.get(saved_key) in options else options[0]
    v = st.selectbox(label, options, index=options.index(cur), key=key)
    S[saved_key] = v
    return v


# ============================ 홈 ============================
if page == "홈":
    st.title("📝 Evaluation Lab 모의고사")
    st.write(
        "GitHub 에서 평가하고 싶은 RAG 버전을 고르고, 승인된 문제로 자체 모의고사를 돌려 성적표와 오답노트를 받습니다."
    )
    if st.button("▶ 새 모의고사 시작", type="primary", width="stretch"):
        ss["step"] = 1
        go("새 모의고사")
        st.rerun()
    c = st.columns(4)
    runs = [p for p in files("runs", "*") if p.is_dir()]
    c[0].metric("내 모의고사", len(runs))
    c[1].metric("등록된 구성", len(files("targets", "*.yaml")))
    c[2].metric(
        "준비된 시험지",
        len([p for p in files("exams", "*.json") if not p.name.endswith(".bank.json")]),
    )
    c[3].metric("내보낸 결과", len(files("exports", "*.eval-lab-result.json")))
    st.markdown("#### 이렇게 진행됩니다")
    st.markdown("① RAG 선택 → ② 시험 선택 → ③ 환경 자동 점검 → ④ 시험 시작 → ⑤ 성적표·오답노트")
    st.caption(GLOSSARY)
    if runs:
        st.markdown("#### 최근 모의고사")
        for p in runs[-3:][::-1]:
            st.write(f"• `{p.name}` — {L.run_progress(p, 0)['done']}문항 완료")
        if st.button("성적표 보기"):
            go("내 성적표·오답노트")
            st.rerun()

# ============================ 새 모의고사 ============================
elif page == "새 모의고사":
    st.title("새 모의고사")
    steps = ["① RAG 선택", "② 시험 선택", "③ 환경 점검", "④ 시험 시작", "⑤ 성적표"]
    bar = "".join(
        f'<div class="step {"on" if i + 1 == ss["step"] else ("done" if i + 1 < ss["step"] else "")}">{s}</div>'
        for i, s in enumerate(steps)
    )
    st.markdown(f'<div class="stepbar">{bar}</div>', unsafe_allow_html=True)

    # ---------------- STEP 1 ----------------
    if ss["step"] == 1:
        gh = gh_data(st.button("🔄 GitHub 새로고침"))
        if not gh:
            st.stop()
        st.caption(
            f"{gh['repo']} · 조회 {time.strftime('%H:%M', time.localtime(gh['fetched_at']))} · '병합 완료'는 '평가 가능'과 다릅니다. 선택하면 실행 가능 여부를 바로 보여 줍니다."
        )

        def reset_filters():
            ss["f_role"], ss["f_q"], ss["f_state"] = "전체", "", "전체"

        def select_pr(p):
            """Store the chosen PR and drop every downstream state of the previous choice (code, config, target)."""
            for k in ("wt", "sha", "cfg", "target", "target_auto", "summary"):
                ss.pop(k, None)
            ss["sel"] = {
                "kind": "merged" if p["state"] == "MERGED" and p.get("mergeCommit") else "pr",
                "pr": p,
                "number": p["number"],
            }

        def select_other(kind, value=None):
            for k in ("wt", "sha", "cfg", "target", "target_auto", "summary"):
                ss.pop(k, None)
            ss["sel"] = {"kind": kind, "pr": None, "value": value}

        sel = ss.get("sel")
        # ---- 선택 상태 배너 (항상 목록 위에 표시, rerun 후에도 유지) ----
        if sel:
            sp = sel.get("pr")
            with st.container(border=True):
                if sp:
                    es = D.exec_status(sp)
                    sha_show = (
                        sp["mergeCommit"]["oid"] if sel["kind"] == "merged" else sp["headRefOid"]
                    )[:10]
                    st.markdown(f"✅ **선택됨: PR #{sp['number']}** · {sp['title'][:80]}")
                    st.caption(
                        f"담당 {D.role_of(sp, S['roles'])} ({sp['author']['login']}) · {'병합 완료' if sp['state'] == 'MERGED' else ('개발 중' if sp['state'] == 'OPEN' else '닫힘')} · SHA `{sha_show}` · 개발 목적: {sp['title'][:100]}"
                    )
                    cf = [
                        Path(x).stem
                        for x in D.paths_of(sp)
                        if x.startswith("configs/") and x.endswith((".yaml", ".yml"))
                    ]
                    st.caption(
                        "관련 실행 구성: "
                        + (
                            ", ".join(D.friendly_name(c) for c in cf[:5])
                            if cf
                            else "없음(이 PR 이 추가·수정한 config 없음)"
                        )
                    )
                    (
                        st.error
                        if es[0] == "BLOCKED"
                        else (st.warning if es[0] != "CHECK_ON_FETCH" else st.info)
                    )(f"실행 가능 여부: {es[1]}")
                    if es[2]:
                        st.caption(es[2])
                else:
                    st.markdown(
                        "✅ **선택됨: "
                        + ("최신 main" if sel["kind"] == "main" else f"브랜치 {sel.get('value')}")
                        + "**"
                    )
                if st.button("선택 해제", key="unsel"):
                    ss.pop("sel", None)
                    for k in ("wt", "sha", "cfg", "target", "target_auto", "summary"):
                        ss.pop(k, None)
                    st.rerun()

        # ---- 필터 (실제 목록에 반영) ----
        ss.setdefault("f_role", "전체")
        ss.setdefault("f_q", "")
        ss.setdefault("f_state", "전체")
        f1, f2, f3, f4 = st.columns([1, 2, 1, 1])
        who = f1.selectbox("담당자", ["전체", "A", "B", "C"], key="f_role")
        q = f2.text_input("PR 제목·번호 검색 (예: 127)", key="f_q")
        stt = f3.selectbox("상태", ["전체", "병합 완료", "개발 중"], key="f_state")
        f4.button("필터 초기화", on_click=reset_filters)
        prs = D.filter_prs(gh["prs"], S["roles"], who, q, stt)
        st.markdown(
            f"**평가 후보 {len(prs)}개**"
            + ("" if who == "전체" and not q and stt == "전체" else " (필터 적용됨)")
        )
        if not prs:
            st.info("조건에 맞는 PR 이 없습니다. '필터 초기화'를 눌러 보세요.")
        shown = prs[:40]
        for p in shown:
            with st.container(border=True):
                a, b = st.columns([6, 1])
                state = (
                    "병합 완료"
                    if p["state"] == "MERGED"
                    else ("개발 중" if p["state"] == "OPEN" else "닫힘")
                )
                es = D.exec_status(p)
                badge = {
                    "BLOCKED": "⛔ 현재 실행 불가",
                    "NEEDS_DATA": "⚠ 새 청크·색인 필요",
                    "NEEDS_CONFIG": "⚠ 구성 직접 지정",
                    "CHECK_ON_FETCH": "🟢 실행 후보",
                }[es[0]]
                a.markdown(f"**PR #{p['number']} · {p['title'][:90]}**")
                a.caption(
                    f"{state} · 담당 {D.role_of(p, S['roles'])} ({p['author']['login']}) · {badge}"
                )
                chosen = bool(sel and sel.get("pr") and sel["pr"]["number"] == p["number"])
                if b.button(
                    "✔ 선택됨" if chosen else "선택", key=f"pick-{p['number']}", disabled=chosen
                ):
                    select_pr(p)
                    st.rerun()
        if len(prs) > len(shown):
            st.caption(f"상위 {len(shown)}개만 표시했습니다. 검색어나 담당자로 좁혀 보세요.")

        sub = D.submission_hint(gh)
        with st.expander("참고: 제출 기준 후보 · 최신 main · 등록된 구성 (검색 결과와 별개)"):
            for n, ev in sub.items():
                p = next((x for x in gh["prs"] if x["number"] == n), None)
                if p:
                    st.caption("제출 기준 후보 근거: " + ev[0] + " (자동 추정, 확정 아님)")
                    st.write(f"PR #{p['number']} · {p['title'][:80]}")
                    st.button(
                        f"PR #{p['number']} 선택", key=f"sub-{n}", on_click=select_pr, args=(p,)
                    )
            st.write(f"최신 main `{gh['main']['sha'][:8]}` — {gh['main']['message'][:70]}")
            st.button("최신 main 선택", key="pick-main", on_click=select_other, args=("main",))
            for t in files("targets", "*.yaml"):
                y = yaml.safe_load(t.read_text(encoding="utf-8"))
                c1, c2 = st.columns([5, 1])
                legacy = len(str(y["label"])) > 12  # old-format name: the engine rejects it
                c1.write(
                    f"등록된 구성 **{y.get('display_name', y['label'])}** · SHA `{str(y['code_sha'])[:8]}`"
                )
                if legacy:
                    c1.caption(
                        "⚠ 예전 형식으로 등록되어 그대로는 실행할 수 없습니다(이름 12자 제한). 위 목록에서 같은 PR/구성을 다시 선택하면 새로 등록됩니다."
                    )
                if c2.button("사용", key=f"reg-{t.name}", disabled=legacy):
                    ss["target"] = str(t)
                    ss["step"] = 2
                    st.rerun()
        with st.expander("고급: 브랜치 / 전체 PR 표 / 모든 PR"):
            br = st.selectbox("브랜치", [""] + [x["name"] for x in gh["branches"]])
            if br:
                st.button("이 브랜치 선택", on_click=select_other, args=("branch", br))
            allp = pd.DataFrame(
                [
                    {
                        "PR": p["number"],
                        "상태": p["state"],
                        "작성자": p["author"]["login"],
                        "분류": D.pr_kind(p),
                        "제목": p["title"][:80],
                    }
                    for p in gh["prs"]
                ]
            )
            st.dataframe(allp, hide_index=True, width="stretch")
            n = st.number_input("분류와 관계없이 PR 번호로 선택", 0, 99999, 0)
            if n and st.button("이 PR 선택(고급)"):
                p = next((x for x in gh["prs"] if x["number"] == int(n)), None)
                if p:
                    select_pr(p)
                    st.rerun()

        if sel:
            st.divider()
            p = sel.get("pr")
            pfake = p or {"files": [], "title": "", "body": ""}
            es = D.exec_status(p) if p else ("CHECK_ON_FETCH", "", "")
            if es[0] == "BLOCKED":
                st.error(
                    "이 구성은 지금 평가할 수 없습니다. 위 사유를 확인하고, 다른 PR 을 선택하세요(다른 구성은 영향받지 않습니다)."
                )
            else:
                if p:
                    st.write(f"이 PR 이 바꾼 파일 {len(p.get('files', []))}개")
                    st.code("\n".join(D.paths_of(p)[:25]))
                ok = st.checkbox(
                    "위 변경 사항을 확인했고, 이 코드를 내 PC 의 격리 폴더(읽기 전용 worktree)로 가져오는 데 동의합니다. 기존 작업 폴더·main 은 바뀌지 않습니다."
                )
                if ok and st.button("코드 가져오기", type="primary"):
                    try:
                        if sel["kind"] == "merged":
                            sha = L.fetch_ref("merged", p["mergeCommit"]["oid"])
                        elif sel["kind"] == "pr":
                            sha = L.fetch_ref("pr", p["number"])
                        elif sel["kind"] == "main":
                            sha = L.fetch_ref("main", "main")
                        else:
                            sha = L.fetch_ref("branch", sel["value"])
                        ss["wt"] = str(L.ensure_worktree(sha))
                        ss["sha"] = sha
                    except Exception as exc:  # noqa: BLE001
                        st.error(f"가져오기 실패: {exc}")
                if ss.get("wt") and ss.get("sha"):
                    env = get_env()
                    wt = ss["wt"]
                    allcfg = L.list_configs(wt)
                    touched, mentioned = D.candidate_configs(pfake, allcfg)
                    hint = D.submission_config_token(gh, p["number"]) if p else None
                    rec, why = D.recommend_config(pfake, touched, mentioned, hint)
                    cands = [c for c in (touched + mentioned) if c in allcfg]
                    st.markdown("#### 실행할 구성")
                    if not cands:
                        st.info(
                            es[1]
                            if es[0] != "CHECK_ON_FETCH"
                            else "이 PR/버전에서 실행 구성을 연결할 근거를 찾지 못했습니다. 임의로 연결하지 않습니다(고급에서 직접 지정)."
                        )
                    else:
                        if len(cands) == 1:
                            ss["cfg"] = cands[0]
                        elif rec and not ss.get("cfg"):
                            ss["cfg"] = rec  # unambiguous evidence -> auto-select (can be changed)
                        py0 = S.get("rag_python") or (
                            env["rag_python"][0] if len(env["rag_python"]) == 1 else None
                        )
                        res = {}
                        if py0:
                            for c in cands[:8]:
                                try:
                                    res[c] = L.resolve_config(py0, wt, c)
                                except Exception:  # noqa: BLE001
                                    res[c] = None
                        ref_c = next((c for c in cands if c == rec), None) or next(
                            (c for c in cands if res.get(c)), None
                        )
                        ref_flat = res[ref_c]["flat"] if ref_c and res.get(ref_c) else None
                        if not py0:
                            st.caption(
                                "설정값을 비교하려면 RAG Python 환경이 필요합니다(③ 환경 점검 또는 고급 설정). 지금은 파일 이름만 보여 줍니다."
                            )
                        for c in cands[:8]:
                            sm_c = res.get(c)
                            with st.container(border=True):
                                a, b = st.columns([5, 1])
                                if sm_c:
                                    nm, diffs = D.describe_config(
                                        Path(c).stem, sm_c, cands, ref_flat if c != ref_c else None
                                    )
                                else:
                                    nm, diffs = D.friendly_name(Path(c).stem), []
                                role_tag = "⭐ 추천 · " if c == rec else ""
                                a.markdown(f"**{role_tag}{nm}**")
                                relation = (
                                    "이 PR 이 직접 추가·수정한 구성"
                                    if c in touched
                                    else "PR 본문/제목에서 언급된 구성"
                                )
                                a.caption(
                                    f"개발 목적: {p['title'][:80] if p else '-'} · 담당 {D.role_of(p, S['roles']) if p else '-'} · PR #{p['number'] if p else '-'} · {relation} · 파일 `{Path(c).name}`"
                                    + (f" · 추천 근거: {why}" if c == rec else "")
                                )
                                if sm_c and diffs:
                                    a.caption(
                                        (
                                            "기준 구성 대비 실제 설정 차이: "
                                            if ref_c and c != ref_c
                                            else ""
                                        )
                                        + " / ".join(diffs[:4])
                                    )
                                elif sm_c and c == ref_c and len(cands) > 1:
                                    a.caption("다른 구성들을 이 구성과 비교한 기준입니다.")
                                elif not sm_c:
                                    a.caption(
                                        "설정 비교 불가(환경 점검 필요) — 특징을 추측하지 않습니다."
                                    )
                                if sm_c:
                                    a.caption(
                                        "설정 기반 특징: "
                                        + " · ".join(D.traits(sm_c))
                                        + " (성능 평가가 아니라 설정 사실)"
                                    )
                                    hist = D.eval_history(ss["sha"], sm_c["fingerprint"])
                                    if hist:
                                        a.caption(
                                            "이 구성의 평가 이력: "
                                            + ", ".join(
                                                f"{h['label']} 시험 {h['n']}문항 근거 충족 {h['evidence_ok']}/{h['n']}(자체 진단, 정답률·공식 점수 아님)"
                                                for h in hist
                                            )
                                        )
                                    else:
                                        a.caption("이 구성의 평가 이력 없음")
                                else:
                                    a.caption(
                                        "평가 이력 확인 불가(구성 지문을 계산하려면 환경 점검이 필요합니다)"
                                    )
                                if b.button(
                                    "✔ 선택됨" if ss.get("cfg") == c else "선택",
                                    key=f"cfg-{c}",
                                    disabled=ss.get("cfg") == c,
                                ):
                                    ss["cfg"] = c
                                    st.rerun()
                        if len(cands) > 1 and not rec:
                            st.caption(
                                "추천할 근거가 부족해 임의로 추천하지 않았습니다. 직접 선택하세요."
                            )
                    with st.expander("고급: 직접 지정 · 전체 config 목록 · 기술 정보"):
                        if st.checkbox("전체 YAML 목록 보기(개발자용)"):
                            m = st.selectbox("config 파일 직접 지정", [""] + allcfg)
                            if m and st.button("이 파일로 지정"):
                                ss["cfg"] = m
                                st.rerun()
                        st.caption(f"SHA {ss['sha']} · 폴더 {wt}")
                    if ss.get("cfg"):
                        st.success(f"선택된 구성: {D.friendly_name(Path(ss['cfg']).stem)}")
                        if st.button("다음: 시험 선택 →", type="primary"):
                            ss["step"] = 2
                            st.rerun()

    # ---------------- STEP 2 ----------------
    elif ss["step"] == 2:
        st.subheader("시험 선택")
        mode_pick = st.radio(
            "평가 방식",
            [5, 1, 2, 3],
            format_func=lambda m: f"모드 {m} · {O.MODES[m]}",
            index=[5, 1, 2, 3].index(ss.get("mode", 5)),
            key="mode_radio",
        )
        ss["mode"] = mode_pick
        st.caption(
            "모드 4(기존 결과 재평가)는 '내 성적표·오답노트'의 '기존 결과 재평가' 탭에서 합니다. 무과금 모드(1·2)는 API 키·유료 승인이 필요 없고, 유료 모드로 자동 전환되지 않습니다."
        )
        mode = st.radio(
            "어떻게 응시할까요?",
            ["이미 준비한 시험지", "기존 시험지 그대로 응시", "원하는 영역으로 구성"],
            horizontal=True,
        )
        exams = [p for p in files("exams", "*.json") if not p.name.endswith(".bank.json")]
        entries = L.bank_entries()

        def freeze(args, bank, review, auth):
            out = L.WORK / "exams" / f"exam-{datetime.now():%m%d-%H%M%S}.json"
            code, o, e = L.cli(
                "competition-prepare",
                "--bank",
                bank,
                "--gold-review",
                review,
                "--authority",
                auth,
                "--out",
                out,
                *args,
            )
            if code == 0:
                (L.WORK / "exams" / f"{out.stem}.bank.json").write_text(
                    json.dumps([bank, review, auth]), encoding="utf-8"
                )
                ss["exam"] = str(out)
                ss["step"] = 3
                st.rerun()
            st.error(
                (o or e)
                + (
                    " → 승인된 문항이 이 프로필의 유형·난이도 배분을 채우지 못합니다."
                    if "shortfall" in (o or e)
                    else ""
                )
            )

        if mode == "이미 준비한 시험지":
            if not exams:
                st.info("준비된 시험지가 없습니다. 다른 방식을 선택하세요.")
            else:
                ex = st.selectbox("시험지", exams, format_func=lambda p: p.name)
                e = json.loads(ex.read_text(encoding="utf-8"))
                st.write(
                    f"문항 {len(e['items'])}개 · 선택 방식 `{e.get('selection')}` · Gold 승인 문항으로 동결됨"
                )
                if st.button("이 시험지로 다음 →", type="primary"):
                    ss["exam"] = str(ex)
                    ss["step"] = 3
                    st.rerun()
        elif mode == "기존 시험지 그대로 응시":
            show_blind = st.checkbox(
                "블라인드 시험지도 보기 (개발·설정 최적화에 쓰지 않은 경우에만 의미가 있습니다)"
            )
            names = [k for k, v in entries.items() if show_blind or not v["blind"]]
            name = st.selectbox("시험지", names)
            en = entries[name]
            bank, review, auth = L.bank_paths(name)
            if not en["available"]:
                st.error(
                    "이 시험지는 Git 에 없습니다(블라인드). 원본 파일로 `import_banks.py` 를 로컬에서 실행해 가져와야 합니다."
                )
            else:
                g = L.gold_status(bank, review, auth)
                if en["blind"]:
                    st.warning(
                        "블라인드 시험지입니다. 질문·정답·풀이메모는 시험 전에 표시하지 않습니다. 화면에서 숨기는 것만으로 블라인드가 보장되지는 않으며, 이미 공개되었거나 설정 최적화에 쓰였다면 블라인드 성능으로 해석하지 마세요."
                    )
                n_ok = g["approved_count"]
                st.write(
                    f"등록 {en['registered']}문항 · 엔진 은행 {en.get('in_engine', en['registered'])}문항 · Gold 승인 등록 {n_ok}문항 → 실제 응시 가능 **{n_ok}문항**"
                )
                if en.get("excluded"):
                    st.caption(
                        f"엔진 스키마 제약으로 제외된 문항(삭제 아님, 원본은 registry 에 보존): {en['excluded']}"
                    )
                if en.get("independent_evidence"):
                    st.caption("독립 검수 증빙: " + en["independent_evidence"])
                st.caption(
                    "시험지 전체를 있는 그대로 동결합니다(프로필 비율을 강제하지 않음). 난이도 `미지정` 은 원본에 난이도 컬럼이 없기 때문입니다."
                )
                if g["approved"] and st.button("시험지 준비", type="primary"):
                    freeze(["--full-bank"], bank, review, auth)
        else:
            name = st.selectbox(
                "문제 은행",
                [k for k, v in entries.items() if not v["blind"]],
                index=5 if len(entries) > 5 else 0,
            )
            bank, review, auth = L.bank_paths(name)
            g = L.gold_status(bank, review, auth)
            items = g.get("items") or []
            sub = st.radio(
                "구성 방식",
                ["강의별 프로필(엔진 배분)", "자유 구성(유형·난이도·모델 필터)"],
                horizontal=True,
            )
            if sub.startswith("강의별"):
                profs, _reg = L.load_profiles()
                pid = st.radio(
                    "강의별 평가 프로필 (누구나 모든 프로필 선택 가능)",
                    list(profs),
                    horizontal=True,
                    format_func=lambda k: f"{k} · {profs[k]['display_name']}",
                )
                les = profs[pid]["lesson_ids"]
                st.caption(
                    f"범위: {(str(min(les)) + '~' + str(max(les)) + '강') if les else ('전체 종합' if pid == 'balanced' else '사용자 지정')} · 강의-유형 대응은 팀 가설(UNVERIFIED_USER_HYPOTHESIS)이며 공식 출제 비율이 아닙니다."
                )
                diff = st.selectbox("난이도", ["혼합", "하", "중", "상"])
                cap = L.profile_capacity(bank, difficulty=diff)
                st.write("**이 은행에서 실제로 출제 가능한 정규 시험 (30/50/100문항)**")
                st.dataframe(
                    pd.DataFrame(
                        [{"프로필": k, **{f"{n}문항": v[n] for n in v}} for k, v in cap.items()]
                    ),
                    hide_index=True,
                    width="stretch",
                )
                ok_sizes = [n for n, v in cap[pid].items() if v == "가능"]
                if not ok_sizes:
                    st.error(
                        "선택한 프로필은 이 조건에서 정규 시험을 만들 수 없습니다(승인된 문항의 유형·난이도가 배분에 부족). 난이도 `미지정` 문항은 프로필 배분에서 제외됩니다. '자유 구성' 또는 '기존 시험지 그대로 응시'를 이용하세요."
                    )
                else:
                    size = st.selectbox("시험 크기", ok_sizes)
                    if st.button("시험지 준비", type="primary"):
                        freeze(
                            [
                                "--questions",
                                size,
                                "--difficulty",
                                diff,
                                "--profiles-config",
                                L.PROFILES_YAML,
                                "--profile",
                                pid,
                            ],
                            bank,
                            review,
                            auth,
                        )
            else:
                cats = sorted({r["lab_category"] for r in items})
                pick_c = st.multiselect("유형", cats)
                pick_d = st.multiselect("난이도", sorted({r["difficulty"] for r in items}))
                pick_m = st.multiselect(
                    "대상 모델(하나라도 해당)",
                    sorted({m for r in items for m in (r["item"].get("target_models") or [])}),
                )
                avail = L.subset_qids(items, pick_c, pick_d, pick_m)
                st.write(f"조건에 맞는 승인 문항 **{len(avail)}개**")
                if avail:
                    cnt = st.number_input("출제 문항 수", 1, len(avail), min(len(avail), 30))
                    seed = st.number_input("출제 Seed (같은 값이면 같은 문항)", 0, 999999, 0)
                    if st.button("시험지 준비", type="primary"):
                        ids = L.subset_qids(items, pick_c, pick_d, pick_m, int(cnt), seed)
                        freeze(["--qids", ",".join(ids)], bank, review, auth)
            with st.expander("지원하지 않는 항목"):
                st.write(
                    "프로필 custom 비율 직접 입력(정규 동결), 이전 오답 재시험, 미승인 문항 실행은 지원하지 않습니다. 자유 구성은 프로필 배분이 아닌 필터 기반 부분집합입니다."
                )
        if st.button("← 이전"):
            ss["step"] = 1
            st.rerun()

    # ---------------- STEP 3 ----------------
    elif ss["step"] == 3:
        st.subheader("환경 자동 점검")
        st.caption(GLOSSARY)
        env = get_env()
        checks = []
        sm = None
        if ss.get("target"):
            tgt = yaml.safe_load(Path(ss["target"]).read_text(encoding="utf-8"))
            checks.append(("등록된 구성 사용", True, ""))
            hard_ok = True
        else:
            wt, sha, cfg = ss.get("wt"), ss.get("sha"), ss.get("cfg")
            if not (wt and cfg):
                st.error("RAG 구성이 선택되지 않았습니다.")
                if st.button("← RAG 선택으로"):
                    ss["step"] = 1
                    st.rerun()
                st.stop()
            cfgp = str(Path(wt) / cfg)
            py = pick(
                "RAG 를 실행할 Python 환경이 여러 개 발견되었습니다. 하나를 고르세요",
                env["rag_python"],
                "rp",
                "rag_python",
            )
            checks.append(
                (
                    "RAG 실행 Python 환경",
                    bool(py),
                    "이 저장소 주변에서 `src/brag/pipeline.py` 와 `.venv` 가 있는 폴더를 찾지 못했습니다. '환경 및 고급 설정'에서 python.exe 경로를 직접 지정하세요.",
                )
            )
            if py:
                try:
                    sm = L.resolve_config(py, wt, cfg)
                    checks.append(("구성 읽기", True, ""))
                except Exception as exc:  # noqa: BLE001
                    checks.append(
                        (
                            "구성 읽기",
                            False,
                            f"선택한 Python 환경에 RAG 패키지가 없거나 구성이 잘못되었습니다: {str(exc)[-160:]}",
                        )
                    )
            if sm:
                rep = L.asset_report(wt, sm)
                miss = [lb for lb, _pa, ex in rep if ex is False]
                checks.append(
                    (
                        "평가에 사용할 문서 데이터(청크)와 검색 색인",
                        not miss,
                        "누락: "
                        + ", ".join(miss)
                        + ". 팀 공유 경로의 파일이 필요합니다(자동 다운로드 하지 않음).",
                    )
                )
                if miss and env["asset_sources"]:
                    src = pick(
                        "이미 청크·색인이 있는 폴더(복사만 합니다)",
                        env["asset_sources"],
                        "asrc",
                        "asset_source",
                    )
                    if st.button("청크·색인 복사", type="primary"):
                        st.write("복사됨:", L.copy_assets_from(src, wt, sm))
                        st.rerun()
                lr = sm.get("local_rerank") or {}
                if lr.get("enabled"):
                    hf = pick(
                        "로컬 리랭커 모델 캐시가 여러 개 발견되었습니다",
                        env["hf_cache"],
                        "hf",
                        "hf_cache",
                    )
                    checks.append(
                        (
                            "로컬 리랭커 모델 파일",
                            bool(hf),
                            f"`{lr.get('model')}` 모델 캐시를 찾지 못했습니다. 팀 공유 경로의 Hugging Face 캐시 폴더를 '환경 및 고급 설정'에 입력하세요(자동 다운로드 하지 않음).",
                        )
                    )
                    ok_t = (env["python_ok"].get(py) or {}).get("torch/리랭커", False)
                    site = (
                        pick(
                            "torch 가 설치된 폴더가 여러 개 발견되었습니다",
                            env["site_packages"],
                            "site",
                            "site_packages",
                        )
                        if not ok_t
                        else None
                    )
                    checks.append(
                        (
                            "리랭커 실행 라이브러리(torch)",
                            ok_t or bool(site),
                            "선택한 Python 에 torch/sentence-transformers 가 없고 따로 설치된 폴더도 찾지 못했습니다.",
                        )
                    )
            checks.append(
                (
                    "OpenAI API 키",
                    env["api_key"],
                    "환경변수 OPENAI_API_KEY 도 `.env` 의 키도 찾지 못했습니다. 다음 단계에서 직접 입력할 수 있습니다(저장하지 않음).",
                )
            )
            hard_ok = all(ok for lb, ok, _ in checks if lb != "OpenAI API 키")
        for label, ok, fix in checks:
            if ok:
                st.success(label)
            else:
                (st.warning if label == "OpenAI API 키" else st.error)(f"{label} — {fix}")
        if hard_ok and not ss.get("target") and sm:
            lbl = D.describe_config(Path(cfg).stem, sm, [])[0]
            tp, msg = F.make_target(
                wt, py, cfgp, lbl, S.get("hf_cache", ""), S.get("site_packages", "")
            )
            if tp:
                ss["target_auto"] = str(tp)
                st.success("평가 대상 등록 완료 — " + msg.splitlines()[-1][:120])
            else:
                st.error("평가 대상 등록 실패:\n" + msg)
                hard_ok = False
        save_settings()
        c1, c2 = st.columns(2)
        if c1.button("← 이전"):
            ss["step"] = 2
            st.rerun()
        if hard_ok and c2.button("다음: 시험 시작 →", type="primary"):
            ss["target"] = ss.get("target") or ss.get("target_auto")
            ss["step"] = 4
            st.rerun()

    # ---------------- STEP 4 ----------------
    elif ss["step"] == 4 and ss.get("mode", 5) in (1, 2, 3):
        mode = ss["mode"]
        st.subheader(f"평가 실행 · 모드 {mode}: {O.MODES[mode]}")
        tgt = yaml.safe_load(Path(ss["target"]).read_text(encoding="utf-8"))
        exam = json.loads(Path(ss["exam"]).read_text(encoding="utf-8"))
        cnt = O.split_counts(exam)
        st.write(
            f"시험지 {cnt['total']}문항 = 근거가 있는 문항 {cnt['answerable']} + 근거 부족(거부 기대) {cnt['no_evidence']}. 근거 부족 문항은 검색 지표의 분모에서 제외합니다(찾을 정답 근거가 없기 때문)."
        )
        st.caption(
            "이 모드는 답변을 생성하지 않으므로 답변 정확도·추론·토큰·답변 비용은 **미측정**입니다. 다른 모드의 점수와 합치거나 비교하지 않습니다."
        )
        if mode == 1:
            st.success("API 호출 0회(LLM·임베딩 모두). 키와 승인이 필요하지 않습니다.")
            if st.button("데이터 품질 검사 실행", type="primary"):
                res = O.chunk_quality(tgt["chunks_path"], exam)
                p = O.save_result(1, ss["exam"], {"target": tgt["label"], **res})
                ss["off_last"] = str(p)
                st.rerun()
        else:
            wt = tgt["repo"]
            cfg_rel = (
                str(Path(tgt["config"]).relative_to(wt))
                if str(tgt["config"]).startswith(str(wt))
                else tgt["config"]
            )
            have, need = O.cache_coverage(wt, exam)
            st.write(f"저장된 질문 임베딩: **{have}/{need}**")
            st.warning(
                "지원 범위: 기존 검색 도구(`brag.retrieve.tune`)의 Hit@k·정답 근거 coverage@k 입니다. 로컬 리랭커(cross-encoder) 평가와 MRR/Recall@K 는 이 도구가 제공하지 않아 지원하지 않습니다. 검색 결과를 흉내 낸(mock) 값은 사용하지 않습니다."
            )
            env = get_env()
            if mode == 2:
                st.success(
                    "외부 호출 0회 보장: 실행 시 모든 외부 연결을 차단합니다(키 입력 불필요)."
                )
                if have < need:
                    st.error(
                        "저장된 질문 임베딩이 부족해 오프라인 평가를 할 수 없습니다(자산 부족)."
                    )
                    src = [s for s in env["asset_sources"] if O.query_cache_files(s)]
                    if src and st.button("다른 로컬 폴더의 질문 임베딩 캐시 복사(복사만)"):
                        st.write("복사됨:", O.copy_query_cache(src[0], wt))
                        st.rerun()
                    st.caption(
                        "해결: ① 캐시가 있는 폴더에서 복사하거나 ② 모드 3(질문 임베딩 API 사용, 승인 필요)을 선택하세요. 자동으로 유료 모드로 바뀌지 않습니다."
                    )
                if have >= need and st.button("오프라인 검색 평가 실행", type="primary"):
                    ev = O.export_eval_jsonl(
                        exam, L.WORK / "offline" / f"eval-{datetime.now():%H%M%S}.jsonl"
                    )
                    r = O.run_tune(tgt["python"], wt, cfg_rel, ev, (5, 8), allow_api=False)
                    if r["ok"]:
                        ss["off_last"] = str(
                            O.save_result(
                                2,
                                ss["exam"],
                                {
                                    "target": tgt["label"],
                                    "table": r["table"],
                                    "misses": r["misses"],
                                    "answerable": need,
                                    "api_calls": {"llm": 0, "embedding": 0},
                                },
                            )
                        )
                        st.rerun()
                    st.error(r["reason"])
            else:
                missing = need - have
                st.info(
                    f"질문 임베딩 호출: 최대 {missing}회(캐시에 없는 질문만, 답변 생성 LLM 호출 없음). 호출당 상한 약 $0.000164(8192 토큰 가정) → 최대 ${missing * 0.000164:.4f}. 프로그램 내부 예약 장치는 이 모드에 적용되지 않으며, 호출 수는 질문 수로 제한됩니다."
                )
                a1 = st.checkbox("질문 임베딩 API(유료) 호출을 승인합니다")
                key = (
                    st.text_input("OPENAI_API_KEY (저장하지 않음)", type="password")
                    if not env["api_key"]
                    else ""
                )
                if st.button("실제 검색 평가 실행 (임베딩 API)", type="primary", disabled=not a1):
                    k = (
                        key
                        or os.environ.get("OPENAI_API_KEY")
                        or (F.read_env_key(env["env_file"][0]) if env["env_file"] else "")
                    )
                    if not k:
                        st.error("API 키를 찾지 못했습니다.")
                    else:
                        ev = O.export_eval_jsonl(
                            exam, L.WORK / "offline" / f"eval-{datetime.now():%H%M%S}.jsonl"
                        )
                        r = O.run_tune(
                            tgt["python"], wt, cfg_rel, ev, (5, 8), allow_api=True, api_key=k
                        )
                        k = None
                        if r["ok"]:
                            ss["off_last"] = str(
                                O.save_result(
                                    3,
                                    ss["exam"],
                                    {
                                        "target": tgt["label"],
                                        "table": r["table"],
                                        "misses": r["misses"],
                                        "answerable": need,
                                        "api_calls": {"llm": 0, "embedding": f"최대 {missing}"},
                                    },
                                )
                            )
                            st.rerun()
                        st.error(r["reason"])
        if ss.get("off_last"):
            d = json.loads(Path(ss["off_last"]).read_text(encoding="utf-8"))
            st.markdown(f"#### 결과 · 모드 {d['mode']} ({d['target']})")
            if d["mode"] == 1:
                st.metric("근거 페이지 청크·모델 태그 점검 통과", f"{d['pass']}/{d['n']}")
                bad = [
                    r for r in d["rows"] if r["근거 페이지에 청크 없음"] or r["대상 모델 태그 누락"]
                ]
                st.dataframe(pd.DataFrame(bad), hide_index=True, width="stretch")
                st.caption(
                    "미측정: "
                    + ", ".join(d["not_measured"])
                    + " — '태그 누락'은 점검 신호이며 검색 실패를 뜻하지 않습니다."
                )
            else:
                st.dataframe(pd.DataFrame(d["table"]), hide_index=True, width="stretch")
        c1, c2 = st.columns(2)
        if c1.button("← 이전"):
            ss["step"] = 3
            st.rerun()
        if c2.button("결과 목록 보기"):
            go("내 성적표·오답노트")
            st.rerun()
    elif ss["step"] == 4:
        st.subheader("시험 시작")
        tgt = yaml.safe_load(Path(ss["target"]).read_text(encoding="utf-8"))
        exam = json.loads(Path(ss["exam"]).read_text(encoding="utf-8"))
        n = len(exam["items"])
        lim = F.default_limits(n)
        with st.container(border=True):
            st.markdown(f"**평가 대상** {tgt['label']} (SHA `{str(tgt['code_sha'])[:8]}`)")
            st.markdown(f"**시험** {n}문항 · `{exam.get('selection')}`")
            st.markdown(
                f"**호출·비용 한도(프로그램 내부 실행 상한)** LLM {lim['llm']}회 · 임베딩 {lim['emb']}회 · 예약 최대 ${lim['usd']:.4f} — 최악의 경우를 가정한 예약 상한이며 실제 청구액이 아닙니다(참고: 최신 제출 구성 Smoke4 4문항 실측은 문항당 약 $0.0003). 공급자(OpenAI) 쪽 한도는 확인되지 않았고 자동으로 확인 처리하지 않습니다."
            )
        with st.expander("한도 수정"):
            lim["llm"] = st.number_input("LLM 호출 상한", 1, 20000, lim["llm"])
            lim["emb"] = st.number_input("임베딩 호출 상한", 1, 50000, lim["emb"])
            lim["usd"] = st.number_input(
                "비용 상한(USD)", 0.0001, 5000.0, float(lim["usd"]), step=0.01, format="%.4f"
            )
        S["approver"] = st.text_input("승인자(본인 이름)", S.get("approver", ""))
        a1 = st.checkbox(
            "지금 공식 평가가 실행 중이 아님을 확인했습니다 (공식 평가와 API 사용량 한도를 공유합니다)"
        )
        a2 = st.checkbox(
            "단가는 공급자가 검증한 값이 아닌 '운영자 수용 추정치'임을 알고 사용합니다(캐시 쓰기·지역 요금 미확인)"
        )
        a3 = st.checkbox("위 한도 안에서 유료 LLM·임베딩 호출 실행을 승인합니다")
        env = get_env()
        key = ""
        if not env["api_key"] or st.checkbox("API 키를 직접 입력"):
            key = st.text_input("OPENAI_API_KEY (저장하지 않음)", type="password")
        else:
            st.caption("자동으로 찾은 API 키를 사용합니다(값은 화면에 표시하지 않음).")
        c1, c2 = st.columns(2)
        if c1.button("← 이전"):
            ss["step"] = 3
            st.rerun()
        if c2.button(
            "🚀 시험 시작 (유료 호출)",
            type="primary",
            disabled=not (a1 and a2 and a3 and S["approver"]),
        ):
            try:
                if not key:
                    key = os.environ.get("OPENAI_API_KEY") or (
                        F.read_env_key(env["env_file"][0]) if env["env_file"] else ""
                    )
                if not key:
                    raise RuntimeError("API 키를 찾지 못했습니다. 직접 입력하세요.")
                F.approve_target(ss["target"], a1, a2)
                bank_trip = json.loads(
                    Path(ss["exam"])
                    .with_name(Path(ss["exam"]).stem + ".bank.json")
                    .read_text(encoding="utf-8")
                )
                r = F.start_run(ss["exam"], ss["target"], bank_trip, S["approver"], lim, key)
                key = None
                ss["run_dir"] = r["run_dir"]
                ss["step"] = 5
                save_settings()
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(str(exc))

    # ---------------- STEP 5 ----------------
    else:
        st.subheader("진행 상황")
        rd = Path(ss["run_dir"])
        meta = json.loads((rd.parent / f"{rd.name}.meta.json").read_text(encoding="utf-8"))
        planned = json.loads(Path(meta["plan"]).read_text(encoding="utf-8"))["total_runs"]

        @st.fragment(run_every=3)
        def live():
            pg = L.run_progress(rd, planned)
            st.progress(
                min(1.0, pg["done"] / planned) if planned else 0.0,
                text=f"{pg['done']}/{planned}문항 완료",
            )
            b = pg["budget"] or {}
            st.caption(
                f"LLM {b.get('llm', 0)}회 · 임베딩 {b.get('embedding', 0)}회 · 확정 비용 ${b.get('confirmed_cost_usd', 0)}"
                + (f" · ⚠ 중단 사유: {b['halt']}" if b.get("halt") else "")
            )
            if pg["done"] >= planned:
                st.success("완료되었습니다.")

        live()
        c1, c2, c3 = st.columns(3)
        if c1.button("📊 성적표·오답노트 보기", type="primary"):
            ss["view_run"] = str(rd)
            go("내 성적표·오답노트")
            st.rerun()
        if c2.button("안전 중단 요청"):
            st.write(L.cli("competition-stop", "--run", rd)[1])
        if c3.button("새 모의고사"):
            ss["step"] = 1
            ss.pop("sel", None)
            st.rerun()

# ============================ 성적표·오답노트 ============================
elif page == "내 성적표·오답노트":
    st.title("내 성적표 · 오답노트")
    runs = [p for p in files("runs", "*") if p.is_dir() and (p / "results.sqlite").exists()]
    if not runs:
        st.info("아직 전체 RAG 평가 결과가 없습니다. '새 모의고사'로 시작하세요.")
        st.markdown("#### 무과금·검색 평가 결과(모드 1~3)")
        render_offline()
        st.stop()
    names = [str(p) for p in runs]
    idx = names.index(ss["view_run"]) if ss.get("view_run") in names else len(runs) - 1
    rd = st.selectbox("모의고사", runs, index=idx, format_func=lambda p: p.name)
    rows = L.load_results(rd)
    nr = L.numeric_rescore(rows)
    meta_p = rd.parent / f"{rd.name}.meta.json"
    t1, t2, t3, t4, t5 = st.tabs(
        [
            "성적표",
            "오답노트",
            "내보내기",
            "기존 결과 재평가(모드 4)",
            "무과금·검색 평가 결과(모드 1~3)",
        ]
    )
    with t1:
        n = len(rows)
        c = st.columns(5)
        c[0].metric("문항", n)
        c[1].metric("답변됨", sum(r["status"] == "answered" for r in rows))
        c[2].metric("근거 충족(엄격)", f"{sum(bool(r['strict_gold_evidence']) for r in rows)}/{n}")
        c[3].metric(
            "수치 재채점 일치", f"{sum(v == 'MATCH_NUMERIC_STRICT' for v in nr.values())}/{len(nr)}"
        )
        c[4].metric("입력 토큰/문항", int(sum(r["input_tokens"] for r in rows) / max(n, 1)))
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        **{
                            k: r[k]
                            for k in (
                                "qid",
                                "status",
                                "abstained",
                                "strict_gold_evidence",
                                "auto_grade",
                                "llm_calls",
                                "input_tokens",
                                "output_tokens",
                                "latency_s",
                                "local_rerank_ok",
                            )
                        },
                        "수치재채점": nr.get(r["qid"]),
                    }
                    for r in rows
                ]
            ),
            width="stretch",
            hide_index=True,
        )
        st.warning(
            "auto_grade 는 문자열 일치 근사(REVIEW_REQUIRED 포함)입니다. 수치 재채점은 단순 수치 사양 문항에만 유효하고, 복합 추론은 사람이 사실·조건·결론별로 검수해야 합니다."
        )
        if meta_p.exists():
            exam, qmeta = L.exam_info(json.loads(meta_p.read_text(encoding="utf-8"))["plan"])
            sel = exam.get("selection") or {}
            st.markdown(
                f"**시험 구성** 모드 `{sel.get('mode')}` · 요청 {sel.get('requested')}문항 · 프로필 `{sel.get('profile', '미적용')}`"
            )
            for key, title in (("type", "유형별"), ("difficulty", "난이도별")):
                bd = L.breakdown(rows, {q: {key: m.get(key)} for q, m in qmeta.items()}, key, nr)
                st.write(f"**{title}**")
                st.dataframe(
                    pd.DataFrame([{"구분": k, **v} for k, v in bd.items()]),
                    width="stretch",
                    hide_index=True,
                )
            st.caption(
                "강의(1~15강)별 성적은 문항 강의 태그가 없어 제공하지 않습니다. 표본이 작거나 유형이 편중되면 해석에 주의하세요."
            )
    with t2:
        notes = {}
        try:
            ex_p = json.loads(meta_p.read_text(encoding="utf-8"))["exam"]
            bank_p = json.loads(
                Path(ex_p).with_name(Path(ex_p).stem + ".bank.json").read_text(encoding="utf-8")
            )[0]
            notes = L.registry_notes(bank_p)
        except Exception:  # noqa: BLE001
            notes = {}
        bad = [
            r
            for r in rows
            if r["status"] != "answered"
            or r["abstained"]
            or not r["strict_gold_evidence"]
            or nr.get(r["qid"]) not in (None, "MATCH_NUMERIC_STRICT")
        ]
        st.write(f"확인이 필요한 문항 {len(bad)}개 (실행 실패 · 거부 · 근거 불충족 · 수치 불일치)")
        for r in bad:
            with st.expander(f"{r['qid']} · {r['status']} · {nr.get(r['qid']) or r['auto_grade']}"):
                st.write("질문:", r["question"])
                st.write("모델 답변:", r["answer"])
                st.write("정답(Gold):", r["gold_answer"])
                st.write("인용 근거:", r["evidence"], "· 진단:", r["diagnosis"])
                if notes.get(r["qid"]):
                    st.caption(
                        "함정: "
                        + str(notes[r["qid"]][0])
                        + " / 풀이메모(검수용, RAG 에는 전달되지 않음): "
                        + str(notes[r["qid"]][1])[:600]
                    )
        st.caption(
            "검색/생성 원인을 확인할 trace 가 없는 항목은 원인을 확정하지 않습니다(NOT_OBSERVED)."
        )
    with t3:
        plan = json.loads(meta_p.read_text(encoding="utf-8"))["plan"] if meta_p.exists() else None
        lbl = st.text_input("내보낼 이름(구성 이름)", rd.name)
        if plan and st.button("팀 공통 형식으로 내보내기"):
            out = L.WORK / "exports" / f"{L.safe_name(lbl)}.eval-lab-result.json"
            if out.exists():
                st.error("같은 이름의 파일이 있습니다(덮어쓰지 않음). 이름을 바꾸세요.")
            else:
                doc = L.export_result(plan, rd, out, lbl)
                st.success(f"저장: {out} · 완료 여부 {doc['complete']}")
                st.download_button("다운로드", out.read_bytes(), file_name=out.name)
        if plan and st.button("competition-report 생성"):
            out = L.WORK / "exports" / f"{rd.name}-report"
            code, o, e = L.cli("competition-report", "--plan", plan, "--run", rd, "--out", out)
            st.write(f"리포트 폴더: {out}" if code == 0 else (o or e)[-400:])

    with t4:
        st.info(
            "저장된 응답을 규칙으로 다시 채점합니다(API 0회). 신규 실전 시험이 아니며, 같은 답변을 다시 읽는 것이므로 독립적인 성능 근거로 쓰지 마세요."
        )
        st.write(
            "수치 사양 문항만 엄격 재채점, 나머지는 `REVIEW_REQUIRED`(사람 검수 필요)로 둡니다."
        )
        c = st.columns(3)
        c[0].metric("수치 재채점 일치", sum(v == "MATCH_NUMERIC_STRICT" for v in nr.values()))
        c[1].metric("수치 불일치·보류", sum(v != "MATCH_NUMERIC_STRICT" for v in nr.values()))
        c[2].metric("사람 검수 필요(재채점 대상 아님)", len(rows) - len(nr))
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "qid": r["qid"],
                        "원래 자동 채점": r["auto_grade"],
                        "재채점": nr.get(r["qid"], "사람 검수 필요"),
                    }
                    for r in rows
                ]
            ),
            hide_index=True,
            width="stretch",
        )
    with t5:
        render_offline()
# ============================ 성능 비교 ============================
elif page == "성능 비교":
    st.title("성능 비교")
    st.caption("같은 시험지·Gold·평가 정책·반복 횟수로 끝까지 실행된 결과만 비교합니다.")
    up = st.file_uploader(
        "다른 팀원이 내보낸 결과 파일(.eval-lab-result.json)", accept_multiple_files=True
    )
    local = st.multiselect(
        "내가 내보낸 결과", [p.name for p in files("exports", "*.eval-lab-result.json")]
    )
    docs = [json.loads(u.read().decode("utf-8")) for u in up] + [
        json.loads((L.WORK / "exports" / n).read_text(encoding="utf-8")) for n in local
    ]
    allow = st.checkbox("평가 문서 데이터/색인이 다른 구성도 참고용으로 비교")
    if docs:
        ok, why = L.comparability(docs, allow)
        if ok:
            st.success("동일 시험 조건 확인됨")
            st.dataframe(pd.DataFrame(L.compare_table(docs)), width="stretch", hide_index=True)
            for key, title in (("type", "유형별"), ("difficulty", "난이도별")):
                cb = L.compare_breakdown(docs, key)
                if any(k != "(없음)" for k in cb):
                    st.write(f"**{title} 비교**")
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "구분": k,
                                    **{
                                        lb: f"근거충족 {v['evidence_ok']}/{v['n']} · 수치일치 {v['numeric_match']} · 입력토큰 {v['input_tokens']}"
                                        for lb, v in per.items()
                                    },
                                }
                                for k, per in cb.items()
                            ]
                        ),
                        width="stretch",
                        hide_index=True,
                    )
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "구성": d["label"],
                            "SHA": d["conditions"]["code_sha"][:8],
                            "config": d["conditions"]["config_fingerprint"][:10],
                            "문서 데이터": d["conditions"]["chunks_sha256"][:8],
                            "비용": (d.get("usage") or {}).get("confirmed_cost_usd"),
                        }
                        for d in docs
                    ]
                ),
                hide_index=True,
            )
        else:
            st.error("동일 시험 성적으로 비교할 수 없습니다:")
            for w in why:
                st.write("• " + w)

# ============================ 문제 은행 ============================
elif page == "문제 은행":
    st.title("문제 은행")
    st.caption(
        "등록 문항 = 가져온 전체, Gold 승인 등록 = 평가 계약상 승인 기록이 연결된 문항, 실제 출제 가능 = 엔진 스키마를 통과해 동결할 수 있는 문항입니다."
    )
    entries = L.bank_entries()
    cat = {b["id"]: b for b in L.load_catalog()["banks"]}
    rows = []
    for nm, e in entries.items():
        b, r, a_ = L.bank_paths(nm)
        g = L.gold_status(b, r, a_) if b else {"approved_count": 0}
        rows.append(
            {
                "시험지": nm,
                "구분": e["group"],
                "등록": e["registered"],
                "Gold 승인 등록": g["approved_count"],
                "실제 출제 가능": g["approved_count"] if b else 0,
                "상태": "사용 가능" if e["available"] else "로컬 import 필요",
            }
        )
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    name = st.selectbox("자세히 볼 시험지", list(entries))
    en = entries[name]
    bank, review, auth = L.bank_paths(name)
    if not en["available"]:
        st.error(
            "이 블라인드 시험지는 Git 에 없습니다. 원본 xlsx 로 `scripts/competition_mvp/import_banks.py` 를 실행해 로컬에 가져오세요."
        )
        st.stop()
    g = L.gold_status(bank, review, auth)
    (st.success if g["approved"] else st.error)(
        f"Gold 승인 등록 {g['approved_count']}문항"
        if g["approved"]
        else f"Gold 미승인 ({g['reason']})"
    )
    meta = cat.get(en["id"]) or {}
    if meta:
        st.write(
            "유형(프로필용 매핑):", meta.get("lab_categories"), "· 난이도:", meta.get("difficulty")
        )
        st.caption(
            "독립 검수 증빙: "
            + str(meta.get("independent_evidence"))
            + " · 승인 기록은 사용자(A)가 전달한 승인이며 B/C 승인 이벤트를 만들지 않았습니다."
        )
    if en["blind"]:
        st.warning(
            "🔒 블라인드: 질문·정답·풀이메모를 시험 전에 표시하지 않습니다(유형/난이도 집계만). 이미 공개되었거나 설정 최적화에 쓰였다면 블라인드로 해석하지 마세요."
        )
    else:
        items = g.get("items") or L.bank_summary(bank)
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "qid": (it.get("item", it)).get("qid"),
                        "유형": it.get("lab_category"),
                        "난이도": it.get("difficulty"),
                        "질문": ((it.get("item", it)).get("question") or "")[:80],
                    }
                    for it in items
                ]
            ),
            width="stretch",
            hide_index=True,
        )

# ============================ 환경 및 고급 설정 ============================
else:
    st.title("환경 및 고급 설정")
    t1, t2, t3, t4, t5 = st.tabs(
        ["환경 점검", "GitHub 전체 조회", "로컬 구성 직접 등록", "실행 관리", "담당자·기타"]
    )
    with t1:
        if st.button("환경 다시 찾기"):
            get_env(True)
        env = get_env()
        st.write(
            f"RAG Python 후보 {len(env['rag_python'])}개 · 리랭커 모델 캐시 {len(env['hf_cache'])}개 · torch 폴더 {len(env['site_packages'])}개 · 청크/색인 보유 폴더 {len(env['asset_sources'])}개 · API 키 {'발견' if env['api_key'] else '없음'}"
        )
        for k, v in env["python_ok"].items():
            st.write(f"`{k}` — " + " · ".join(f"{a}: {'✅' if b else '❌'}" for a, b in v.items()))
        st.caption(
            "탐색 범위: 저장된 설정, 환경변수, 이 저장소의 worktree 와 같은 상위 폴더의 1단계 하위 폴더. 디스크 전체는 검색하지 않습니다. 자동으로 못 찾은 것만 아래에 직접 입력하세요."
        )
        S["rag_python"] = st.text_input("RAG Python 경로(python.exe)", S.get("rag_python", ""))
        S["hf_cache"] = st.text_input("로컬 리랭커 모델 캐시(HF hub 폴더)", S.get("hf_cache", ""))
        S["site_packages"] = st.text_input(
            "torch 가 설치된 site-packages 폴더", S.get("site_packages", "")
        )
        S["asset_source"] = st.text_input("청크·색인을 복사해 올 폴더", S.get("asset_source", ""))
        if st.button("저장"):
            save_settings()
            get_env(True)
            st.success("저장했습니다(API 키는 저장하지 않습니다).")
    with t2:
        gh = gh_data()
        if gh:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "PR": p["number"],
                            "상태": p["state"],
                            "작성자": p["author"]["login"],
                            "분류": D.pr_kind(p),
                            "제목": p["title"][:90],
                        }
                        for p in gh["prs"]
                    ]
                ),
                hide_index=True,
                width="stretch",
            )
    with t3:
        st.caption(
            "GitHub 에 없는 내 로컬 개발 버전용. 저장소는 커밋하지 않은 변경이 없어야 합니다."
        )
        repo = st.text_input("RAG 저장소 폴더")
        cfg = st.text_input("config 경로(저장소 기준 상대 또는 절대)")
        py = st.text_input("RAG Python", S.get("rag_python", ""))
        lbl = st.text_input("대상 이름")
        if st.button("등록") and repo and cfg and py and lbl:
            tp, msg = F.make_target(
                repo, py, cfg, lbl, S.get("hf_cache", ""), S.get("site_packages", "")
            )
            (st.success if tp else st.error)(msg)
        st.caption(
            "AF Ultimate 등 자체 harness 실험은 현재 Adapter 로 실행되지 않습니다(`build_pipeline(config)` 로 만들어지는 RagPipeline 만 지원)."
        )
    with t4:
        runs = [p for p in files("runs", "*") if p.is_dir()]
        if runs:
            rd = st.selectbox("실행", runs, format_func=lambda p: p.name)
            m = rd.parent / f"{rd.name}.meta.json"
            planned = (
                json.loads(
                    Path(json.loads(m.read_text(encoding="utf-8"))["plan"]).read_text(
                        encoding="utf-8"
                    )
                )["total_runs"]
                if m.exists()
                else 0
            )
            st.json(L.run_progress(rd, planned))
            if st.button("안전 중단 요청", key="stop2"):
                st.write(L.cli("competition-stop", "--run", rd)[1])
        else:
            st.info("실행 기록이 없습니다.")
    with t5:
        st.caption("A/B/C 필터용 GitHub 계정 매핑(관찰된 리뷰 기준 추정값, 수정 가능)")
        txt = st.text_area(
            "계정=역할 (한 줄에 하나)", "\n".join(f"{k}={v}" for k, v in S["roles"].items())
        )
        if st.button("담당자 매핑 저장"):
            S["roles"] = dict(x.strip().split("=", 1) for x in txt.splitlines() if "=" in x)
            save_settings()
            st.success("저장됨")
        st.caption(
            "지원하지 않음: 출제 Seed, custom 비율 동결, 이전 오답 재시험, 미승인 문항 실행, VM 대상, AF Ultimate(#125) 어댑터."
        )
