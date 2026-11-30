"""실제 B 트레이스 패키지의 단계별 필수 사실 존재 여부를 계산해 `real-trace-facts-1` 사이드카를 만든다(무료·오프라인, API 0).

사용:
  set AF_REPO=<af_ultimate 가 있는 읽기 전용 작업 트리>   (예: AF Ultimate V2 worktree — 수정하지 않음)
  set AF_WORK=<그 트리의 .cache/b2-chunk-optimization>   AF_EVAL_PROFILE=P44
  python scripts/real_trace_facts.py --package <B_PR123_125_TRACE_PKG.zip> --out <사이드카.json> [--expect-sha <SHA-256>]

- 본문은 AF 도구(`trace_pkg_audit.Ctx`)가 기존 청크·근거 전용 단위(ID)로 연결한다. 본문을 못 찾은 ID 는 unresolved 로 세고 사실 미회수로 세지 않는다.
- 출력에는 청크 본문·질문 본문·Gold 사실 본문이 없다(개수·위치 색인만). 원본 ZIP 은 읽기만 한다.
- 출처(provenance): 패키지 SHA-256, AF 소스 위치·git HEAD·미커밋 여부·핵심 파일 SHA-256, 평가 프로필 digest 를 기록한다."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

FORMAT = "real-trace-facts-1"
CTX = "af_ultimate_context(최종 선택·조립)"
PRE = "retrieved_context(검색 상위, 조립 전)"
AF_FILES = ("trace_pkg_audit.py", "relidx.py", "evalsets.py", "structure.py", "assembler.py")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(repo, *args):
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--package", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--expect-sha")
    ap.add_argument(
        "--a-sessions", nargs="*", help="A DEV40 세션 폴더(checkpoint.jsonl 이 있는 폴더)"
    )
    ap.add_argument("--a-af-generation", help="세션 밖으로 옮겨진 af_generation 실행 폴더")
    a = ap.parse_args(argv)
    repo = os.environ.get("AF_REPO")
    if not repo or not (Path(repo) / "af_ultimate").is_dir():
        raise SystemExit("AF_REPO(af_ultimate 가 있는 읽기 전용 작업 트리)를 지정하세요")
    pkg = Path(a.package)
    pkg_sha = sha(pkg)
    if a.expect_sha and pkg_sha != a.expect_sha.lower():
        raise SystemExit(f"패키지 SHA-256 불일치: {pkg_sha}")
    out = Path(
        a.out
    ).resolve()  # af_ultimate 가 import 시 작업 폴더를 바꾸므로 먼저 절대 경로로 고정(읽기 전용 AF 트리에 쓰지 않음)
    pkg = pkg.resolve()
    if out.exists():
        raise SystemExit(f"출력이 이미 있습니다(덮어쓰지 않음): {out}")
    sys.path[:0] = [str(Path(repo) / "src"), repo]
    from af_ultimate import evalsets
    from af_ultimate.trace_pkg_audit import Ctx, L, pid

    cx = Ctx()
    items = {i["qid"]: i for i in evalsets.load_items()[0]}
    # 같은 ID 라도 구성(청크 세대)마다 본문이 다르다: AF 쪽 단위(부모 ':0001')와 C0 조각 ':0001' 은 다른 텍스트 → 구성 계열별로 본문 사전을 분리한다.
    # (섞어서 한 사전에 덮어쓰면 AF 근거가 C0 조각으로 바뀌어 사실 회수가 낮게 나온다)
    from brag.generate.store import ChunkStore

    eo, amb = cx.rel.evidence_only_index()
    eo_ok = {k: v for k, v in eo.items() if k not in amb}
    af_by = dict(cx.by)

    def with_store(name):
        p = Path(repo) / "data/processed" / name
        return {**eo_ok, **ChunkStore.from_jsonl(p)._by_id} if p.is_file() else None

    family_by = {
        "AF": af_by,
        "C0": with_store("chunks_sub400o3p_tf.jsonl"),
        "C1": with_store("chunks_c1.jsonl"),
    }
    arm_family = {"C0-121": "C0", "C2-121": "C0", "C1-121": "C1", "C1C2-121": "C1"}

    def stage_blocks(q, pages, pool, pre, final):
        it = items.get(q)
        blocks = {}
        for name, ids in (("pool", pool), ("pre_context", pre), ("final_context", final)):
            units, unres = cx.units(ids)
            m = cx.measure(q, ids) if it else None
            present = (len(cx.meta[q]["facts"]) - len(m["kf_miss"])) if m else None
            blocks[name] = {
                "units": len(ids),
                "unresolved": len(unres),
                "page_hit": any(pid(c) in set(pages) for c in ids),
                "facts_present": present,
                "facts_missing": [cx.meta[q]["facts"].index(f) for f in m["kf_miss"]]
                if m
                else None,
                "chars": m["chars"] if m else None,
            }
        return blocks

    def gold_block(q, pages):
        it = items.get(q)
        return {
            "pages": [f"{d}:p{p}" for d, p in pages],
            "facts_total": len(cx.meta[q]["facts"]) if q in cx.meta else None,
            "answerable": None if it is None else True,
        }

    records = []
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(pkg) as z:
        names = {n for n in z.namelist() if n.endswith("per_question.jsonl")}
        z.extractall(tmp)  # 작업 사본(원본 ZIP 불변)
        for n in sorted(names):
            for r in L(Path(tmp) / n):
                tr, q = r["trace"], r["qid"]
                pages = [(g.split(":")[0], int(g.split(":p")[1])) for g in r["gold_pages"]]
                pool = list(
                    dict.fromkeys(
                        (tr.get("search_ranked_top20") or []) + (tr.get("candidates") or [])
                    )
                )
                rec = {
                    "source": "B_PKG",
                    "source_file": n.split("/")[-1],
                    "arm": "R3-ADAPT-RR" if n.startswith("01") else "AF-U1-LITE-SEL",
                    "qid": q,
                    "set": r["set"],
                    "gold": gold_block(q, pages),
                    "stages": stage_blocks(q, pages, pool, tr.get(PRE) or [], tr.get(CTX) or []),
                    "selected_k": tr.get("selected_k"),
                }
                rec["gold_page_positions_final"] = [
                    n_ for n_, c in enumerate(tr.get(CTX) or [], 1) if pid(c) in set(pages)
                ]
                records.append(rec)
    cx.by = af_by
    if a.a_sessions:  # A 의 DEV40 실측 기록(세션 checkpoint 가 가리키는 기록)
        from af_ultimate.llmops_audit import load_records

        for (arm, q), v in sorted(load_records(a.a_sessions, a.a_af_generation).items()):
            tr, it = v["trace"], items.get(q)
            if it is None:
                continue
            fam = family_by.get(arm_family.get(arm, "AF"))
            if fam is None:
                continue  # 해당 청크 세대 파일 없음 → 기록하지 않음(미측정)
            cx.by = fam
            pages = [tuple(g) for grp in it["groups"] for g in grp]
            final = tr.get("af_ultimate_context") or list(
                dict.fromkeys((tr.get("context") or []) + (tr.get("extra_rows") or []))
            )
            pool = list(
                dict.fromkeys((tr.get("search_ranked") or []) + (tr.get("candidates") or []))
            )
            records.append({
                "source": "A_DEV40", "source_file": v["session"], "arm": arm, "qid": q, "set": it["set"],
                "gold": gold_block(q, pages),
                "stages": stage_blocks(q, pages, pool, tr.get("context") or [], final),
                "selected_k": (tr.get("af_adaptive_k") or {}).get("selected_k"),
                "gold_page_positions_final": [n_ for n_, c in enumerate(final, 1) if pid(c) in set(pages)],
            })  # fmt: skip
    af_files = {
        f: sha(Path(repo) / "af_ultimate" / f)
        for f in AF_FILES
        if (Path(repo) / "af_ultimate" / f).is_file()
    }
    doc = {
        "format": FORMAT,
        "source": {"package_sha256": pkg_sha, "package_bytes": pkg.stat().st_size},
        "generator": {
            "tool": "scripts/real_trace_facts.py",
            "af_repo": str(repo),
            "af_head": git(repo, "rev-parse", "--short", "HEAD"),
            "af_branch": git(repo, "branch", "--show-current"),
            "af_uncommitted_changes": bool(git(repo, "status", "--porcelain")),
            "af_files_sha256": af_files,
            "profile": evalsets.profile_name(),
            "items_digest": evalsets.items_digest(evalsets.load_items()[0]),
        },
        "records": records,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(
        json.dumps(
            {"records": len(records), "package_sha256": pkg_sha, "out": str(out)},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
