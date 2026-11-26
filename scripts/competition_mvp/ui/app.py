"""Evaluation Lab web UI (local Streamlit MVP).  Run:  .venv\\Scripts\\streamlit run scripts\\competition_mvp\\ui\\app.py

Self-service: pick a GitHub version (main / PR / branch) or a local checkout, check assets, build an exam from an approved bank,
preflight, run, read the report, export/compare. Reuses the existing Competition MVP CLI. No central server, no API-key storage.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lab_ui as L  # noqa: E402

st.set_page_config(page_title="Evaluation Lab", layout="wide")
for d in ("targets", "exams", "plans", "runs", "exports", "logs"):
    (L.WORK / d).mkdir(parents=True, exist_ok=True)
SETTINGS = L.WORK / "settings.json"
S = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}


def save_settings():
    SETTINGS.write_text(
        json.dumps(S, ensure_ascii=False), encoding="utf-8"
    )  # no secrets are ever stored here


def now_iso(delta_h=0):
    return (datetime.now().astimezone() + timedelta(hours=delta_h)).isoformat(timespec="seconds")


def files(d, pat):
    return sorted((L.WORK / d).glob(pat))


MENU = [
    "대시보드",
    "GitHub 연동 · RAG 구성 선택",
    "로컬 구성 등록",
    "문제 은행",
    "모의고사 구성",
    "Preflight · 시험 실행",
    "실행 진행률",
    "성적표",
    "오답 분석",
    "구성별 성능 비교",
    "결과 내보내기",
]
page = st.sidebar.radio("메뉴", MENU)
st.sidebar.caption(
    "자체 진단용(공식 점수 아님). API 키는 저장하지 않고 실행 프로세스에만 전달합니다."
)


def make_target_ui(repo, rag_python, config, label, hf_cache="", site=""):
    out = L.WORK / "targets" / f"{L.safe_name(label)}.yaml"
    if out.exists():
        st.warning(
            f"같은 이름의 대상이 이미 있습니다: {out.name} (덮어쓰지 않음 - 라벨을 바꾸세요)"
        )
        return None
    cmd = [
        rag_python,
        "-E",
        "-B",
        "-X",
        "utf8",
        str(L.MVP / "make_target.py"),
        "--label",
        label,
        "--repo",
        str(repo),
        "--python",
        rag_python,
        "--config",
        str(Path(repo) / config) if not Path(config).is_absolute() else config,
        "--out",
        str(out),
    ]
    if hf_cache:
        cmd += ["--hf-cache", hf_cache]
    if site:
        cmd += ["--extra-site-packages", site]
    code, o, e = L.sh(cmd, cwd=str(L.ROOT))
    (st.success if code == 0 else st.error)((o or e)[-600:])
    return out if code == 0 else None


def target_form(path):
    t = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    st.markdown(
        f"**대상 `{t['label']}`** · SHA `{str(t['code_sha'])[:8]}` · config fp `{str(t['config_fingerprint'])[:12]}` · chunks `{str(t['chunks_sha256'])[:8]}`"
    )
    with st.form(f"tf-{path.name}"):
        a = st.checkbox(
            "이 대상을 자체 평가에 사용하도록 승인합니다 (self_evaluation_approved)",
            t.get("self_evaluation_approved", False),
        )
        b = st.checkbox(
            "지금 공식 평가가 실행 중이 아님을 확인했습니다 (official_evaluation_inactive)",
            bool(t.get("official_evaluation_inactive")),
        )
        until = st.text_input(
            "승인 유효 시각(valid_until, 타임존 포함 ISO)", t.get("valid_until") or now_iso(8)
        )
        c = st.checkbox(
            "단가/한도를 '운영자 수용 추정치'로 수용합니다 (공급자 검증 아님, 캐시 쓰기·지역 요금 미확인)",
            False,
        )
        if st.form_submit_button("저장"):
            if not (a and b and c):
                st.error("세 확인란을 모두 체크해야 저장됩니다.")
            else:
                t.update(
                    self_evaluation_approved=True,
                    official_evaluation_inactive=True,
                    checked_at=now_iso(),
                    valid_until=until,
                )
                for p in t["prices"].values():
                    p["verified"] = True
                    p["verification_basis"] = "OPERATOR_ACCEPTED_ESTIMATE_NOT_PROVIDER_VERIFIED"
                Path(path).write_text(
                    yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8"
                )
                st.success("저장됨")


# ===================== pages =====================
if page == "대시보드":
    st.title("Evaluation Lab")
    c = L.load_cache()
    col = st.columns(4)
    col[0].metric("GitHub main", c["main"]["sha"][:8] if c else "미동기화")
    col[1].metric("등록된 대상", len(files("targets", "*.yaml")))
    col[2].metric("시험지", len(files("exams", "*.json")))
    col[3].metric("실행(run)", len([p for p in files("runs", "*") if p.is_dir()]))
    st.info(
        "순서: ① GitHub/로컬 구성 선택 → ② 문제 은행 확인 → ③ 모의고사 구성 → ④ Preflight·실행 → ⑤ 성적표·오답 → ⑥ 내보내기·비교"
    )
    st.caption(
        "구현: GitHub 조회·구성 탐색·격리 worktree·자산 점검·모의고사 동결·실행·성적표·비교·내보내기. 미구현: 중앙 서버, 실시간 DB, 출제 Seed, 이전 오답 재시험(Gold 재검수 필요), 비율 직접 편집."
    )

elif page == "GitHub 연동 · RAG 구성 선택":
    st.title("GitHub 연동 · RAG 구성 선택")
    force = st.button("새로고침 (GitHub 재조회, 기본은 10분 캐시)")
    try:
        gh = L.sync_github(force=force)
    except Exception as exc:  # noqa: BLE001
        st.error(f"GitHub 조회 실패: {exc}")
        st.stop()
    st.caption(
        f"{gh['repo']} · 조회 {time.strftime('%H:%M:%S', time.localtime(gh['fetched_at']))} · main {gh['main']['sha'][:8]} ({gh['main']['message']})"
    )
    tab1, tab2, tab3 = st.tabs(["PR", "브랜치", "main"])
    sel = None
    with tab1:
        flt = st.selectbox("상태", ["전체", "MERGED", "OPEN", "CLOSED"])
        prs = [p for p in gh["prs"] if flt == "전체" or p["state"] == flt]
        df = pd.DataFrame(
            [
                {
                    "PR": p["number"],
                    "상태": p["state"],
                    "작성자": p["author"]["login"],
                    "제목": p["title"],
                    "SHA": p["headRefOid"][:8],
                    "머지일": p.get("mergedAt"),
                }
                for p in prs
            ]
        )
        st.dataframe(df, width="stretch", hide_index=True)
        n = st.number_input("PR 번호", min_value=0, value=0, step=1)
        if n:
            pr = next((p for p in gh["prs"] if p["number"] == int(n)), None)
            if pr and pr["state"] == "MERGED" and pr.get("mergeCommit"):
                sel = ("merged", pr["mergeCommit"]["oid"])  # 병합 PR 은 병합 커밋(main)을 고정
                st.caption(f"병합 PR #{int(n)} → 병합 커밋 {pr['mergeCommit']['oid'][:8]} 고정")
            else:
                sel = ("pr", int(n))
    with tab2:
        b = st.selectbox("브랜치", [x["name"] for x in gh["branches"]])
        if st.checkbox("브랜치 선택 사용"):
            sel = ("branch", b)
    with tab3:
        if st.checkbox("main 최신 사용"):
            sel = ("main", "main")
    if sel:
        st.subheader(f"선택: {sel[0]} {sel[1]}")
        if sel[0] in ("pr", "merged"):
            try:
                paths = L.pr_files(int(n))
                kind, rag = L.classify_files(paths)
                st.write(f"변경 파일 {len(paths)}개 → **{kind}**")
                st.code("\n".join(paths[:60]))
                if kind != "RAG_CANDIDATE":
                    st.warning(
                        "문서/테스트만 바꾼 PR 은 독립 RAG 모델로 자동 등록하지 않습니다. RAG 코드가 바뀐 PR 만 구성 후보입니다. 그래도 평가하려면 '로컬 구성 등록'에서 직접 지정하세요."
                    )
            except Exception as exc:  # noqa: BLE001
                st.error(exc)
        ok = st.checkbox(
            "위 변경 사항과 실행 대상을 확인했고 이 코드를 내려받아(읽기 전용 worktree) 평가 대상으로 쓰는 데 동의합니다"
        )
        if ok and st.button("코드 가져오기 (격리 worktree)"):
            try:
                sha = L.fetch_ref(*sel)
                wt = L.ensure_worktree(sha)
                st.session_state["wt"] = str(wt)
                st.success(f"SHA {sha[:12]} → {wt}")
                st.code(L.diff_summary(wt))
            except Exception as exc:  # noqa: BLE001
                st.error(exc)
    wt = st.session_state.get("wt")
    if wt:
        st.divider()
        st.subheader("구성 탐색 · 자산 점검")
        cfgs = L.list_configs(wt)
        cfg = st.selectbox("config", cfgs, index=None, placeholder="실행할 config 선택")
        S["rag_python"] = st.text_input(
            "이 코드를 실행할 RAG Python (의존성이 설치된 가상환경 python.exe)",
            S.get("rag_python", ""),
        )
        save_settings()
        if cfg and S["rag_python"] and st.button("config 분석"):
            try:
                st.session_state["summary"] = L.resolve_config(S["rag_python"], wt, cfg)
            except Exception as exc:  # noqa: BLE001
                st.error(exc)
        sm = st.session_state.get("summary")
        if sm and cfg:
            st.json(sm)
            rep = L.asset_report(wt, sm)
            for label, path, exists in rep:
                st.write(
                    ("✅ " if exists else ("⚠ " if exists is None else "❌ "))
                    + f"{label}: `{path}`"
                )
            if any(e is False for _, _, e in rep):
                src = st.text_input(
                    "이미 내려받은 다른 로컬 checkout 에서 청크/색인 복사 (다운로드 없음)", ""
                )
                if src and st.button("자산 복사"):
                    st.write("복사됨:", L.copy_assets_from(src, wt, sm))
                st.info(
                    "누락된 자산은 자동 성공 처리하지 않습니다. 팀 공유 경로의 청크/색인을 위 경로에 두거나 복사하세요."
                )
            lbl = st.text_input("대상 라벨", f"{Path(wt).name}-{Path(cfg).stem}"[:40])
            hf = st.text_input("HF hub 캐시(로컬 리랭커 가중치, 선택)", "")
            site = st.text_input("torch 등이 있는 site-packages (선택)", "")
            if st.button("평가 대상 생성") and all(e is not False for _, _, e in rep):
                p = make_target_ui(wt, S["rag_python"], cfg, lbl, hf, site)
                if p:
                    st.session_state["new_target"] = str(p)
    if st.session_state.get("new_target"):
        target_form(Path(st.session_state["new_target"]))

elif page == "로컬 구성 등록":
    st.title("로컬 구성 등록")
    repo = st.text_input("RAG 저장소 경로 (깨끗한 git 상태)")
    py = st.text_input("RAG Python 경로", S.get("rag_python", ""))
    cfg = st.text_input("config 경로(저장소 기준 상대 또는 절대)")
    lbl = st.text_input("대상 라벨")
    hf = st.text_input("HF hub 캐시 (선택)")
    site = st.text_input("torch site-packages (선택)")
    if st.button("대상 생성") and repo and py and cfg and lbl:
        S["rag_python"] = py
        save_settings()
        p = make_target_ui(repo, py, cfg, lbl, hf, site)
        if p:
            st.session_state["new_target"] = str(p)
    if st.session_state.get("new_target"):
        target_form(Path(st.session_state["new_target"]))
    st.caption(
        "자동 탐색이 안 되는 실험 구성(예: #125 AF Ultimate 어댑터)은 해당 개발자가 pipeline 호환 config 로 직접 등록합니다. 현재 Adapter 는 `brag.pipeline.build_pipeline(config)` 로 만들어지는 RagPipeline 만 지원합니다."
    )

elif page == "문제 은행":
    st.title("문제 은행")
    name = st.selectbox("은행", list(L.BANKS))
    bank, review, auth = L.bank_paths(name)
    g = L.gold_status(bank, review, auth)
    if g["approved"]:
        st.success(f"Gold 승인됨 · {g['approved_count']}문항 평가 가능")
    else:
        st.error(f"Gold 미승인 · 평가 불가 ({g['reason']})")
    items = g.get("items") or L.bank_summary(bank)
    rows = []
    for it in items:
        i = it.get("item", it)
        rows.append(
            {
                "qid": i.get("qid"),
                "유형": it.get("primary_type") or it.get("lab_category") or i.get("category"),
                "난이도": it.get("difficulty"),
                "상태": it.get("review_status") or ("승인" if g["approved"] else "-"),
                "질문": (i.get("question") or it.get("question", ""))[:80],
            }
        )
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)

elif page == "모의고사 구성":
    st.title("모의고사 구성")
    name = st.selectbox("은행(승인된 것만 시험지로 동결 가능)", list(L.BANKS))
    bank, review, auth = L.bank_paths(name)
    g = L.gold_status(bank, review, auth)
    profs, reg = L.load_profiles()
    st.subheader("평가 프로필 (Phase 2 기존 프로필 엔진 재사용)")
    pid = st.radio(
        "프로필 (역할과 무관하게 모두 선택 가능)",
        list(profs),
        horizontal=True,
        format_func=lambda k: f"{k} · {profs[k]['display_name']}",
    )
    prof = profs[pid]
    les = prof["lesson_ids"]
    scope = (
        f"{min(les)}~{max(les)}강"
        if les
        else ("전체 강의 종합" if pid == "balanced" else "사용자 지정")
    )
    st.write(
        f"범위: **{scope}** · 검증상태 `{prof['verification_status']}` · 강의-유형 상관 `{reg['correlation_status']}`(가설, 공식 출제 비율 아님)"
    )
    cw, dw = prof.get("category_weights"), prof.get("difficulty_weights")
    st.write(
        "유형 비율(8유형):",
        dict(zip(L.CATEGORY_ORDER, cw, strict=True)) if cw else "기본 균형",
        "· 난이도 비율(하/중/상):",
        dw,
        "· 초점 태그:",
        prof.get("focus_tags"),
    )
    pq = st.number_input("미리보기 문항 수", 3, 100, 30)
    cw_in = dw_in = tg_in = None
    if pid == "custom":
        st.caption(
            "custom 미리보기: 아래 값으로 배분을 계산합니다. 시험지 동결은 프로필 ID 만 받으므로 custom 값 덮어쓰기는 동결에 적용되지 않습니다(미지원)."
        )
        cw_in = st.text_input("유형 비율 CSV (합 100, 8개)", "") or None
        dw_in = st.text_input("난이도 비율 CSV (하/중/상, 합 100)", "") or None
        tg_in = st.text_input("초점 태그 CSV", "") or None
    prev, perr = L.profile_preview(pid, int(pq), "mixed", cw_in, dw_in, tg_in)
    with st.expander("배분 미리보기 (profile-preview, 평가·API 없음)", expanded=False):
        if prev:
            st.json(prev.get("allocation", prev))
        else:
            st.error(perr or "미리보기 실패")
    st.caption(
        "시스템 검증(API 계약, 도구 인자, MCP 권한, 메모리 복원, 워크플로 중지 등)은 프로필 파일 기준 NOT_IMPLEMENTED 로 평가 대상이 아닙니다."
    )
    if not g["approved"]:
        st.error(
            "이 은행은 Gold 미승인 문항이라 정식 평가로 동결할 수 없습니다(프로필 미리보기는 위에서 가능). 검수 후 gold-review 를 등록하세요."
        )
        st.stop()
    n_ok = g["approved_count"]
    st.write(
        f"실제 출제 가능: **{n_ok}문항**. CLI 지원 크기: smoke 3~5문항 또는 정규 30/50/100문항(이 범위 밖은 미지원)."
    )
    opts = L.exam_options(n_ok)
    if not opts:
        st.warning("현재 승인 문항 수로 동결 가능한 시험 크기가 없습니다.")
        st.stop()
    choice = st.selectbox(
        "시험 크기",
        opts,
        format_func=lambda o: f"smoke {o}문항" if isinstance(o, int) else f"정규 {o[1]}문항",
    )
    diff = st.selectbox("난이도", ["혼합", "하", "중", "상"])
    st.caption(
        "smoke(3~5문항)는 프로필을 적용하지 않습니다. 정규 30/50/100문항은 선택한 프로필의 유형·난이도 배분을 승인 문항이 채워야 하며, 부족하면 동결이 막힙니다."
    )
    st.caption(
        "출제 Seed·직접 비율 편집·이전 오답 재시험은 미구현입니다(선택은 qid 정렬 결정론, 오답 재시험은 새 은행 Gold 재검수 필요). 동일 문항 A/B 는 같은 시험지를 여러 대상에 재사용해 비교합니다."
    )
    ename = st.text_input("시험지 이름", f"exam-{datetime.now():%m%d-%H%M}")
    if st.button("시험지 동결"):
        out = L.WORK / "exams" / f"{L.safe_name(ename)}.json"
        args = [
            "competition-prepare",
            "--bank",
            bank,
            "--gold-review",
            review,
            "--authority",
            auth,
            "--out",
            out,
        ]
        if isinstance(choice, int):
            args += ["--questions", choice, "--smoke"]
        else:
            args += [
                "--questions",
                choice[1],
                "--difficulty",
                diff,
                "--profiles-config",
                L.PROFILES_YAML,
                "--profile",
                pid,
            ]
        code, o, e = L.cli(*args)
        msg = o or e
        if "shortfall" in msg:
            msg += (
                " → 승인된 문항이 이 프로필의 유형·난이도 배분을 채우지 못합니다(Gold 문항 부족)."
            )
        (st.success if code == 0 else st.error)(msg)
        if code == 0:
            st.session_state["bank_for_exam"] = {out.name: [bank, review, auth]}
            (L.WORK / "exams" / (out.stem + ".bank.json")).write_text(
                json.dumps([bank, review, auth]), encoding="utf-8"
            )

elif page == "Preflight · 시험 실행":
    st.title("Preflight · 시험 실행")
    exams = [p for p in files("exams", "*.json") if not p.name.endswith(".bank.json")]
    targets = files("targets", "*.yaml")
    if not exams or not targets:
        st.warning("시험지와 대상이 각각 1개 이상 필요합니다 (모의고사 구성 / GitHub·로컬 구성).")
        st.stop()
    ex = st.selectbox("시험지", exams, format_func=lambda p: p.name)
    tg = st.selectbox("평가 대상", targets, format_func=lambda p: p.name)
    bank, review, auth = json.loads(
        (ex.with_suffix("").with_name(ex.stem + ".bank.json")).read_text(encoding="utf-8")
    )
    st.markdown("**정책(SELF 자체 진단)**")
    reg = L.WORK / "policy-registry"
    obs = L.WORK / "source-observation.json"
    approver = st.text_input("승인자(본인 이름)")
    if st.button("SELF 정책 approved-1 등록 (본인 책임 승인)") and approver:
        sys.path.insert(0, str(L.ROOT / "src"))
        import hashlib

        from brag.evaluate.lab.policy_registry import policy_fingerprint

        pol = json.loads((L.MVP / "configs" / "self-policy.DRAFT.json").read_text(encoding="utf-8"))
        sha = hashlib.sha256(
            (L.ROOT / "src/brag/evaluate/lab/competition_grade.py").read_bytes()
        ).hexdigest()
        pol["source_reference"]["sha256"] = sha
        pol.update(
            policy_version="approved-1",
            review_status="APPROVED",
            approved_by=[approver],
            approved_at=now_iso(),
            approval_context="TEAM_ATTESTATION",
            unresolved_rules=[],
            supersedes=None,
        )
        pol["policy_fingerprint"] = policy_fingerprint(pol)
        pf = L.WORK / "self-policy.approved-1.json"
        if not pf.exists():
            pf.write_text(json.dumps(pol, ensure_ascii=False, indent=1), encoding="utf-8")
            code, o, e = L.cli("policy-register", "--file", pf, "--registry", reg)
            st.write(o or e)
        obs.write_text(
            json.dumps(
                {
                    "available": True,
                    "reference": pol["source_reference"]["reference"],
                    "sha256": sha,
                    "policy_id": pol["policy_id"],
                    "policy_version": "approved-1",
                }
            ),
            encoding="utf-8",
        )
    st.markdown("**실행 한도 (승인 범위)**")
    c1, c2, c3 = st.columns(3)
    llm = c1.number_input("LLM 호출 상한", 1, 5000, 40)
    emb = c2.number_input("임베딩 호출 상한", 1, 20000, 72)
    usd = c3.number_input("비용 상한 USD", 0.01, 100.0, 0.65)
    exp_h = st.number_input("승인 유효 시간(시간)", 1, 24, 6)
    pname = st.text_input("계획 이름", f"plan-{datetime.now():%m%d-%H%M}")
    if st.button("1) 계획 생성(무료)"):
        lim = L.WORK / "plans" / f"{pname}.limits.yaml"
        lim.write_text(
            yaml.safe_dump(
                {
                    "max_llm_calls": int(llm),
                    "max_embedding_calls": int(emb),
                    "max_cost_usd": float(usd),
                }
            ),
            encoding="utf-8",
        )
        plan = L.WORK / "plans" / f"{pname}.json"
        code, o, e = L.cli(
            "competition-plan",
            "--exam",
            ex,
            "--bank",
            bank,
            "--gold-review",
            review,
            "--authority",
            auth,
            "--target",
            tg,
            "--registry",
            reg,
            "--policy-id",
            "self-diagnostic-proxy",
            "--policy-version",
            "approved-1",
            "--observation",
            obs,
            "--limits-config",
            lim,
            "--repeats",
            1,
            "--out",
            plan,
        )
        (st.success if code == 0 else st.error)(o or e)
        if code == 0:
            fp = json.loads(o.splitlines()[-1])["subject_fingerprint"]
            st.session_state["plan"] = str(plan)
            st.session_state["plan_fp"] = fp
    plan = st.session_state.get("plan")
    if plan:
        st.write("계획:", Path(plan).name, "· subject", st.session_state["plan_fp"][:12])
        who = st.text_input("실행 승인자", approver)
        ok = st.checkbox("위 한도·대상·시험지로 실제 유료 API 평가 실행을 승인합니다(본인 승인)")
        if ok and who and st.button("2) 승인 기록 + Preflight(무료)"):
            ap = Path(plan).with_suffix(".approval.json")
            ap.write_text(
                json.dumps(
                    {
                        "approval_version": 1,
                        "approval_context": "TEAM_ATTESTATION",
                        "approver": who,
                        "approved_at": now_iso(),
                        "expires_at": now_iso(exp_h),
                        "purpose": "COMPETITION_SELF_EVALUATION",
                        "subject_fingerprint": st.session_state["plan_fp"],
                        "limits": {
                            "max_llm_calls": int(llm),
                            "max_embedding_calls": int(emb),
                            "max_cost_usd": float(usd),
                        },
                        "provider_limits_confirmed": True,
                    },
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
            code, o, e = L.cli(
                "competition-preflight",
                "--plan",
                plan,
                "--approval",
                ap,
                "--out",
                Path(plan).with_suffix(".preflight.json"),
            )
            if o.startswith("{"):
                pre = json.loads(o)
                bad = [(c["check"], c["status"]) for c in pre["checks"] if c["status"] != "PASS"]
                st.write(
                    "PASS 아님:",
                    bad,
                    "(credentials_present 와 일반 real_adapter_and_runtime_guard 만이면 정상)",
                )
                st.session_state["approval"] = str(ap)
            else:
                st.error(o or e)
        if st.session_state.get("approval"):
            st.markdown("**API 키** (저장하지 않음)")
            key = st.text_input("OPENAI_API_KEY", type="password")
            envf = st.text_input(".env 경로에서 OPENAI_API_KEY 만 읽기 (선택)", "")
            rname = st.text_input("run 이름(새 이름만)", f"run-{datetime.now():%m%d-%H%M}")
            if st.button("3) 실행 시작 (유료 호출)"):
                if envf and not key:
                    for line in Path(envf).read_text(encoding="utf-8").splitlines():
                        if line.strip().startswith("OPENAI_API_KEY="):
                            key = line.split("=", 1)[1].strip().strip("\"'")
                run_dir = L.WORK / "runs" / L.safe_name(rname)
                if run_dir.exists() or not key:
                    st.error("run 폴더가 이미 있거나 키가 없습니다.")
                else:
                    env = dict(os.environ, OPENAI_API_KEY=key, PYTHON_DOTENV_DISABLED="1")
                    log = open(L.WORK / "logs" / f"{L.safe_name(rname)}.log", "w", encoding="utf-8")
                    pr = subprocess.Popen(
                        [
                            sys.executable,
                            "-E",
                            "-B",
                            "-X",
                            "utf8",
                            "-u",
                            str(L.CLI),
                            "competition-run",
                            "--plan",
                            plan,
                            "--approval",
                            st.session_state["approval"],
                            "--out",
                            str(run_dir),
                            "--approve-paid",
                        ],
                        env=env,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        cwd=str(L.ROOT),
                    )
                    key = None
                    env = None
                    (run_dir.parent / f"{run_dir.name}.meta.json").write_text(
                        json.dumps({"plan": plan, "pid": pr.pid}), encoding="utf-8"
                    )
                    st.session_state["run_dir"] = str(run_dir)
                    st.success(f"실행 시작 pid {pr.pid} → '실행 진행률' 메뉴")

elif page == "실행 진행률":
    st.title("실행 진행률")
    runs = [p for p in files("runs", "*") if p.is_dir()]
    if not runs:
        st.info("run 없음")
        st.stop()
    rd = st.selectbox("run", runs, format_func=lambda p: p.name)
    meta = (
        json.loads((rd.parent / f"{rd.name}.meta.json").read_text(encoding="utf-8"))
        if (rd.parent / f"{rd.name}.meta.json").exists()
        else {}
    )
    planned = (
        json.loads(Path(meta["plan"]).read_text(encoding="utf-8"))["total_runs"]
        if meta.get("plan")
        else 0
    )
    pg = L.run_progress(rd, planned)
    st.progress(
        min(1.0, pg["done"] / planned) if planned else 0.0, text=f"{pg['done']}/{planned}문항"
    )
    st.json(pg["budget"] or {})
    if st.button("새로고침"):
        st.rerun()
    if st.button("안전 중단 요청"):
        st.write(L.cli("competition-stop", "--run", rd)[1])
    lg = L.WORK / "logs" / f"{rd.name}.log"
    if lg.exists():
        st.code(
            "\n".join(lg.read_text(encoding="utf-8", errors="replace").splitlines()[-8:])[-1500:]
        )

elif page in ("성적표", "오답 분석", "결과 내보내기"):
    st.title(page)
    runs = [p for p in files("runs", "*") if p.is_dir() and (p / "results.sqlite").exists()]
    if not runs:
        st.info("결과가 있는 run 이 없습니다.")
        st.stop()
    rd = st.selectbox("run", runs, format_func=lambda p: p.name)
    rows = L.load_results(rd)
    nr = L.numeric_rescore(rows)
    if page == "성적표":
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
            "auto_grade/answer_proxy 는 문자열 일치 근사(REVIEW_REQUIRED 포함)입니다. 수치 재채점은 단순 수치 사양 문항에만 유효하고 복합 추론은 사람이 사실·조건·결론별로 검수해야 합니다."
        )
        meta_p = rd.parent / f"{rd.name}.meta.json"
        if meta_p.exists():
            exam, qmeta = L.exam_info(json.loads(meta_p.read_text(encoding="utf-8"))["plan"])
            sel = exam.get("selection") or {}
            st.subheader("시험 구성 · 유형/난이도별 성능")
            st.write(
                f"시험 모드: `{sel.get('mode')}` · 요청 {sel.get('requested')}문항 · 프로필: `{sel.get('profile', '미적용(smoke 또는 프로필 정보 없음)')}`"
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
                "강의(1~15강)별 성적은 문항에 강의 태그가 붙어 있지 않아 제공하지 않습니다(프로필의 유형·난이도 배분 기준으로만 해석). 표본이 작거나 유형이 편중되면 해석에 주의하세요."
            )
    elif page == "오답 분석":
        bad = [
            r
            for r in rows
            if r["status"] != "answered"
            or r["abstained"]
            or not r["strict_gold_evidence"]
            or nr.get(r["qid"]) not in (None, "MATCH_NUMERIC_STRICT")
        ]
        st.write(f"확인 필요 {len(bad)}건 (실행 실패 · 거부 · 근거 불충족 · 수치 불일치)")
        for r in bad:
            with st.expander(f"{r['qid']} · {r['status']} · {nr.get(r['qid']) or r['auto_grade']}"):
                st.write("질문:", r["question"])
                st.write("답변:", r["answer"])
                st.write("Gold:", r["gold_answer"])
                st.write("인용:", r["evidence"], "· 진단:", r["diagnosis"])
        st.caption("trace 가 없는 항목의 검색/생성 원인은 확정하지 않습니다(NOT_OBSERVED).")
    else:
        plans = [
            p
            for p in files("plans", "*.json")
            if not p.name.endswith((".limits.yaml", ".approval.json", ".preflight.json"))
        ]
        meta = rd.parent / f"{rd.name}.meta.json"
        plan = json.loads(meta.read_text(encoding="utf-8"))["plan"] if meta.exists() else None
        lbl = st.text_input("내보낼 라벨(구성 이름)", rd.name)
        if plan and st.button("공통 형식으로 내보내기"):
            out = L.WORK / "exports" / f"{L.safe_name(lbl)}.eval-lab-result.json"
            if out.exists():
                st.error("같은 이름의 내보내기가 이미 있습니다(덮어쓰지 않음).")
            else:
                doc = L.export_result(plan, rd, out, lbl)
                st.success(f"{out} · 완료여부 {doc['complete']}")
                st.download_button("다운로드", out.read_bytes(), file_name=out.name)
        if plan and st.button("competition-report 생성"):
            out = L.WORK / "exports" / f"{rd.name}-report"
            code, o, e = L.cli("competition-report", "--plan", plan, "--run", rd, "--out", out)
            st.write(f"리포트: {out}" if code == 0 else (o or e)[-400:])

elif page == "구성별 성능 비교":
    st.title("구성별 성능 비교")
    up = st.file_uploader(
        "다른 팀원이 내보낸 결과(.eval-lab-result.json)", accept_multiple_files=True
    )
    local = st.multiselect(
        "내 내보내기", [p.name for p in files("exports", "*.eval-lab-result.json")]
    )
    docs = [json.loads(u.read().decode("utf-8")) for u in up] + [
        json.loads((L.WORK / "exports" / n).read_text(encoding="utf-8")) for n in local
    ]
    allow = st.checkbox("코퍼스/색인이 다른 구성도 참고용으로 비교")
    if docs:
        ok, why = L.comparability(docs, allow)
        if ok:
            st.success("동일 시험 조건 확인됨(시험지·Gold·정책·반복·완료 여부)")
            st.dataframe(pd.DataFrame(L.compare_table(docs)), width="stretch", hide_index=True)
            for key, title in (("type", "유형별"), ("difficulty", "난이도별")):
                cb = L.compare_breakdown(docs, key)
                if any(k != "(없음)" for k in cb):
                    st.write(f"**{title} 비교** (근거 충족 / 수치 일치 / 입력 토큰 합, 문항 수)")
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "구분": k,
                                    **{
                                        lb: f"ev {v['evidence_ok']}/{v['n']} · num {v['numeric_match']} · tok {v['input_tokens']}"
                                        for lb, v in per.items()
                                    },
                                }
                                for k, per in cb.items()
                            ]
                        ),
                        width="stretch",
                        hide_index=True,
                    )
            st.caption(
                "프로필 정보는 내보내기의 exam_selection 에 들어 있고, 같은 시험지끼리만 비교됩니다. 이전 버전 내보내기에는 유형/난이도 필드가 없을 수 있습니다."
            )
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "구성": d["label"],
                            "SHA": d["conditions"]["code_sha"][:8],
                            "config": d["conditions"]["config_fingerprint"][:10],
                            "chunks": d["conditions"]["chunks_sha256"][:8],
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
