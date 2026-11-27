"""Offline prompt length comparison; no tokenizer download or LLM call."""

import argparse
import json
import re
from math import ceil
from pathlib import Path


def compare(paths: list[Path], *, bytes_per_token: float, context: str = "", hint: str = ""):
    if bytes_per_token <= 0:
        raise ValueError("bytes_per_token must be positive")
    out = []
    for path in paths:
        template = re.sub(
            r"<!--.*?-->\s*", "", path.read_text(encoding="utf-8-sig"), flags=re.S
        ).strip()
        fixed = template.format(models="", context="", question="")
        rendered = template.format(models="", context=context, question=hint)
        out.append(
            {
                "prompt": path.name,
                "fixed_chars": len(fixed),
                "fixed_utf8_bytes": len(fixed.encode()),
                "with_hint_chars": len(rendered),
                "estimated_input_tokens": ceil(len(rendered.encode()) / bytes_per_token),
                "estimate_method": f"UTF8 bytes / {bytes_per_token}; heuristic, NOT provider tokenizer",
                "actual_input_tokens": "NOT_MEASURED",
                "accuracy": "UNVALIDATED",
            }
        )
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("paths", type=Path, nargs="+")
    p.add_argument("--bytes-per-token", type=float, required=True)
    p.add_argument("--context", type=Path)
    p.add_argument("--hint", type=Path)
    a = p.parse_args()
    print(
        json.dumps(
            compare(
                a.paths,
                bytes_per_token=a.bytes_per_token,
                context=a.context.read_text(encoding="utf-8") if a.context else "",
                hint=a.hint.read_text(encoding="utf-8") if a.hint else "",
            ),
            ensure_ascii=False,
        )
    )
