# ruff: noqa
from __future__ import annotations

import argparse
import json
import hashlib
import os
import math
import threading
from datetime import datetime
from unittest.mock import patch

import yaml

import af_generation_eval as AF
import brag.run as RUN

from brag.pipeline import RagPipeline, build_retriever
from brag.generate.llm import LLMClient
from brag.config import load_config

import openai.resources.chat.completions as C
import openai.resources.embeddings as E


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", choices=["pilot20", "dev40"], default="pilot20")
    ap.add_argument("--arms", nargs="+", required=True)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--max-usd", type=float, required=True)
    ap.add_argument("--max-calls", type=int, default=1000)
    ap.add_argument("--approve-live", action="store_true")
    args = ap.parse_args()

    os.chdir(AF.WT)

    names = list(AF.ARMS) if args.arms == ["all"] else args.arms
    assert len(names) == len(set(names))
    assert set(names) <= set(AF.ARMS)
    assert math.isfinite(args.max_usd) and args.max_usd > 0
    assert args.max_calls > 0

    rows = AF.get_eval(args.eval)
    if args.limit is not None:
        assert 1 <= args.limit <= len(rows)
        rows = rows[: args.limit]

    cfg = load_config(AF.BASE)
    model = cfg["generation"]["model"]
    price = cfg["pricing"]["models"][model]

    pin = float(price["input"])
    pout = float(price["output"])
    pemb = 0.02

    print("EVAL:", args.eval)
    print("QUESTIONS:", len(rows))
    print("ARMS:", names)
    print("TOTAL RECORDS:", len(rows) * len(names))
    print("MODEL:", model)
    print("USD CAP:", args.max_usd)
    print("API CALL CAP:", args.max_calls)
    print("MODE: LIVE - no query/rewrite replay")

    if not args.approve_live:
        print("PLAN ONLY - NO API CALLS")
        return

    assert os.environ.get("OPENAI_API_KEY"), "API key missing"

    stores = {name: AF.validate_arm(name) for name in names}

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")

    out = AF.ROOT / "af_generation" / f"live-{stamp}"
    out.mkdir(parents=True, exist_ok=False)

    ledger = out / "usage.jsonl"
    ef = out / "eval.jsonl"

    ef.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    ctx = {"arm": None, "qid": None}
    qids = {r["question"]: r["qid"] for r in rows}
    lock = threading.RLock()

    state = {"spent": 0.0, "reserved": 0.0, "calls": 0, "pending": 0, "stopped": False}

    def log(row):
        with ledger.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def reserve(kind, upper):
        with lock:
            if state["stopped"]:
                raise RuntimeError("API guard stopped")

            if (
                state["calls"] >= args.max_calls
                or state["spent"] + state["reserved"] + upper > args.max_usd
            ):
                state["stopped"] = True
                raise RuntimeError("Local API budget exceeded")

            state["calls"] += 1
            state["pending"] += 1
            state["reserved"] += upper

            ticket = {
                **ctx,
                "kind": kind,
                "call_id": state["calls"],
                "reserved_usd": upper,
            }

            log({**ticket, "event": "reserved"})
            return ticket

    def finish(ticket, cost, tin, tout, failed=False):
        with lock:
            upper = ticket["reserved_usd"]

            state["reserved"] -= upper
            state["pending"] -= 1
            state["spent"] += cost

            log(
                {
                    **ticket,
                    "event": "failed" if failed else "completed",
                    "input_tokens": tin,
                    "output_tokens": tout,
                    "cost_usd": cost,
                }
            )

            if failed or cost > upper or state["spent"] > args.max_usd:
                state["stopped"] = True

    orig_chat = C.Completions.create
    orig_emb = E.Embeddings.create
    orig_answer = RUN.answer_with_timeout

    def guarded_chat(self, *a, **kw):
        assert kw["model"] == model

        messages = kw.get("messages", [])

        n = len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 1024

        mt = kw.get("max_completion_tokens")
        if not isinstance(mt, int) or mt <= 0:
            raise RuntimeError("Output limit missing")

        upper = (n * pin + mt * pout) / 1_000_000

        ticket = reserve("chat", upper)

        try:
            response = orig_chat(self, *a, **kw)
            u = response.usage

            if u is None:
                raise RuntimeError("API usage missing")

            i = int(u.prompt_tokens)
            o = int(u.completion_tokens)

        except BaseException:
            finish(ticket, upper, None, None, failed=True)
            raise

        finish(ticket, (i * pin + o * pout) / 1_000_000, i, o)

        return response

    def guarded_embed(self, *a, **kw):
        assert kw["model"] == "text-embedding-3-small"

        inp = kw["input"]
        texts = [inp] if isinstance(inp, str) else list(inp)

        assert all(isinstance(t, str) for t in texts)

        upper = sum(len(t.encode("utf-8")) for t in texts) * pemb / 1_000_000

        ticket = reserve("embedding", upper)

        try:
            response = orig_emb(self._client.with_options(max_retries=0).embeddings, *a, **kw)
            i = int(response.usage.total_tokens)

        except BaseException:
            finish(ticket, upper, None, None, failed=True)
            raise

        finish(ticket, i * pemb / 1_000_000, i, 0)
        return response

    def guarded_answer(pipeline, question, timeout_s, trace=None):
        with lock:
            if state["stopped"] or state["pending"]:
                raise RuntimeError("Previous call stopped or pending")

            ctx["qid"] = qids.get(question)
            before = state["calls"]

        result, latency = orig_answer(pipeline, question, timeout_s, trace)

        with lock:
            status = getattr(result.status, "value", result.status)

            if (
                state["pending"]
                or status == "timeout"
                or status in ("retrieval_error", "generation_error")
            ):
                state["stopped"] = True

            log(
                {
                    **ctx,
                    "event": "question_finished",
                    "status": status,
                    "latency_ms": latency,
                    "api_calls": state["calls"] - before,
                }
            )

        return result, latency

    manifest = {
        "dataset": args.eval,
        "eval_sha256": hashlib.sha256(ef.read_bytes()).hexdigest(),
        "arms": names,
        "model": model,
        "limit": args.limit,
        "budget_usd": args.max_usd,
        "call_cap": args.max_calls,
        "mode": "live",
        "parent_backstop": False,
        "relation_expansion": False,
        "grading": "pending",
        "runs": [],
    }

    mf = out / "manifest.json"

    def save():
        mf.write_text(
            json.dumps({**manifest, "usage": state}, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    save()

    try:
        with (
            patch.object(C.Completions, "create", guarded_chat),
            patch.object(E.Embeddings, "create", guarded_embed),
            patch.object(RUN, "answer_with_timeout", guarded_answer),
        ):
            for name in names:
                if state["stopped"]:
                    break

                ctx["arm"] = name

                chunks, index, _ = AF.ARMS[name]

                config = load_config(AF.BASE)
                config["data"]["chunks"] = str(chunks)
                config["data"]["index_dir"] = str(index)

                config_path = out / f"live_{name}.yaml"

                config_path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")

                def factory(config):
                    return RagPipeline(
                        config,
                        retriever=build_retriever(config),
                        store=stores[name],
                        llm=LLMClient(config),
                    )

                print("\n===== LIVE ARM:", name, "=====")

                with patch.object(RUN, "build_pipeline", factory):
                    run_dir = RUN.run(
                        str(config_path),
                        str(ef),
                        str(out / "runs"),
                    )

                records = AF.read_jsonl(run_dir / "records.jsonl")

                manifest["runs"].append(
                    {
                        "arm": name,
                        "run_dir": str(run_dir),
                        "records": len(records),
                        "chunks_sha256": AF.sha(chunks),
                    }
                )

                save()

    except BaseException as e:
        state["stopped"] = True
        manifest["error_type"] = type(e).__name__
        raise

    finally:
        save()
        print("OUTPUT:", out)
        print("API CALLS:", state["calls"])
        print("ACCOUNTED COST USD:", state["spent"])
        print("PENDING RESERVATIONS:", state["reserved"])
        print("STOPPED:", state["stopped"])


if __name__ == "__main__":
    main()
