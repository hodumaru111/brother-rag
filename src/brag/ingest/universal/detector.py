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

EXT_FORMAT = {
    ".txt": "txt",
    ".md": "markdown",
    ".markdown": "markdown",
    ".csv": "csv",
    ".tsv": "csv",
}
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


# BOM·UTF-8 엄격 디코딩으로 확인된 인코딩. 그 외(CP949, BOM 없는 UTF-16)는 **추정**이다.
CERTAIN_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-32"})


def _plausible_cp949(text: str) -> bool:
    """CP949 로 디코딩은 되지만 한글이 아닌 문자 위주면 오추정으로 본다(바이너리·다른 인코딩 방지)."""
    non_ascii = [ch for ch in text if ord(ch) > 127]
    if not non_ascii:
        return True
    hangul = sum(1 for ch in non_ascii if "가" <= ch <= "힣")
    private = sum(1 for ch in non_ascii if "\ue000" <= ch <= "\uf8ff")
    return private == 0 and hangul / len(non_ascii) >= 0.6


def _plausible_utf16(text: str) -> bool:
    controls = sum(1 for ch in text if ord(ch) < 32 and ch not in "\n\r\t")
    return controls / max(len(text), 1) < 0.02


def decode_bytes(data: bytes) -> tuple[str, str] | None:
    """BOM → UTF-16/32(BOM 없음 휴리스틱) → UTF-8 엄격 → CP949 엄격+한글 타당성. 실패하면 None.

    BOM 이 있는데 본문이 그 인코딩으로 디코딩되지 않으면 다른 인코딩으로 추정하지 않고 None 이다."""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError:
            return None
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
                    decoded = data.decode(enc)
                except UnicodeDecodeError:
                    return None
                return (decoded, enc) if _plausible_utf16(decoded) else None
        return None  # NUL 이 많은데 UTF-16 도 아님 → 바이너리
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        guessed = data.decode("cp949")
    except UnicodeDecodeError:
        return None
    return (guessed, "cp949") if _plausible_cp949(guessed) else None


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


def _detect_pdf(
    data: bytes, ext: str, mismatch: bool, size: int, sha: str, limits: Limits
) -> Detection:
    """PDF 사전 점검: 열기·암호화·손상(복구된 파일 포함)·쪽 수. 본문은 읽지 않고 어떤 것도 우회하지 않는다."""
    from brag.ingest.universal.parsers.pdf import probe_pdf

    probe = probe_pdf(data, limits.max_pages)
    extra = ["ext_mismatch"] if mismatch else []
    if probe.status == "ok":
        return _mk(
            DetectStatus.OK, "pdf", ext, mismatch, size, sha, [f"pages={probe.page_count}", *extra]
        )
    table = {
        "encrypted": (DetectStatus.ENCRYPTED, "encrypted_pdf"),
        "corrupt": (DetectStatus.CORRUPT, probe.reason or "corrupt_pdf"),
        "too_many_pages": (DetectStatus.TOO_LARGE, probe.reason),
        "dependency_missing": (DetectStatus.UNSUPPORTED, f"dependency_missing:{probe.reason}"),
    }
    status, reason = table[probe.status]
    return _mk(status, "pdf", ext, mismatch, size, sha, [reason, *extra])


def read_verified_bytes(path: Path, sha: str) -> bytes | None:
    """감지 이후 같은 파일이 바뀌지 않았는지 SHA 로 확인하며 바이트를 다시 읽는다(바뀌었으면 None)."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == sha else None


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
        if kind == "pdf":
            return _detect_pdf(data, ext, mismatch, size, sha, limits), None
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
    if encoding not in CERTAIN_ENCODINGS:
        reasons.append(f"encoding_assumed:{encoding}")  # 확정이 아닌 추정 인코딩 → 검수 대상
    return _mk(DetectStatus.OK, fmt, ext, mismatch, size, sha, reasons, encoding, eol), text
