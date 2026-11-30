"""Isolated local RAG process. Input contains question and execution metadata, never Gold."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# Script directory import remains separate from the target brag package.
if __package__:
    from .budget import BudgetBlocked, Ledger, guarded_httpx
else:
    from budget import BudgetBlocked, Ledger, guarded_httpx


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def target_check(target):
    repo = Path(target["repo"])
    actual = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    if actual != target["code_sha"]:
        raise BudgetBlocked("target_code_sha_changed")
    dirty = subprocess.check_output(
        [
            "git",
            "-C",
            str(repo),
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            "src/brag",
            "configs",
        ],
        text=True,
    )
    if dirty.strip():
        raise BudgetBlocked("target_rag_source_or_config_dirty")
    for path, expected in target["assets"].items():
        if sha(path) != expected:
            raise BudgetBlocked("target_asset_changed")
    if not target["assets"]:
        raise BudgetBlocked("target_asset_pins_required")


def adapt_result(result, api_cfg, lookup):
    # Reuse target C's citation filtering, document mapping, page_start and API size rules.
    from brag.app.convert import to_response

    api_response, dropped = to_response(result, api_cfg, lookup)
    return {
        "api_response": api_response.model_dump(mode="json"),
        "abstained": api_response.abstained,
        "dropped_citations": dropped,
        "evidence": [
            {"document_id": e.document_id, "page": e.pdf_page} for e in api_response.evidence
        ],
    }


def _safe_error(raw):
    """Keep only non-secret diagnostics: exception class, HTTP status, error type/code."""
    import re

    text = str(raw)
    parts = ["PROVIDER_ATTEMPT_ERROR"]
    m = re.match(r"([A-Za-z_][A-Za-z0-9_.]*)", text)
    if m:
        parts.append("class=" + m.group(1))
    m = re.search(r"Error code: (\d{3})", text)
    if m:
        parts.append("http=" + m.group(1))
    for key in ("type", "code", "param"):
        m = re.search(r"'" + key + r"': '([A-Za-z0-9_.\-]{1,64})'", text)
        if m:
            parts.append(key + "=" + m.group(1))
    return ";".join(parts)


def main():
    request = json.load(sys.stdin)
    target = request["target"]
    target_check(target)
    sys.dont_write_bytecode = True
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    # Do not inspect or load any .env, regardless of python-dotenv version.
    import dotenv

    dotenv.load_dotenv = lambda *a, **k: False
    # Optional local-reranker runtime: extra site-packages dir and offline HF cache (no secrets).
    for key, value in (target.get("worker_env") or {}).items():
        if key in {"HF_HUB_CACHE", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"}:
            os.environ[key] = str(value)
    sys.path.insert(0, str(Path(target["repo"]) / "src"))
    for extra in target.get("extra_sys_path") or []:
        sys.path.append(str(extra))
    import brag
    from brag.config import load_config
    from brag.pipeline import RagPipeline, build_pipeline
    from brag.runtime import Deadline

    expected = Path(target["repo"]) / "src/brag/__init__.py"
    if Path(brag.__file__).resolve() != expected.resolve():
        raise BudgetBlocked("target_package_path_mismatch")
    cfg = load_config(target["config"])
    canonical = json.dumps(cfg, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != target["config_fingerprint"]:
        raise BudgetBlocked("loaded_config_changed")
    approval_path = Path(request["approval_path"])

    def check():
        if Path(request["stop_file"]).exists():
            raise BudgetBlocked("stop_requested")
        if sha(approval_path) != request["approval_sha256"]:
            raise BudgetBlocked("approval_file_changed")
        a = json.loads(approval_path.read_bytes())
        now = datetime.now().astimezone()
        if (
            a["approval_context"] != "TEAM_ATTESTATION"
            or a["subject_fingerprint"] != request["subject_fingerprint"]
            or not datetime.fromisoformat(a["approved_at"])
            <= now
            < datetime.fromisoformat(a["expires_at"])
            or a["limits"] != request["budget_contract"]["limits"]
            or a["provider_limits_confirmed"] is not True
        ):
            raise BudgetBlocked("approval_invalid_or_expired")

    ledger = Ledger(request["ledger"], request["budget_contract"], check)
    try:
        check()
        import openai._base_client as sdk_base

        sdk_http = getattr(sdk_base, "httpx2", getattr(sdk_base, "httpx", None))
        module_name = target["http_transport_module"]
        if sdk_http is None or sdk_http.__name__ != module_name:
            raise BudgetBlocked("sdk_request_boundary_module_mismatch")
        with guarded_httpx(ledger, target["prices"], request["item_key"], module_name=module_name):
            pipe = build_pipeline(cfg)
            if not isinstance(pipe, RagPipeline):
                raise BudgetBlocked("real_rag_pipeline_required")
            trace = {}
            result = pipe.answer(request["question"], Deadline(target["timeout_s"]), trace=trace)
            adapted = adapt_result(result, cfg["api"], pipe.store.get)
            pages = adapted["evidence"]
            value = result.model_dump(mode="json")
            value.pop("error_message", None)
            for call in value["llm_calls"]:
                if call.get("error"):
                    call["error"] = _safe_error(call["error"])
            print(
                json.dumps(
                    {
                        "format": "competition-local-response-1",
                        "result": value,
                        "evidence": pages,
                        "abstained": adapted["abstained"],
                        "api_response": adapted["api_response"],
                        "trace": trace,
                        "usage_complete": ledger.snapshot()["uncertain_requests"] == 0,
                        "ledger": ledger.snapshot(),
                    },
                    ensure_ascii=False,
                )
            )
    finally:
        ledger.close()


if __name__ == "__main__":
    try:
        main()
    except BaseException as exc:
        # Never print raw exception text/provider body or credentials.
        print(json.dumps({"worker_error": type(exc).__name__}), file=sys.stderr)
        raise SystemExit(2) from None
