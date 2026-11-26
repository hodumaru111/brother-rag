"""오프라인 진단용 평가셋 프로필(경로 하드코딩 없음). 데이터 패키지 tools/bm25_compare.py 의 작성자 PC 경로 대신 사용한다.

- 저장소 파일(DEV30·DEV_PUBLIC10)은 저장소 기준 상대 경로, 그 밖의 파일은 평가셋 폴더(--eval-dir 또는 AF_EVAL_DIR, 기본 $AF_WORK/evalsets)에서 찾는다.
- MOCK100 은 비공개 평가표 CSV(AF_MOCK100_CSV)만 읽는다(공유 패키지에 넣지 않음).
- 파일마다 기준 SHA-256 을 대조한다. 다르면 평가셋이 달라 결과를 직접 비교할 수 없으므로 멈춘다.
- 프로필: P44 = DEV30 정답형 27 + DEV_PUBLIC10 8 + DRAFT10 9 (B 임시 프로필), P185 = 기존 185문항(전체 파일 필요).
사용: python -m af_ultimate.evalsets check [--profile P44] [--eval-dir DIR]
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")

# share: repo(저장소에 이미 있음) / team_package(팀 평가셋 패키지로 전달) / restricted(전달하지 않음, 보유자만) / private(비공개 평가표)
SETS = {
    "DEV30": dict(file="eval/dev_team.jsonl", root="repo", kind="selection", share="repo",
                  sha256="ac2e9ef1ce7cc8fb", expect=27),
    "DEV_PUBLIC10": dict(file="eval/dev_public.jsonl", root="repo", kind="selection", share="repo",
                         sha256="3dc04e92e27ef959", expect=8),
    "DRAFT10": dict(file="dev_team_add10_issue49.draft.jsonl", root="evaldir", kind="selection",
                    share="team_package", sha256="0809675ca2177425", expect=9),
    "SPLIT_T007_T022": dict(file="diag_set.jsonl", root="evaldir", kind="selection",
                            share="restricted", sha256="576b098607487593", expect=7),
    "TAG_PROBES": dict(file="tagging_probe_questions.jsonl", root="evaldir", kind="selection",
                       share="restricted", sha256="f8cf192a82e04d5d", expect=20),
    "MOCK100": dict(file="mock100.csv", root="mock100", kind="selection", share="private",
                    sha256=None, expect=90),
    "OPUS_HOLDOUT15": dict(file="OPUS_HOLDOUT_15.draft.jsonl", root="evaldir",
                           kind="consumed_holdout", share="restricted", sha256="e54b7275e0ac885c", expect=15),
    "V4_HOLDOUT_B": dict(file="V4_HOLDOUT_B.draft.jsonl", root="evaldir", kind="consumed_holdout",
                         share="restricted", sha256="04cd70c3f861f10c", expect=9),
}  # fmt: skip
PROFILES = {
    "P44": ["DEV30", "DEV_PUBLIC10", "DRAFT10"],
    "P185": ["DEV30", "DEV_PUBLIC10", "DRAFT10", "SPLIT_T007_T022", "TAG_PROBES", "MOCK100",
             "OPUS_HOLDOUT15", "V4_HOLDOUT_B"],
}  # fmt: skip
CAT = {
    "기능·사양": "spec",
    "설정·오류": "howto",
    "모델 구분": "disambiguation",
    "복합·예외": "compound",
}


class EvalSetError(RuntimeError):
    pass


def profile_name(profile: str | None = None) -> str:
    p = profile or os.environ.get("AF_EVAL_PROFILE") or "P185"
    if p not in PROFILES:
        raise EvalSetError(f"알 수 없는 평가 프로필 {p!r} (가능: {', '.join(PROFILES)})")
    return p


def eval_dir(d: str | Path | None = None) -> Path:
    return Path(d or os.environ.get("AF_EVAL_DIR") or WORK / "evalsets")


def path_of(name: str, d: Path) -> Path | None:
    s = SETS[name]
    if s["root"] == "repo":
        return REPO / s["file"]
    if s["root"] == "mock100":
        v = os.environ.get("AF_MOCK100_CSV")
        return Path(v) if v else None
    return d / s["file"]


def sha16(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def check(profile: str | None = None, d: str | Path | None = None) -> dict:
    """평가 시작 전 점검: 누락·해시 불일치 파일을 모두 모아 돌려준다(예외 없음)."""
    prof, d = profile_name(profile), eval_dir(d)
    res = {"profile": prof, "eval_dir": str(d), "sets": {}, "missing": [], "sha_mismatch": []}
    for n in PROFILES[prof]:
        s, p = SETS[n], path_of(n, d)
        row = {"file": s["file"], "share": s["share"], "expect_items": s["expect"]}
        if p is None or not p.is_file():
            row["status"] = "MISSING"
            res["missing"].append(
                f"{n}: {s['file']}"
                + (" (AF_MOCK100_CSV 로 지정)" if s["root"] == "mock100" else "")
            )
        else:
            row["sha256_16"] = sha16(p)
            if s["sha256"] and row["sha256_16"] != s["sha256"]:
                row["status"] = "SHA_MISMATCH"
                res["sha_mismatch"].append(f"{n}: 기대 {s['sha256']} 실제 {row['sha256_16']}")
            else:
                row["status"] = "OK" if s["sha256"] else "OK(기준 해시 미등록)"
        res["sets"][n] = row
    res["ok"] = not res["missing"] and not res["sha_mismatch"]
    return res


def _require(profile, d):
    r = check(profile, d)
    if not r["ok"]:
        msg = [f"평가 프로필 {r['profile']} 을 시작할 수 없습니다 (평가셋 폴더 {r['eval_dir']})."]
        msg += [f"  누락: {x}" for x in r["missing"]] + [
            f"  해시 불일치: {x}" for x in r["sha_mismatch"]
        ]
        if r["profile"] == "P185":
            msg.append("  → 공유 가능한 프로필은 AF_EVAL_PROFILE=P44 (DRAFT10 은 팀 평가셋 패키지)")
        raise EvalSetError("\n".join(msg))
    return r


def _jsonl(p):
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def _items_jsonl(p, label):
    return [
        {"set": label, "qid": r["qid"], "question": r["question"],
         "groups": [[(g["document_id"], g["page"])] for g in r["gold_evidence"]]}
        for r in _jsonl(p)
        if r.get("answerable", True) and r.get("gold_evidence")
    ]  # fmt: skip


def _items_mock100(p):
    items = []
    for r in csv.DictReader(open(p, encoding="utf-8-sig")):
        if r["유형"] == "근거 없음" or not r["기대 근거"].strip():
            continue
        groups = []
        for grp in r["기대 근거"].split(" + "):
            alts = [
                ("inkjet_ko" if dd == "잉크젯" else "laser_ko", int(pg))
                for dd, pg in re.findall(r"(잉크젯|레이저) (\d+)쪽", grp)
            ]
            if alts:
                groups.append(alts)
        if groups:
            items.append(
                {"set": "MOCK100", "qid": r["문항"], "question": r["질문"], "groups": groups}
            )
    return items


def load_items(profile: str | None = None, d: str | Path | None = None):
    """(items, SETKIND) — 기존 capture.load_items 와 같은 형식. 항목 수가 기준과 다르면 멈춘다."""
    r = _require(profile, d)
    dd = eval_dir(d)
    items = []
    for n in PROFILES[r["profile"]]:
        p = path_of(n, dd)
        got = _items_mock100(p) if n == "MOCK100" else _items_jsonl(p, n)
        if len(got) != SETS[n]["expect"]:
            raise EvalSetError(
                f"{n}: 평가 가능 문항 {len(got)}개 (기준 {SETS[n]['expect']}) — 평가셋이 다릅니다"
            )
        items += got
    return items, {n: SETS[n]["kind"] for n in PROFILES[r["profile"]]}


def load_meta(profile: str | None = None, d: str | Path | None = None) -> dict:
    """{(set, qid): {cat, facts}} — 기존 ablate.load_meta 와 같은 형식(조립기에는 전달하지 않음)."""
    r = _require(profile, d)
    dd, kf = eval_dir(d), {}
    for n in PROFILES[r["profile"]]:
        p = path_of(n, dd)
        if n == "MOCK100":
            for x in csv.DictReader(open(p, encoding="utf-8-sig")):
                kf[(n, x["문항"])] = {
                    "cat": CAT.get(x["유형"], "no_evidence"),
                    "facts": [f.strip() for f in x["핵심 사실"].split(" / ") if f.strip()],
                }
        else:
            for x in _jsonl(p):
                kf[(n, x["qid"])] = {"cat": x["category"], "facts": x.get("key_facts") or []}
    return kf


def items_digest(items) -> str:
    """포함 문항 목록 해시(set:qid 정렬). 다르면 run 간 직접 비교 금지."""
    return hashlib.sha256(
        "\n".join(sorted(f"{i['set']}:{i['qid']}" for i in items)).encode()
    ).hexdigest()[:16]


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(description="평가셋 프로필 점검")
    ap.add_argument("cmd", choices=["check"])
    ap.add_argument("--profile")
    ap.add_argument("--eval-dir")
    a = ap.parse_args(argv)
    r = check(a.profile, a.eval_dir)
    if r["ok"]:
        items, _ = load_items(a.profile, a.eval_dir)
        r["items"], r["items_digest"] = len(items), items_digest(items)
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0 if r["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
