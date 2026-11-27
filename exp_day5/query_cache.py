"""Promoted existing native query-vector cache/meter; source cache key unchanged.
Only query embedding calls may miss the cache. No document ingestion/index creation.
"""

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from brag.generate.llm import cost_usd
from brag.runtime import Deadline, call_with_retry
from brag.schemas import LLMCall

CACHE = Path(".cache/integration")


@contextmanager
def embedding_meter(cfg, ledger):
    import hashlib

    from openai.resources.embeddings import Embeddings

    import brag.retrieve.vector as vector

    original = Embeddings.create
    factory = vector.OpenAI
    lock = threading.RLock()
    cache = CACHE / "query_vectors"
    cache.mkdir(parents=True, exist_ok=True)

    def create(self, *args, **kwargs):
        key = hashlib.sha256(
            json.dumps(
                {k: kwargs[k] for k in ["model", "input", "encoding_format"]}, sort_keys=True
            ).encode()
        ).hexdigest()
        path = cache / (key + ".json")
        with lock:
            if path.exists():
                saved = json.loads(path.read_text())
                if any(len(v) != cfg["_index_dimension"] for v in saved["vectors"]):
                    raise ValueError("cached dimension mismatch")
                return SimpleNamespace(
                    data=[SimpleNamespace(embedding=v) for v in saved["vectors"]]
                )
            starts = {}

            def attempt(remaining):
                n = len(starts)
                starts[n] = time.perf_counter()
                return original(self, *args, **dict(kwargs, timeout=remaining))

            def error(n, exc):
                ledger.append(
                    LLMCall(
                        model=kwargs["model"],
                        purpose="other",
                        attempt=n,
                        latency_ms=(time.perf_counter() - starts[n]) * 1000,
                        error=type(exc).__name__,
                    )
                )

            response, n = call_with_retry(
                attempt, Deadline(cfg["timeout_s"]), cfg["max_retries"], error
            )
            tokens = response.usage.total_tokens
            ledger.append(
                LLMCall(
                    model=kwargs["model"],
                    purpose="other",
                    attempt=n,
                    input_tokens=tokens,
                    latency_ms=(time.perf_counter() - starts[n]) * 1000,
                    cost_usd=cost_usd(cfg["pricing"], kwargs["model"], tokens, 0),
                )
            )
            path.write_text(
                json.dumps({"vectors": [d.embedding for d in response.data], "tokens": tokens}),
                encoding="utf-8",
            )
            return response

    with (
        patch.object(vector, "OpenAI", lambda *a, **kw: factory(*a, **dict(kw, max_retries=0))),
        patch.object(Embeddings, "create", create),
    ):
        yield
