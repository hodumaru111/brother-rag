"""Opt-in metadata compaction and the measured B2 dynamic prompt contract."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import yaml

from brag.models import in_scope_codes
from brag.schemas import Chunk

from .prompt import DOCUMENT_TAG_NOTE, format_context, normalize_text


@cache
def load_b2(path: str) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def compact_context(chunks: list[Chunk]) -> str:
    # Exact d71e171 compact-meta contract: reference only the nearest full scope.
    blocks = []
    last_full = None
    for i, c in enumerate(chunks, 1):
        head = c.title if not c.section else f"{c.title} / {c.section}"
        models = ", ".join(c.applicable_models)
        if c.model_tag_source == "document":
            models = f"{models} {DOCUMENT_TAG_NOTE}"
        shown = models
        if last_full is not None and last_full[1] == models:
            shown = f"(위 [{last_full[0]}]와 같음)"
        else:
            last_full = (i, models)
        blocks.append(f"[{i}] {head}\n[적용 모델] {shown}\n{normalize_text(c.text)}")
    return "\n\n".join(blocks)


def build_dynamic(question: str, models: list[str], chunks: list[Chunk], options: dict) -> str:
    cfg = load_b2(options["b2_config"])
    if re.search(cfg["procedure_pattern"], question):
        kind = "procedure"
    elif re.search(cfg["complex_pattern"], question):
        kind = "complex"
    elif len(in_scope_codes(question)) > 1:
        kind = "comparison"
    else:
        kind = "spec"
    context = compact_context(chunks) if options.get("compact_meta") else format_context(chunks)
    return (
        cfg["prompt_common"].strip()
        + "\n"
        + cfg["prompt_types"][kind]
        + "\n질문: "
        + question
        + "\n대상: "
        + ", ".join(models)
        + "\n근거:\n"
        + context
    )
