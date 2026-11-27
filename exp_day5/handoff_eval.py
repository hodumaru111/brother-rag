"""Day-5 독립 평가 인계 도구 (B 용): 환경 점검 → 구성별 독립 실행 → API 변환 → 지표 보고. 로컬 절대 경로 없음(저장소 루트 기준).

    python -m exp_day5.handoff_eval check                         # API 0: SHA256·경로·설정 점검
    python -m exp_day5.handoff_eval run --arms BASE F1 F2 --sets max30 c dev30 --draws 2 --out runs/handoff --env-file .env
    python -m exp_day5.handoff_eval report --out runs/handoff --env-file .env   # 의미 채점(캐시 재사용) + 결과 JSON

- 회차(draw)마다 별도 brag.run 호출(새 파이프라인·새 프로세스 상태, 응답 캐시 꺼짐)이라 서로 독립이다.
- 구성: BASE(D3+v13) / REASON(+결정론 추론) / F1(v16·겹친 줄 제거·추론·각주, prepend) / F2(F1 + after3). 설정은 configs/experiments/HANDOFF_*.yaml.
- 평가셋: max30(eval/day5_dev_v3.jsonl) · c(보류 8문항) · b(보류 14문항, 일부는 개발 중 열람) · dev30(eval/dev_team.jsonl).
- 점수는 내부 대리(채점기=생성과 같은 gpt-6-luna, 자기 채점 편향)이며 공식 점수가 아니다. Evidence 는 쪽 AND, API 변환(동반 각주 근거 포함) 기준과 변환 전을 함께 낸다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARMS = {
    "BASE": "configs/experiments/HANDOFF_base.yaml",
    "REASON": "configs/experiments/HANDOFF_reason.yaml",
    "F1": "configs/experiments/HANDOFF_F1.yaml",
    "F2": "configs/experiments/HANDOFF_F2.yaml",
    "F3": "configs/experiments/HANDOFF_F3.yaml",
    "F4": "configs/experiments/HANDOFF_F4.yaml",
}
SUFF_TWIN = {  # A 가 실제로 실행한 설정(로컬 절대 경로 포함) — 값이 같은지 점검용
    "BASE": "configs/experiments/SUFF_d3.yaml",
    "REASON": "configs/experiments/SUFF_reason.yaml",
    "F1": "configs/experiments/SUFF_pdr.yaml",
    "F2": "configs/experiments/SUFF_pdar.yaml",
    "F4": "configs/experiments/SUFF_f4.yaml",
}
SETS = {
    "max30": "eval/day5_dev_v3.jsonl",
    "c": "docs/DAY5_MAX30C_HELDOUT.jsonl",
    "b": "docs/DAY5_MAX30B_HELDOUT.jsonl",
    "dev30": "eval/dev_team.jsonl",
}
CHUNKS = "data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl"
SHA_FILE = "docs/DAY5_SUFFICIENCY_HANDOFF_SHA256.txt"
# 데이터 패키지(BROTHER_RAG_DAY5_PRTR_TEAM_DATA.zip)의 파일은 그쪽 SHA256SUMS 와 같은 값이어야 한다
DATA_SHA = {
    CHUNKS: "d36f9127cc9df1ce16197afef23478032335d4675cacc4d7c13e68fa9a516fc3",
    "data/index.sub400o3ptf_af_bro_v3_d1/index_meta.json": "9740cb558b98fa6cdf6a9fedc744f43905681006deb4d9ef2675fe0c7f037d1f",
    ".cache/day5/build/facts.jsonl": "a8fa1439dc46c348346bb88713506f0cd0cd1f197ef4a5639c040b738b75670f",
}


def sha256(p: Path, text: bool = False) -> str:
    """text=True 는 줄바꿈(CRLF→LF)을 맞춘 뒤 해시한다(Git 체크아웃 줄바꿈 차이 방지). 데이터 파일은 원본 바이트 그대로."""
    data = p.read_bytes()
    if text:
        data = data.replace(bytes([13, 10]), bytes([10]))
    return hashlib.sha256(data).hexdigest()


def load_sha_file() -> dict[str, str]:
    out = {}
    p = ROOT / SHA_FILE
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.strip() and not ln.startswith("#"):
                h, _, name = ln.partition("  ")
                out[name.strip()] = h.strip()
    return out


def cmd_check(_a) -> int:
    from brag.config import load_config

    bad = 0

    def report(ok: bool, msg: str) -> None:
        nonlocal bad
        print(("OK   " if ok else "FAIL ") + msg)
        bad += not ok

    git_files = load_sha_file()
    for name, want in {**DATA_SHA, **git_files}.items():
        p = ROOT / name
        if not p.exists():
            report(False, f"없음: {name}")
        else:
            report(sha256(p, text=name in git_files) == want, f"SHA256 {name}")
    for arm, path in ARMS.items():
        try:
            cfg = load_config(ROOT / path)
        except Exception as e:  # noqa: BLE001
            report(False, f"{arm} 설정 로드 실패: {e}")
            continue
        text = json.dumps(cfg, ensure_ascii=False)
        report(
            ":/" not in text.replace("https://", "").replace("http://", ""), f"{arm} 절대 경로 없음"
        )
        paths = [cfg["data"]["chunks"], cfg["data"].get("index_dir")]
        paths += [
            (cfg["optimization"].get(k) or {}).get("facts") for k in ("relation", "reasoning")
        ]
        for q in [x for x in paths if x]:
            report((ROOT / q).exists(), f"{arm} 경로 존재: {q}")
        twin = SUFF_TWIN.get(arm)
        if (
            twin and (ROOT / twin).exists()
        ):  # A 의 실험 설정(절대 경로)과 해석된 값이 같은지(경로 접두만 제거해 비교)
            other = json.loads(
                json.dumps(load_config(ROOT / twin), ensure_ascii=False).replace(
                    "C:/dev/brag-a-day5-prtr/", ""
                )
            )
            mine = json.loads(text)
            mine.pop("name", None)
            other.pop("name", None)
            report(mine == other, f"{arm} == {Path(twin).stem} (A 실험 설정과 값 동일)")
    for s, path in SETS.items():
        report((ROOT / path).exists(), f"평가셋 {s}: {path}")
    print(
        f"OPENAI_API_KEY: {'설정됨' if os.environ.get('OPENAI_API_KEY') else '없음(.env 를 --env-file 로 주세요)'}"
    )
    print(
        "로컬 리랭커: BAAI/bge-reranker-v2-m3 가 로컬 HF 캐시에 있어야 합니다(HF_HUB_OFFLINE=1, 실행 중 내려받지 않음)."
    )
    print("통과" if not bad else f"실패 {bad}건 — 평가를 시작하지 마세요")
    return 1 if bad else 0


def find_run_dir(d: Path) -> Path:
    return next(p for p in sorted(d.iterdir()) if p.is_dir() and (p / "records.jsonl").exists())


def convert_run(run_dir: Path, out: Path, api_cfg: dict, store) -> int:
    """brag.run 산출을 실제 API 변환(convert.to_response)에 통과시켜 out/plain(동반 근거 끔)·out/api(켬) 기록을 만든다. 생성 호출 0."""
    from .api_replay import api_record

    recs = [
        json.loads(x)
        for x in (run_dir / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    for kind, companion in (("plain", False), ("api", True)):
        (out / kind).mkdir(parents=True, exist_ok=True)
        with (out / kind / "records.jsonl").open("w", encoding="utf-8") as f:
            for r in recs:
                rec, _resp, _ = api_record(r, api_cfg, store, companion=companion, attach=False)
                f.write(json.dumps(rec, ensure_ascii=False) + chr(10))
    (out / "run_dir.txt").write_text(str(run_dir), encoding="utf-8")
    return len(recs)


def cmd_run(a) -> int:
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from brag.app.convert import to_response  # noqa: F401  (임포트 점검)
    from brag.config import load_config
    from brag.generate.store import ChunkStore
    from brag.run import run

    api_cfg = load_config(ROOT / "configs/base.yaml")["api"]
    store = ChunkStore.from_jsonl(ROOT / CHUNKS)
    only = [q for q in (a.only or "").split(",") if q]
    for arm in a.arms:
        for s in a.sets:
            label, eval_path = set_label(s, only), ROOT / SETS[s]
            if only:  # 지정한 문항만 새 평가 파일로 만들어 실행한다(전체 평가셋 결과와 디렉터리가 분리된다)
                eval_path = write_only_eval(Path(a.out) / arm / label, ROOT / SETS[s], only)
            for k in range(1, a.draws + 1):
                out = Path(a.out) / arm / label / f"d{k}"
                if (out / "api" / "records.jsonl").exists():
                    print(f"건너뜀(완료): {arm}/{label}/d{k}")
                    continue
                if a.dry_run:
                    print(f"[dry-run] {arm}/{label}/d{k}: brag.run {ARMS[arm]} {eval_path} → {out}")
                    continue
                run_dir = Path(run(str(ROOT / ARMS[arm]), str(eval_path), str(out / "raw")))
                n_rec = convert_run(run_dir, out, api_cfg, store)
                print(f"완료: {arm}/{label}/d{k} ({n_rec}문항) → {run_dir}")
    return 0


def set_label(s: str, only: list[str]) -> str:
    """부분 문항 실행은 평가셋 이름에 '@only-<해시>' 를 붙여 전체 실행 결과와 섞이지 않게 한다."""
    if not only:
        return s
    return f"{s}@only-{hashlib.sha1(','.join(sorted(only)).encode()).hexdigest()[:6]}"


def write_only_eval(dest: Path, eval_path: Path, only: list[str]) -> Path:
    rows = [ln for ln in eval_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    keep = [ln for ln in rows if json.loads(ln)["qid"] in set(only)]
    missing = set(only) - {json.loads(ln)["qid"] for ln in keep}
    if missing:
        raise SystemExit(f"평가셋에 없는 qid: {sorted(missing)}")
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / "eval_only.jsonl"
    out.write_text(chr(10).join(keep) + chr(10), encoding="utf-8")
    (dest / "only.txt").write_text(",".join(sorted(only)), encoding="utf-8")
    return out


def reason_stats(raw_dirs: list[Path]) -> dict:
    n = applied = 0
    why: dict[str, int] = {}
    for d in raw_dirs:
        tf = d / "trace.jsonl"
        if not tf.exists():
            continue
        for ln in tf.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            rs = json.loads(ln).get("reason")
            if rs is None:
                continue
            n += 1
            if rs.get("applicable"):
                applied += 1
            else:
                why[rs.get("reason", "?")] = why.get(rs.get("reason", "?"), 0) + 1
    return {"asked": n, "applied": applied, "fallback": why} if n else {}


def cmd_report(a) -> int:
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .final_table import summarize
    from .llm_grade import Grader
    from .suff_audit import load_eval

    g = Grader("configs/base.yaml", Path(a.cache), 6)
    result = {
        "env": {
            "git_sha": subprocess.run(
                ["git", "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True, cwd=ROOT
            ).stdout.strip(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "grader": "gpt-6-luna (exp_day5/llm_grade.py, 생성과 같은 모델: 자기 채점 편향)",
            "note": "내부 대리 점수, 공식 점수 아님. Evidence=쪽 AND. 부당거부/정상거부/거짓답은 회차 평균 건수.",
        },
        "results": {},
    }
    base = Path(a.out)
    print(
        f"{'구성/평가셋':22}{'회':>2}{'n':>4}{'Answer':>7}{'E변환전':>7}{'E_API':>6}{'Comp':>6}{'최저점':>6}{'부당':>5}{'정상':>5}{'거짓':>5}{'tok/q':>7}{'P95s':>6}"
    )
    for arm in ARMS:
        labels = [
            (d.name, d.name.split("@")[0])
            for d in sorted((base / arm).glob("*"))
            if d.is_dir() and d.name.split("@")[0] in SETS
        ]
        for lab, s in labels:
            ds = sorted((base / arm / lab).glob("d*"))
            ds = [d for d in ds if (d / "api" / "records.jsonl").exists()]
            if not ds:
                continue
            items = load_eval(ROOT / SETS[s])
            only_file = base / arm / lab / "only.txt"
            if only_file.exists():  # 부분 문항 실행: 그 문항만 집계
                keep = set(only_file.read_text(encoding="utf-8").split(","))
                items = {q: it for q, it in items.items() if q in keep}
            plain = summarize(items, g, [d / "plain" for d in ds])
            api = summarize(items, g, [d / "api" for d in ds])
            raws = [
                Path((d / "run_dir.txt").read_text(encoding="utf-8"))
                for d in ds
                if (d / "run_dir.txt").exists()
            ]
            result["results"][f"{arm}/{lab}"] = {
                "runs": len(ds),
                "answer_sem": api["answer_sem"],
                "evidence_before_conversion": plain["evidence"],
                "evidence_api": api["evidence"],
                "composite_api": api["composite"],
                "composite_api_min_of_runs": api["composite_min_of_runs"],
                "unjust_refusal_per_run": api["unjust_refusal_per_run"],
                "normal_refusal_per_run": api["normal_refusal_per_run"],
                "false_answer_per_run": api["false_answer_per_run"],
                "tokens_per_q": api["tokens_per_q"],
                "p95_latency_s": api["p95_latency_s"],
                "draws": api["draws"],
                "reasoning": reason_stats(raws),
            }
            t = api["tokens_per_q"]["total"]
            print(
                f"{arm + '/' + lab:22}{len(ds):2d}{api['n']:4d}{api['answer_sem']:7.3f}{plain['evidence']:7.3f}{api['evidence']:6.3f}"
                f"{api['composite']:6.1f}{api['composite_min_of_runs']:6.1f}{api['unjust_refusal_per_run']:5.1f}"
                f"{api['normal_refusal_per_run']:5.1f}{api['false_answer_per_run']:5.1f}{t:7.0f}{api['p95_latency_s']:6.1f}"
            )
    out = base / "handoff_result.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"채점 호출 비용 ${g.cost:.4f} → {out}")
    return 0


def cmd_g1(a) -> int:
    """G1 로컬 검증(API 0). 후보 run 폴더와(선택) 기준선 run 폴더의 기록·trace 로 점검한다. 기록 없는 항목은 '미검증'."""
    from brag.config import load_config

    from .g1_check import run_g1

    rows, data = run_g1(
        ROOT / SETS[a.set],
        Path(a.run),
        Path(a.base_run) if a.base_run else None,
        Path(a.chunks) if a.chunks else ROOT / CHUNKS,
        Path(a.facts) if a.facts else ROOT / ".cache/day5/build/facts.jsonl",
        load_config(ROOT / "configs/base.yaml")["api"],
    )
    for name, status, detail in rows:
        print(f"[{status:3}] {name}: {detail}")
    cnt = {k: sum(1 for _, s, _ in rows if s == k) for k in ("PASS", "FAIL", "미검증", "정보")}
    print(
        f"G1 요약: PASS {cnt['PASS']} / FAIL {cnt['FAIL']} / 미검증 {cnt['미검증']} / 정보 {cnt['정보']} — FAIL 이 있으면 수정·보류(실제 API 평가 금지), 미검증은 통과가 아니다"
    )
    if a.out:
        Path(a.out).write_text(
            json.dumps({"checks": rows, "data": data}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    return 1 if cnt["FAIL"] else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    r = sub.add_parser("run")
    r.add_argument("--arms", nargs="+", choices=list(ARMS), required=True)
    r.add_argument("--sets", nargs="+", choices=list(SETS), required=True)
    r.add_argument("--draws", type=int, default=2)
    r.add_argument("--out", default="runs/handoff")
    r.add_argument("--env-file")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument(
        "--only",
        help="쉼표로 구분한 qid 만 실행(평가셋 전체 결과와 분리 저장, 같은 명령 재개 가능)",
    )
    g = sub.add_parser("g1", help="G1 로컬 검증(API 0)")
    g.add_argument("--set", choices=list(SETS), required=True)
    g.add_argument("--run", required=True, help="후보 run 폴더(records.jsonl, trace.jsonl)")
    g.add_argument("--base-run", help="기준선 run 폴더(같은 평가셋)")
    g.add_argument("--chunks")
    g.add_argument("--facts")
    g.add_argument("--out")
    p = sub.add_parser("report")
    p.add_argument("--out", default="runs/handoff")
    p.add_argument("--env-file")
    p.add_argument("--cache", default=".cache/suff/grade_cache.jsonl")
    a = ap.parse_args(argv)
    return {"check": cmd_check, "run": cmd_run, "report": cmd_report, "g1": cmd_g1}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
