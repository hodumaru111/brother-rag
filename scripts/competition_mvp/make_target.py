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
import sys
from pathlib import Path


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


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

    cfg = load_config(args.config)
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
    manifest = repo / "data" / "manifest.json"
    assets = {
        str(manifest): sha(manifest),
        str(chunks): sha(chunks),
        str(args.config): sha(args.config),
    }
    for f in sorted(glob.glob(str(index_dir / "*.json"))):
        assets[f] = sha(f)
    t = yaml.safe_load(Path(args.template).read_text(encoding="utf-8"))
    t.update(
        label=args.label,
        repo=str(repo),
        python=args.python,
        config=str(Path(args.config).resolve()),
        code_sha=os.popen(f'git -C "{repo}" rev-parse HEAD').read().strip(),
        chunks_sha256=sha(chunks),
        chunking_version="chunks-sha256:" + sha(chunks),
        index_version="index-meta-sha256:" + sha(index_dir / "index_meta.json"),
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
