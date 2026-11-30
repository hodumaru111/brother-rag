"""Durable per-wire-request ledger, usable by the isolated target worker."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path


class BudgetBlocked(RuntimeError):
    pass


def number(v):
    if type(v) not in (int, float, str, Decimal):
        raise BudgetBlocked("invalid_budget_number")
    try:
        x = Decimal(str(v))
    except Exception as exc:
        raise BudgetBlocked("invalid_budget_number") from exc
    if not x.is_finite() or x < 0:
        raise BudgetBlocked("invalid_budget_number")
    return x


class Ledger:
    def __init__(self, path, contract, approval_check):
        self.path, self.contract, self.approval_check = Path(path), contract, approval_check
        self.db = sqlite3.connect(self.path, timeout=10)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS budget_halt (reason TEXT)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS budget_meta (id INTEGER PRIMARY KEY, contract TEXT)"
        )
        self.db.execute("""CREATE TABLE IF NOT EXISTS requests (
            id INTEGER PRIMARY KEY, item TEXT, kind TEXT, model TEXT, status TEXT,
            llm INTEGER, embedding INTEGER, reserved TEXT, cost TEXT, usage TEXT)""")
        encoded = json.dumps(contract, sort_keys=True, allow_nan=False)
        row = self.db.execute("SELECT contract FROM budget_meta WHERE id=1").fetchone()
        if row and row[0] != encoded:
            raise BudgetBlocked("budget_contract_changed")
        if not row:
            self.db.execute("INSERT INTO budget_meta VALUES (1,?)", (encoded,))
            self.db.commit()

    def close(self):
        self.db.close()

    def snapshot(self):
        rows = self.db.execute(
            "SELECT status,llm,embedding,reserved,cost,usage FROM requests"
        ).fetchall()
        return {
            "halted": bool(self.db.execute("SELECT 1 FROM budget_halt").fetchone()),
            "requests": len(rows),
            "llm_calls": sum(x[1] for x in rows),
            "embedding_calls": sum(x[2] for x in rows),
            "confirmed_cost_usd": str(
                sum((number(x[4]) for x in rows if x[4] is not None), Decimal(0))
            ),
            "unconfirmed_reserved_usd": str(
                sum((number(x[3]) for x in rows if x[0] != "SETTLED"), Decimal(0))
            ),
            "uncertain_requests": sum(x[0] != "SETTLED" for x in rows),
        }

    def reserve(self, item, kind, model, cost, *, llm=0, embedding=0):
        self.approval_check()
        if type(llm) is not int or type(embedding) is not int or min(llm, embedding) < 0:
            raise BudgetBlocked("invalid_request_count")
        reserve = number(cost)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            s = self.snapshot()
            if s["halted"]:
                raise BudgetBlocked("budget_previously_halted")
            if s["uncertain_requests"]:
                raise BudgetBlocked("unconfirmed_previous_request_reconciliation_required")
            cap = self.contract["limits"]
            if (
                s["llm_calls"] + llm > cap["max_llm_calls"]
                or s["embedding_calls"] + embedding > cap["max_embedding_calls"]
            ):
                raise BudgetBlocked("call_budget_exhausted")
            if number(s["confirmed_cost_usd"]) + number(
                s["unconfirmed_reserved_usd"]
            ) + reserve > number(cap["max_cost_usd"]):
                raise BudgetBlocked("cost_budget_exhausted")
            cur = self.db.execute(
                "INSERT INTO requests(item,kind,model,status,llm,embedding,reserved) VALUES (?,?,?,'RESERVED',?,?,?)",
                (item, kind, model, llm, embedding, str(reserve)),
            )
            self.db.commit()
            return cur.lastrowid
        except BaseException as exc:
            self.db.rollback()
            if isinstance(exc, BudgetBlocked):
                self.db.execute("INSERT INTO budget_halt VALUES (?)", (str(exc),))
                self.db.commit()
            raise

    def uncertain(self, request_id):
        self.db.execute(
            "UPDATE requests SET status='UNCERTAIN' WHERE id=? AND status='RESERVED'", (request_id,)
        )
        self.db.commit()

    def settle(self, request_id, usage, price):
        row = self.db.execute(
            "SELECT status,reserved FROM requests WHERE id=?", (request_id,)
        ).fetchone()
        if not row or row[0] != "RESERVED":
            raise BudgetBlocked("invalid_settlement")
        if not isinstance(usage, dict) or any(
            type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens")
        ):
            self.uncertain(request_id)
            raise BudgetBlocked("usage_unknown_stop")
        cached = usage.get("cached_input_tokens", 0)
        if type(cached) is not int or not 0 <= cached <= usage["input_tokens"]:
            self.uncertain(request_id)
            raise BudgetBlocked("invalid_cached_usage")
        if cached and "cached_input_usd_per_million" not in price:
            self.uncertain(request_id)
            raise BudgetBlocked("cached_price_unknown")
        actual = (
            number(usage["input_tokens"] - cached) * number(price["input_usd_per_million"])
            + number(cached) * number(price.get("cached_input_usd_per_million", 0))
            + number(usage["output_tokens"]) * number(price["output_usd_per_million"])
        ) / Decimal(1000000)
        if actual > number(row[1]):
            self.uncertain(request_id)
            raise BudgetBlocked("reported_usage_exceeds_verified_reservation_stop")
        self.db.execute(
            "UPDATE requests SET status='SETTLED',cost=?,usage=? WHERE id=?",
            (str(actual), json.dumps(usage, sort_keys=True), request_id),
        )
        self.db.commit()
        return actual


def validate_prices(prices):
    if not isinstance(prices, dict) or not prices:
        raise BudgetBlocked("verified_prices_and_provider_caps_required")
    for name, p in prices.items():
        if not isinstance(name, str) or not name or p.get("verified") is not True:
            raise BudgetBlocked("unverified_model_price_or_cap")
        for key in ("max_input_tokens", "max_output_tokens"):
            if type(p.get(key)) is not int or p[key] < 0:
                raise BudgetBlocked("invalid_provider_token_cap")
        if p["max_input_tokens"] < 1:
            raise BudgetBlocked("invalid_provider_token_cap")
        for key in ("input_usd_per_million", "output_usd_per_million"):
            number(p[key])


def reservation(price):
    return (
        number(price["max_input_tokens"]) * number(price["input_usd_per_million"])
        + number(price["max_output_tokens"]) * number(price["output_usd_per_million"])
    ) / Decimal(1000000)


@contextmanager
def guarded_httpx(ledger, prices, item, module_name="httpx"):
    """Sync OpenAI only. Every retry re-enters send and consumes a new reservation."""
    import importlib

    if module_name not in {"httpx", "httpx2"}:
        raise BudgetBlocked("unsupported_sdk_http_module")
    httpx = importlib.import_module(module_name)

    validate_prices(prices)
    original = httpx.Client.send
    async_original = httpx.AsyncClient.send

    async def no_async(*a, **kw):
        raise BudgetBlocked("async_transport_not_approved")

    def send(client, request, *args, **kwargs):
        if (
            request.url.scheme != "https"
            or request.url.host != "api.openai.com"
            or request.method != "POST"
        ):
            raise BudgetBlocked("unapproved_provider_request")
        if kwargs.get("stream"):
            raise BudgetBlocked("streaming_transport_not_supported")
        try:
            body = json.loads(request.content)
        except Exception as exc:
            raise BudgetBlocked("unsupported_request_payload") from exc
        model = body.get("model")
        if model not in prices or body.get("stream"):
            raise BudgetBlocked("model_or_stream_not_approved")
        p = prices[model]
        path = request.url.path
        if path == "/v1/chat/completions":
            kind, counts = "llm", {"llm": 1}
            output = body.get("max_completion_tokens", body.get("max_tokens"))
            if type(output) is not int or not 0 < output <= p["max_output_tokens"]:
                raise BudgetBlocked("output_cap_required")
            # Provider hard input cap is operator-verified and fully reserved.
            if len(request.content) > p["max_input_tokens"]:
                raise BudgetBlocked("conservative_wire_byte_cap_exceeded")
        elif path == "/v1/embeddings":
            kind, counts = "embedding", {"embedding": 1}
            if len(request.content) > p["max_input_tokens"]:
                raise BudgetBlocked("conservative_embedding_byte_cap_exceeded")
        else:
            raise BudgetBlocked("unsupported_provider_endpoint")
        rid = ledger.reserve(item, kind, model, reservation(p), **counts)
        try:
            response = original(client, request, *args, **kwargs)
            response.read()
            data = response.json()
            u = data.get("usage") if response.is_success else None
            if not isinstance(u, dict):
                ledger.uncertain(rid)
                raise BudgetBlocked("failed_or_usage_unknown_stop")
            usage = {
                "input_tokens": u.get("prompt_tokens"),
                "output_tokens": 0 if kind == "embedding" else u.get("completion_tokens"),
                "raw_usage": u,
                "cached_input_tokens": (u.get("prompt_tokens_details") or {}).get(
                    "cached_tokens", 0
                ),
            }
            ledger.settle(rid, usage, p)
            return response
        except BaseException:
            ledger.uncertain(rid)
            raise

    httpx.Client.send, httpx.AsyncClient.send = send, no_async
    try:
        yield
    finally:
        httpx.Client.send, httpx.AsyncClient.send = original, async_original
