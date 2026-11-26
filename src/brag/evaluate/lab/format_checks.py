"""Offline format checks. Enhanced checks never silently replace source criteria."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .grading import _norm


@dataclass(frozen=True)
class FormatSpec:
    kind: str
    min_items: int = 1
    required_columns: tuple[str, ...] = ()
    required_keys: tuple[str, ...] = ()
    key_types: tuple[tuple[str, str], ...] = ()
    prefix: str = "값:"
    one_line: bool = False
    allow_extra_text: bool = False
    allow_code_fence: bool | None = None


@dataclass(frozen=True)
class FormatResult:
    ok: bool | None
    reasons: tuple[str, ...] = ()
    layer: str = "ENHANCED_DIAGNOSTIC"


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _json(text, spec, enhanced):
    if text.startswith("```"):
        if spec.allow_code_fence is None:
            return None, "CODE_FENCE_POLICY_REQUIRED"
        if not spec.allow_code_fence:
            return None, "CODE_FENCE_FORBIDDEN"
        if not re.fullmatch(r"```(?:json)?\s*\n[\s\S]*\n```", text):
            return None, "INVALID_CODE_FENCE"
        text = "\n".join(text.splitlines()[1:-1])
    try:
        if enhanced:
            return json.loads(
                text,
                object_pairs_hook=_pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite_json")),
            ), ""
        return json.loads(text), ""
    except (ValueError, TypeError):
        return None, "INVALID_JSON"


def check_format(answer: str, spec: FormatSpec, *, enhanced: bool = True) -> FormatResult:
    layer = "ENHANCED_DIAGNOSTIC" if enhanced else "FMT20_SOURCE_CRITERION"
    if not isinstance(answer, str) or type(spec.min_items) is not int or spec.min_items < 1:
        raise ValueError("invalid_format_input")
    text = answer.strip()
    lines = [s.strip() for s in text.splitlines() if s.strip()]

    def result(ok, reason=""):
        return FormatResult(ok, (reason,) if reason else (), layer)

    if not text:
        return result(False, "EMPTY_RESPONSE")
    if spec.kind == "free_text":
        return result(
            bool(text) if enhanced else None,
            "FREE_TEXT_SOURCE_SCORING_POLICY_REQUIRED" if not enhanced else "",
        )
    if spec.kind == "path":
        if not enhanced:
            return result(">" in text, "PATH_SEPARATOR")
        if spec.one_line and len(text.splitlines()) != 1:
            return result(False, "ONE_LINE_REQUIRED")
        parts = text.split(">")
        return result(len(parts) > 1 and all(p.strip() for p in parts), "PATH_SHAPE")
    if spec.kind == "numbered":
        items = [re.fullmatch(r"(\d+)[.)]\s+(.+)", s) for s in lines]
        valid = [m for m in items if m]
        if not enhanced:
            return result(len(valid) >= 2, "SOURCE_NUMBERED_MIN_TWO")
        ok = len(valid) == len(lines) and len(valid) >= spec.min_items
        ok = ok and [int(m[1]) for m in valid] == list(range(1, len(valid) + 1))
        return result(ok, "NUMBERED_ORDER_OR_COUNT")
    if spec.kind == "bullets":
        valid = [re.fullmatch(r"-\s+\S.*", s) for s in lines]
        return result(all(valid) and len(valid) >= spec.min_items, "BULLET_SHAPE")
    if spec.kind == "one_line":
        ok = (
            len(text.splitlines()) == 1
            and text.startswith(spec.prefix)
            and bool(text[len(spec.prefix) :].strip())
        )
        return result(ok, "PREFIX_OR_ONE_LINE")
    if spec.kind == "table":
        table = [s for s in lines if "|" in s]
        if not enhanced:
            return result(len(table) >= 2, "SOURCE_PIPE_TWO_LINES")
        if not spec.allow_extra_text and len(table) != len(lines):
            return result(False, "EXTRA_TABLE_TEXT")
        cells = [s.strip("|").split("|") for s in table]
        if len(cells) < 3:
            return result(False, "TABLE_HEADER_SEPARATOR_ROWS")
        width = len(cells[0])
        ok = width >= 2 and all(len(row) == width for row in cells)
        ok = ok and all(re.fullmatch(r":?-{3,}:?", s.strip()) for s in cells[1])
        ok = ok and len(cells) - 2 >= spec.min_items
        ok = ok and set(map(_norm, spec.required_columns)) <= set(_norm(c) for c in cells[0])
        ok = ok and all(all(c.strip() for c in row) for row in cells[2:])
        return result(bool(ok), "TABLE_STRUCTURE_OR_COLUMNS")
    if spec.kind == "json":
        obj, error = _json(text, spec, enhanced)
        if error:
            return result(None if error == "CODE_FENCE_POLICY_REQUIRED" else False, error)
        if enhanced and not isinstance(obj, dict):
            return result(False, "JSON_OBJECT_REQUIRED")
        if not isinstance(obj, (dict, list)):
            return result(False, "JSON_KEYS_MISSING")
        if not all(k in obj for k in spec.required_keys):
            return result(False, "JSON_KEYS_MISSING")
        if enhanced:
            types = {
                "string": str,
                "integer": int,
                "number": (int, float),
                "boolean": bool,
                "object": dict,
                "array": list,
                "null": type(None),
            }
            for key, kind in spec.key_types:
                if kind not in types:
                    raise ValueError("unknown_json_type_contract")
                if (
                    key not in obj
                    or not isinstance(obj[key], types[kind])
                    or (kind in {"integer", "number"} and type(obj[key]) is bool)
                ):
                    return result(False, "JSON_VALUE_TYPE")
        return result(True)
    raise ValueError("unsupported_answer_format")
