"""Two minimal evaluation transports. No VM probing, deployment, or server changes."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from ..lab.corpus import digest
from ..lab.policy_registry import timestamp
from .budget import BudgetBlocked, Ledger, number, validate_prices
from .worker import target_check


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def validate_target(target, *, now=None):
    if (
        target.get("kind") not in {"LOCAL", "VM"}
        or target.get("self_evaluation_approved") is not True
    ):
        raise ValueError("approved_local_or_vm_target_required")
    if target.get("official_evaluation_inactive") is not True:
        raise ValueError("official_evaluation_state_unconfirmed")
    checked = timestamp(target["checked_at"])
    until = timestamp(target["valid_until"])
    moment = timestamp(now) if now else datetime.now().astimezone()
    if not checked <= moment < until:
        raise ValueError("target_confirmation_expired")
    from ..lab.materials import _secret

    if _secret(json.dumps(target)):
        raise ValueError("inline_target_credential_forbidden")
    validate_prices(target["prices"])
    if not target.get("models") or set(target["models"]) != set(target["prices"]):
        raise ValueError("target_model_price_registry_mismatch")
    if type(target.get("timeout_s")) not in (int, float) or not 0 < target["timeout_s"]:
        raise ValueError("target_timeout_required")
    if target["kind"] == "LOCAL":
        if target.get("http_transport_module") not in {"httpx", "httpx2"}:
            raise ValueError("verified_sdk_http_transport_required")
        for key in ("repo", "python", "config"):
            if not Path(target[key]).is_absolute():
                raise ValueError("absolute_local_target_paths_required")
        target_check(target)
        from brag.config import load_config

        if digest(load_config(target["config"])) != target["config_fingerprint"]:
            raise ValueError("loaded_target_config_changed")
    else:
        url = urlsplit(target["endpoint"])
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("approved_https_self_eval_endpoint_required")
        if (
            target.get("usage_contract") != "self-eval-bounded-1"
            or target.get("hard_bounds_verified") is not True
        ):
            raise ValueError("vm_internal_call_cost_bounds_or_complete_usage_unverified")
        for key in ("max_llm_calls", "max_embedding_calls"):
            if (
                type(target["per_request_bounds"].get(key)) is not int
                or target["per_request_bounds"][key] < 0
            ):
                raise ValueError("vm_per_request_call_bounds_required")
        number(target["per_request_bounds"]["max_cost_usd"])
        if target.get("auth_scheme") not in {"none", "bearer"}:
            raise ValueError("vm_auth_contract_required")
        if target["auth_scheme"] == "bearer" and not target.get("auth_env"):
            raise ValueError("vm_auth_environment_name_required")
    return target


class LocalTransport:
    is_mock = False

    def __init__(self, target):
        self.target = target

    def answer(self, question, context):
        payload = {
            **{k: v for k, v in context.items() if k != "approval_check"},
            "target": self.target,
            "question": question,
        }
        env = dict(os.environ)
        env.update(PYTHON_DOTENV_DISABLED="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        worker = Path(__file__).with_name("worker.py")
        try:
            result = subprocess.run(
                [self.target["python"], "-E", "-B", "-X", "utf8", "-u", str(worker)],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                encoding="utf-8",
                errors="strict",
                cwd=self.target["repo"],
                env=env,
                timeout=self.target["timeout_s"],
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("local_worker_timeout_unknown_requests_preserved") from None
        if result.returncode:
            raise RuntimeError("local_worker_failed_see_preserved_request_ledger")
        try:
            response = json.loads(result.stdout)
        except ValueError:
            raise RuntimeError("worker_protocol_error") from None
        value = response["result"]
        return {
            "answer": response.get("api_response", value)["answer"],
            "status": value["status"],
            "abstained": response["abstained"],
            "evidence": response["evidence"],
            "cache_hit": value.get("cache_hit"),
            "llm_calls": value["llm_calls"],
            "usage_complete": response["usage_complete"],
            "trace": response.get("trace"),
            "retrieval": value.get("retrieval", {}),
        }


class _HTTPSClient:
    """Verified TLS, no redirects/proxy/key persistence; standard library only."""

    def post(self, url, *, json, headers, timeout):
        import http.client
        import json as json_module
        from types import SimpleNamespace

        parts = urlsplit(url)
        conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout)
        try:
            conn.request(
                "POST",
                parts.path or "/",
                body=json_module.dumps(json).encode(),
                headers={**headers, "Content-Type": "application/json"},
            )
            response = conn.getresponse()
            raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError("api_response_size_exceeded")
            return SimpleNamespace(
                is_success=200 <= response.status < 300, json=lambda: json_module.loads(raw)
            )
        finally:
            conn.close()

    def close(self):
        pass


class VMTransport:
    is_mock = False

    def __init__(self, target, client=None):
        self.target, self.client = target, client

    def answer(self, question, context):
        t = self.target
        ledger = Ledger(context["ledger"], context["budget_contract"], context["approval_check"])
        cap = t["per_request_bounds"]
        rid = ledger.reserve(
            context["item_key"],
            "vm_pipeline",
            t["deployment_sha"],
            cap["max_cost_usd"],
            llm=cap["max_llm_calls"],
            embedding=cap["max_embedding_calls"],
        )
        headers = {}
        if t["auth_scheme"] == "bearer":
            token = os.environ.get(t["auth_env"])
            if not token:
                ledger.uncertain(rid)
                ledger.close()
                raise BudgetBlocked("vm_credential_missing")
            headers["Authorization"] = "Bearer " + token
        owned = self.client is None
        client = self.client or _HTTPSClient()
        try:
            r = client.post(
                t["endpoint"],
                json={"question": question, "request_id": context["request_id"]},
                headers=headers,
                timeout=t["timeout_s"],
            )
            if not r.is_success:
                raise BudgetBlocked("vm_http_error_no_automatic_retry")
            raw = r.json()
            # Standard /agent/invoke lacks this audit extension; never assume zero usage.
            audit = raw.get("self_eval_usage")
            if not isinstance(audit, dict) or audit.get("complete") is not True:
                raise BudgetBlocked("vm_complete_call_and_cost_usage_missing")
            if (
                audit.get("deployment_sha") != t["deployment_sha"]
                or audit.get("config_fingerprint") != t["config_fingerprint"]
            ):
                raise BudgetBlocked("vm_deployment_or_config_changed")
            rows = audit["calls"]
            llm = sum(x["requests"] for x in rows if x["kind"] == "llm")
            embedding = sum(x["requests"] for x in rows if x["kind"] == "embedding")
            total = number(0)
            for x in rows:
                if (
                    x["kind"] not in {"llm", "embedding"}
                    or type(x["requests"]) is not int
                    or x["requests"] < 1
                ):
                    raise BudgetBlocked("invalid_vm_usage")
                if x["model"] not in t["prices"]:
                    raise BudgetBlocked("unapproved_vm_model")
                p = t["prices"][x["model"]]
                for key in ("input_tokens", "output_tokens"):
                    if type(x.get(key)) is not int or x[key] < 0:
                        raise BudgetBlocked("invalid_vm_usage")
                total += (
                    number(x["input_tokens"]) * number(p["input_usd_per_million"])
                    + number(x["output_tokens"]) * number(p["output_usd_per_million"])
                ) / number(1000000)
            if (
                llm > cap["max_llm_calls"]
                or embedding > cap["max_embedding_calls"]
                or total > number(cap["max_cost_usd"])
            ):
                raise BudgetBlocked("vm_verified_upper_bound_violated")
            ledger.db.execute(
                "UPDATE requests SET status='SETTLED',llm=?,embedding=?,cost=?,usage=? WHERE id=?",
                (llm, embedding, str(total), json.dumps(audit), rid),
            )
            ledger.db.commit()
            if (
                type(raw.get("abstained")) is not bool
                or type(raw.get("usage", {}).get("cache_hit")) is not bool
            ):
                raise BudgetBlocked("vm_response_contract_invalid")
            return {
                "answer": raw["answer"],
                "status": "insufficient_evidence" if raw["abstained"] else "answered",
                "abstained": raw["abstained"],
                "cache_hit": raw["usage"]["cache_hit"],
                "evidence": [
                    {"document_id": e["document_id"], "page": e["pdf_page"]}
                    for e in raw["evidence"]
                ],
                "usage_complete": True,
                "llm_calls": [],
                "trace": None,
                "retrieval": {},
                "vm_audit": audit,
            }
        except BaseException:
            ledger.uncertain(rid)
            raise
        finally:
            ledger.close()
            if owned:
                client.close()


class MockTransport:
    """Only available for a SYNTHETIC_FIXTURE plan; replies contain no approved real Gold."""

    is_mock = True

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def answer(self, question, context):
        self.calls.append((question, context["item_key"]))
        if not self.replies:
            raise RuntimeError("mock_reply_missing")
        result = self.replies.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result
