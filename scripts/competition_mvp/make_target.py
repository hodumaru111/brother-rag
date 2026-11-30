"""Generate a LOCAL target YAML for YOUR RAG checkout (no secrets, no hard-coded paths).

Pins code SHA, config fingerprint, chunk/index/manifest hashes. Review the output, then fill the human-approval fields.

Example (PowerShell):
  .venv\\Scripts\\python.exe scripts\\competition_mvp\\make_target.py --label MYRAG --repo C:\\path\\to\\rag --python C:\\path\\to\\rag\\.venv\\Scripts\\python.exe
    --config C:\\path\\to\\rag\\configs\\experiments\\X.yaml --out target.yaml [--extra-site-packages DIR --hf-cache DIR]
Run it with the RAG repo's own Python (so load_config sees that repo's brag package):
  <rag python> scripts\\competition_mvp\\make_target.py --repo ... (needs PyYAML; the script imports brag from --repo/src)
"""

import argparse
import glob
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def git(repo, *args):
    r = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8"
    )
    return r.returncode, r.stdout.strip()


def reranker_assets(hf_cache, model_id):
    """Record the cached model snapshot (revision + content fingerprint). No download, no model load.

    HF hub cache layout: models--ORG--NAME/{refs/main, snapshots/<rev>/...}. LFS blobs are named by their sha256,
    so the symlink/blob name is a content hash. Anything we cannot verify is reported as unverified, not guessed.
    """
    base = Path(hf_cache) / ("models--" + model_id.replace("/", "--"))
    info = {
        "model_id": model_id,
        "revision": None,
        "snapshot_fingerprint": None,
        "files": 0,
        "verified": False,
        "note": "revision is resolved from refs/main (what a local_files_only load uses); the actually loaded revision is not re-verified here",
    }
    ref = base / "refs" / "main"
    if not ref.exists() or not (base / "snapshots").exists():
        info["note"] = "model cache not found at --hf-cache (unverified)"
        return info
    rev = ref.read_text(encoding="utf-8").strip()
    snap = base / "snapshots" / rev
    if not snap.exists():
        info["note"] = "refs/main points to a snapshot that is not in the cache (unverified)"
        return info
    entries, ok = [], True
    for p in sorted(x for x in snap.rglob("*") if x.is_file() or x.is_symlink()):
        name = p.resolve().name
        if len(name) == 64 and all(c in "0123456789abcdef" for c in name):
            digest = name
        elif p.stat().st_size < 100 * 1024 * 1024:
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            digest, ok = None, False
        entries.append([str(p.relative_to(snap)).replace("\\", "/"), digest])
    info.update(
        revision=rev,
        files=len(entries),
        verified=ok,
        snapshot_fingerprint=hashlib.sha256(
            json.dumps(entries, sort_keys=True).encode()
        ).hexdigest(),
    )
    return info


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--label", required=True)
    a.add_argument("--repo", required=True)
    a.add_argument("--python", required=True)
    a.add_argument("--config", required=True)
    a.add_argument("--out", required=True)
    a.add_argument(
        "--extra-site-packages",
        help="dir with torch/sentence-transformers if the RAG python lacks them",
    )
    a.add_argument(
        "--hf-cache", help="offline HuggingFace hub cache dir (local cross-encoder weights)"
    )
    a.add_argument("--timeout-s", type=int, default=60)
    a.add_argument(
        "--http-module",
        default="httpx2",
        choices=["httpx", "httpx2"],
        help="SDK transport module of the RAG env",
    )
    a.add_argument(
        "--template", default=str(Path(__file__).parent / "configs" / "local-target.TEMPLATE.yaml")
    )
    args = a.parse_args()
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    repo = Path(args.repo).resolve()
    sys.path.insert(0, str(repo / "src"))
    if args.extra_site_packages:
        sys.path.append(args.extra_site_packages)
    import yaml

    from brag.config import load_config

    cfg_path = Path(args.config)
    if not cfg_path.is_absolute() and not cfg_path.exists():
        cfg_path = repo / args.config
    cfg_path = cfg_path.resolve()
    code, dirty = git(
        repo, "status", "--porcelain", "--untracked-files=all", "--", "src/brag", "configs"
    )
    if code or dirty:
        raise SystemExit(
            "[중단] 이 저장소에 커밋하지 않은 변경이 있습니다(src/brag, configs). 변경을 커밋하거나 되돌린 뒤 다시 실행하세요. "
            "미커밋 구성을 깨끗한 커밋 SHA 의 결과로 기록하지 않기 위해서입니다.\n" + dirty[:600]
        )
    cfg = load_config(str(cfg_path))
    fp = hashlib.sha256(
        json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    chunks = repo / cfg["data"]["chunks"] if "data" in cfg and "chunks" in cfg["data"] else None
    index_dir = (
        repo / cfg["data"]["index_dir"] if "data" in cfg and "index_dir" in cfg["data"] else None
    )
    if not (chunks and chunks.exists() and index_dir and index_dir.exists()):
        raise SystemExit(
            "config data.chunks / data.index_dir not found under --repo. Place Corpus/Index there first."
        )
    meta = index_dir / "index_meta.json"
    if not meta.exists():
        raise SystemExit(
            f"[중단] 색인 메타데이터 파일이 없습니다: {meta}\n"
            "색인 폴더에는 index_meta.json 과 vector_batch_*.json 이 함께 있어야 합니다. "
            "팀 공유 경로의 색인 폴더를 통째로 복사하거나, 해당 색인을 만든 사람에게 파일을 요청하세요(여기서 새로 만들지 않습니다)."
        )
    manifest = repo / "data" / "manifest.json"
    if not manifest.exists():
        raise SystemExit(f"[중단] 문서 목록 파일이 없습니다: {manifest} (data/manifest.json)")
    assets = {
        str(manifest): sha(manifest),
        str(chunks): sha(chunks),
        str(cfg_path): sha(cfg_path),
    }
    for f in sorted(glob.glob(str(index_dir / "*.json"))):
        assets[f] = sha(f)
    t = yaml.safe_load(Path(args.template).read_text(encoding="utf-8"))
    t.update(
        label=args.label,
        repo=str(repo),
        python=args.python,
        config=str(cfg_path),
        code_sha=git(repo, "rev-parse", "HEAD")[1],
        git_clean=True,
        chunks_sha256=sha(chunks),
        chunking_version="chunks-sha256:" + sha(chunks),
        index_version="index-meta-sha256:" + sha(meta),
        config_fingerprint=fp,
        assets=assets,
        corpus_manifest_path=str(manifest),
        chunks_path=str(chunks),
        timeout_s=args.timeout_s,
        http_transport_module=args.http_module,
    )
    t["models"] = ["gpt-6-luna", "text-embedding-3-small"]
    if args.hf_cache:
        t["worker_env"] = {"HF_HUB_CACHE": args.hf_cache, "HF_HUB_OFFLINE": "1"}
    if args.extra_site_packages:
        t["extra_sys_path"] = [args.extra_site_packages]
    lr = ((cfg.get("optimization") or {}).get("local_rerank")) or {}
    if lr.get("enabled"):
        if args.hf_cache:
            t["reranker_assets"] = reranker_assets(args.hf_cache, lr["model"])
        else:
            t["reranker_assets"] = {
                "model_id": lr["model"],
                "revision": None,
                "verified": False,
                "note": "--hf-cache not given (unverified)",
            }
        print(
            "local reranker:",
            t["reranker_assets"]["model_id"],
            "| revision:",
            t["reranker_assets"].get("revision"),
            "| verified:",
            t["reranker_assets"]["verified"],
        )
    Path(args.out).write_text(
        yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    print(
        "wrote",
        args.out,
        "| assets pinned:",
        len(assets),
        "| config fp:",
        fp[:12],
        "| code sha:",
        t["code_sha"][:8],
    )
    print(
        "NEXT: fill self_evaluation_approved / official_evaluation_inactive / checked_at / valid_until / prices.*.verified by a human (operator-accepted estimate allowed, see QUICK_START)."
    )


if __name__ == "__main__":
    main()
