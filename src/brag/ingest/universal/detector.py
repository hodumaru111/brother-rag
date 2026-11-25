"""파일 형식 감지. **확장자를 믿지 않고** 내용(매직 바이트·압축 구조·인코딩)으로 판별한다.

- 구현된 형식: txt, markdown, csv. 그 외(pdf, docx, xlsx, pptx, html, 이미지 …)는 감지하되
  `UNSUPPORTED` 로 명시한다(성공으로 위장하지 않는다).
- 바이너리를 텍스트로 억지 디코딩하지 않는다. 암호화·손상·크기 초과·심볼릭 링크는 우회하지 않고 해당 상태로 끝낸다.
- 아카이브(zip 계열)는 파일 목록만 읽고 내용을 풀지 않는다. 어떤 형식도 실행하지 않는다.
- 텍스트 확장자 불일치 정책: 구조가 명백히 다른 **지원 형식**(예: CSV 내용의 .txt)은 `ext_mismatch` 로
  표시만 하고 선언한 확장자의 파서를 쓴다(보수적). 지원하지 않는 형식의 매직 바이트는 확장자와 무관하게 우선한다.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import Detection, DetectStatus
from brag.ingest.universal.normalizer import detect_eol
from brag.ingest.universal.parsers.csv import detect_delimiter

EXT_FORMAT = {".txt": "txt", ".md": "markdown", ".markdown": "markdown", ".csv": "csv"}
SUPPORTED_FORMATS = frozenset(EXT_FORMAT.values())
# 형식 이름 → 정상 확장자(불일치 판단용)
FORMAT_EXTS = {
    "pdf": {".pdf"},
    "docx": {".docx"},
    "xlsx": {".xlsx"},
    "pptx": {".pptx"},
    "html": {".html", ".htm"},
}

_MD_STRONG = re.compile(r"(?m)^(?: {0,3}#{1,6}[ \t]+\S|```|~~~)")
_MD_TABLE = re.compile(r"(?m)^\s*\|.*\|\s*$")


def _sniff_binary(data: bytes) -> tuple[str, str | None]:
    """(형식, 상태 사유). 형식이 없으면 ("", None). zip 계열은 목록만 읽는다."""
    head = data[:16]
    if head.startswith(b"%PDF-"):
        return "pdf", None
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "ole2_legacy", None
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                infos = zf.infolist()
                if any(i.flag_bits & 0x1 for i in infos):
                    return "zip", "encrypted"
                names = [i.filename for i in infos]
        except (zipfile.BadZipFile, OSError, ValueError):
            return "zip", "corrupt"
        if any(n.endswith("vbaProject.bin") for n in names):
            return "office_macro", None
        if any(n.startswith("word/") for n in names):
            return "docx", None
        if any(n.startswith("xl/") for n in names):
            return "xlsx", None
        if any(n.startswith("ppt/") for n in names):
            return "pptx", None
        return "zip", None
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"BM")):
        return "image", None
    if head.startswith((b"\x1f\x8b", b"Rar!", b"7z\xbc\xaf", b"MZ", b"\x7fELF")):
        return "archive_or_executable", None
    return "", None


def decode_bytes(data: bytes) -> tuple[str, str] | None:
    """BOM → UTF-16/32(BOM 없음 휴리스틱) → UTF-8 엄격 → CP949 엄격. 실패하면 None(깨진 인코딩)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig"), "utf-8-sig"
    for bom, enc in ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32")):
        if data.startswith(bom):
            try:
                return data.decode(enc), enc
            except UnicodeDecodeError:
                return None
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            return None
    sample = data[:4096]
    if b"\x00" in sample:
        even = sample[0::2].count(0)
        odd = sample[1::2].count(0)
        half = max(len(sample) // 2, 1)
        for ratio, enc in ((odd / half, "utf-16-le"), (even / half, "utf-16-be")):
            if ratio > 0.3:
                try:
                    return data.decode(enc), enc
                except UnicodeDecodeError:
                    return None
        return None  # NUL 이 많은데 UTF-16 도 아님 → 바이너리
    for enc in ("utf-8", "cp949"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return None


def _mk(
    status: DetectStatus,
    fmt: str | None,
    ext: str,
    mismatch: bool,
    size: int,
    sha: str | None,
    reasons: list[str],
    encoding: str | None = None,
    eol: str | None = None,
) -> Detection:
    return Detection(status, fmt, ext, mismatch, encoding, eol, size, sha, tuple(reasons))


def read_and_detect(path: Path, limits: Limits) -> tuple[Detection, str | None]:
    """파일을 읽어 (감지 결과, 디코딩된 텍스트 또는 None). 텍스트는 상태가 OK 일 때만 있다."""
    ext = path.suffix.lower()
    if path.is_symlink():
        return _mk(
            DetectStatus.SECURITY_BLOCKED, None, ext, False, 0, None, ["symlink_refused"]
        ), None
    if not path.is_file():
        return _mk(
            DetectStatus.UNSUPPORTED, None, ext, False, 0, None, ["not_a_regular_file"]
        ), None
    size = path.stat().st_size
    if size > limits.max_bytes:
        return _mk(
            DetectStatus.TOO_LARGE, None, ext, False, size, None, [f"size>{limits.max_bytes}"]
        ), None
    if size == 0:
        return _mk(DetectStatus.EMPTY, None, ext, False, 0, None, ["empty_file"]), None

    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()

    kind, note = _sniff_binary(data)
    if kind:
        mismatch = ext not in FORMAT_EXTS.get(kind, set())
        if note == "encrypted":
            return _mk(
                DetectStatus.ENCRYPTED, kind, ext, mismatch, size, sha, ["encrypted_archive"]
            ), None
        if note == "corrupt":
            return _mk(
                DetectStatus.CORRUPT, kind, ext, mismatch, size, sha, ["corrupt_archive"]
            ), None
        reasons = [f"format_not_implemented:{kind}"]
        if mismatch:
            reasons.append("ext_mismatch")
        return _mk(DetectStatus.UNSUPPORTED, kind, ext, mismatch, size, sha, reasons), None

    decoded = decode_bytes(data)
    if decoded is None:
        has_nul = b"\x00" in data[:4096]
        reasons = ["binary_content" if has_nul else "undecodable_text"]
        status = DetectStatus.UNSUPPORTED if has_nul else DetectStatus.CORRUPT
        # 디코딩 실패(손상)는 위장이 아니다. 바이너리 내용만 확장자 불일치로 본다
        return _mk(status, None, ext, has_nul and ext in EXT_FORMAT, size, sha, reasons), None
    text, encoding = decoded
    eol = detect_eol(text)
    if not text.strip():
        return _mk(
            DetectStatus.EMPTY, None, ext, False, size, sha, ["whitespace_only"], encoding, eol
        ), None

    head = text[:2048].lstrip().lower()
    if head.startswith(("<!doctype html", "<html")):
        return _mk(
            DetectStatus.UNSUPPORTED,
            "html",
            ext,
            ext not in FORMAT_EXTS["html"],
            size,
            sha,
            ["format_not_implemented:html"],
            encoding,
            eol,
        ), None

    fmt = EXT_FORMAT.get(ext)
    if fmt is None:
        return _mk(
            DetectStatus.UNSUPPORTED,
            None,
            ext,
            False,
            size,
            sha,
            ["extension_not_supported"],
            encoding,
            eol,
        ), None

    reasons: list[str] = []
    mismatch = False
    if fmt in ("txt", "markdown"):
        delimiter, consistency, columns = detect_delimiter(text)
        if delimiter and consistency >= 0.9 and columns >= 3:
            mismatch = True
            reasons.append("content_looks_like_csv")
    elif fmt == "csv":
        if _MD_STRONG.search(text) and detect_delimiter(text)[0] is None:
            mismatch = True
            reasons.append("content_looks_like_markdown")
    return _mk(DetectStatus.OK, fmt, ext, mismatch, size, sha, reasons, encoding, eol), text
