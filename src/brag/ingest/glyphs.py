"""Recover directional button glyphs in the audited Brother manual font."""

from __future__ import annotations

import hashlib

import pymupdf

_FONT_NAME = "BSymbolFont"
# Same embedded font in both Korean manuals. A name match by itself is insufficient.
_FONT_SHA256 = "fe36b1510e149ab85659f1711e9317a732b39b89066ae18581b4abe92a91c6e9"
_BUTTONS = {"a": "▲", "b": "▼", "c": "▶", "d": "◀"}
_ARROWS = str.maketrans(_BUTTONS)


def extract_page_text(page: pymupdf.Page) -> str:
    """Preserve the ordinary extraction except for verified single-glyph spans."""
    original = page.get_text("text")
    fonts = {f[0] for f in page.get_fonts() if f[3].rsplit("+", 1)[-1] == _FONT_NAME}
    if not fonts or any(
        hashlib.sha256(page.parent.extract_font(xref)[3]).hexdigest() != _FONT_SHA256
        for xref in fonts
    ):
        return original

    blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
    lines = [line["spans"] for block in blocks for line in block.get("lines", [])]
    # If the two extraction modes disagree, retain the original reading order and spacing.
    if "".join("".join(span["text"] for span in line) + "\n" for line in lines) != original:
        return original

    return "".join(
        "".join(
            span["text"].translate(_ARROWS)
            if span["font"] == _FONT_NAME and span["text"].strip() in _BUTTONS
            else span["text"]
            for span in line
        )
        + "\n"
        for line in lines
    )
