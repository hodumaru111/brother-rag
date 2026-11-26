"""Local metadata registry. Registration is neither Corpus activation nor Gold approval."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

import yaml

from .corpus import require_text
from .format_checks import _pairs
from .paths import _no_links

PURPOSES = (
    "official_corpus",
    "question_candidates",
    "gold_evidence",
    "curriculum_strategy",
    "scoring_policy",
    "evaluation_results",
    "retrieval_experiments",
)
ORIGINS = ("PUBLIC_OFFICIAL_DOCUMENT", "SELF_AUTHORED_NON_HIDDEN", "TEAM_AUTHORED_NON_HIDDEN")
EXTENSIONS = (".json", ".jsonl", ".csv", ".md", ".txt", ".pdf")


@dataclass(frozen=True)
class ImportPolicy:
    allowed_roots: tuple[Path, ...]
    max_bytes: int
    preview_chars: int
    max_pdf_pages: int

    def validate(self):
        if not self.allowed_roots or any(not p.is_absolute() for p in self.allowed_roots):
            raise ValueError("explicit_allowed_roots_required")
        if any(
            type(v) is not int or v < 1
            for v in (self.max_bytes, self.preview_chars, self.max_pdf_pages)
        ):
            raise ValueError("invalid_import_limits")


def load_import_policy(path):
    if path.suffix.casefold() not in {".yaml", ".yml"}:
        raise ValueError("policy_yaml_required")
    _no_links(path)
    try:
        obj = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        raise ValueError("invalid_import_policy") from None
    if set(obj) != {"allowed_roots", "max_bytes", "preview_chars", "max_pdf_pages"}:
        raise ValueError("invalid_import_policy")
    policy = ImportPolicy(
        tuple(Path(p) for p in obj["allowed_roots"]),
        obj["max_bytes"],
        obj["preview_chars"],
        obj["max_pdf_pages"],
    )
    policy.validate()
    return policy


def _secret(text):
    return bool(
        re.search(
            r"sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:OPENAI_API_KEY|BRAG_VM_KEY)\s*=|[\"\'](?:api_key|openai_api_key|brag_vm_key|access_token|secret_key|password)[\"\']\s*:",
            text,
            re.IGNORECASE,
        )
    )


def _text(raw):
    value = raw.decode("utf-8-sig")
    if any(ord(c) < 32 and c not in "\r\n\t" for c in value):
        raise ValueError("binary_masquerading_as_text")
    return value


def extract_preview(raw, extension, policy):
    if extension not in EXTENSIONS:
        raise ValueError("unsupported_extension")
    if extension == ".pdf":
        import pymupdf

        if not raw.startswith(b"%PDF-"):
            raise ValueError("pdf_magic_mismatch")
        with pymupdf.open(stream=raw, filetype="pdf") as pdf:
            if pdf.is_encrypted:
                raise ValueError("encrypted_pdf_not_supported")
            if len(pdf) > policy.max_pdf_pages:
                raise ValueError("pdf_extraction_page_limit")
            text = "\n".join(page.get_text(clip=page.rect, sort=True) for page in pdf)
            metadata = {
                "pages": len(pdf),
                "interpretation": "TEXT_PREVIEW_ONLY_LAYOUT_REVIEW_REQUIRED",
            }
    else:
        text = _text(raw)
        metadata = {}
        if extension == ".json":
            obj = json.loads(text, object_pairs_hook=_pairs)
            metadata = {
                "top_type": type(obj).__name__,
                "interpretation": "STRUCTURE_ONLY_NO_AUTHORITY",
            }
        elif extension == ".jsonl":
            rows = [
                json.loads(line, object_pairs_hook=_pairs)
                for line in text.splitlines()
                if line.strip() and not line.lstrip().startswith("//")
            ]
            if not all(isinstance(x, dict) for x in rows):
                raise ValueError("jsonl_objects_required")
            metadata = {"rows": len(rows), "interpretation": "STRUCTURE_ONLY_NO_AUTHORITY"}
        elif extension == ".csv":
            reader = csv.reader(io.StringIO(text), strict=True)
            header = next(reader, None)
            if not header or len(header) != len(set(header)):
                raise ValueError("csv_header")
            sensitive = {
                "apikey",
                "openaiapikey",
                "bragvmkey",
                "accesstoken",
                "secretkey",
                "password",
            }
            if any(re.sub(r"[^a-z]", "", c.casefold()) in sensitive for c in header):
                raise ValueError("restricted_secret_column")
            count = 0
            for row in reader:
                if len(row) != len(header):
                    raise ValueError("csv_column_mismatch")
                count += 1
            metadata = {
                "rows": count,
                "columns": header,
                "interpretation": "CELLS_ONLY_NO_SEMANTIC_MAPPING",
            }
        else:
            metadata = {"interpretation": "PLAIN_TEXT_ONLY_UNTRUSTED_INSTRUCTIONS"}
    if _secret(text):
        raise ValueError("restricted_secret_content")
    if re.search(
        r'["\'](?:origin|source|dataset_type)["\']\s*:\s*["\'](?:official_hidden|hidden_eval|instructor_private)["\']',
        text,
    ):
        raise ValueError("restricted_evaluation_source")
    return {
        **metadata,
        "preview": text[: policy.preview_chars],
        "characters": len(text),
        "truncated": len(text) > policy.preview_chars,
    }


class MaterialStore:
    def __init__(self, root: Path, policy: ImportPolicy):
        policy.validate()
        _no_links(root)
        self.root = root
        self.policy = policy
        root.mkdir(parents=True, exist_ok=True)

    def _source(self, path):
        p = Path(path)
        if not p.is_absolute() or ".." in p.parts or str(p).startswith(("\\\\", "\\\\?", "\\\\.")):
            raise ValueError("unsafe_source_path")
        _no_links(p)
        resolved = p.resolve(strict=True)
        if not any(resolved.is_relative_to(base.resolve()) for base in self.policy.allowed_roots):
            raise ValueError("source_outside_allowed_roots")
        if not resolved.is_file():
            raise ValueError("source_not_file")
        if resolved.name.casefold() in {".env", "id_rsa", "id_ed25519"} or re.search(
            r"official[_ -]?hidden|private[_ -]?evaluation", resolved.name, re.I
        ):
            raise ValueError("restricted_source")
        if resolved.suffix.casefold() not in EXTENSIONS:
            raise ValueError("unsupported_extension")
        if resolved.stat().st_size > self.policy.max_bytes:
            raise ValueError("file_size_limit")
        return resolved

    def register(self, path, *, purpose, origin, source_id, version):
        if purpose not in PURPOSES or origin not in ORIGINS:
            raise ValueError("purpose_or_origin_not_allowed")
        require_text(source_id)
        require_text(version)
        if _secret(source_id + " " + version):
            raise ValueError("restricted_metadata")
        _no_links(self.root)
        p = self._source(path)
        raw = p.read_bytes()
        if len(raw) > self.policy.max_bytes:
            raise ValueError("file_size_limit")
        sha = hashlib.sha256(raw).hexdigest()
        dest = self.root / (sha + ".json")
        if dest.exists():
            raise ValueError("duplicate_file")
        extracted = extract_preview(raw, p.suffix.casefold(), self.policy)
        notes = []
        if purpose == "official_corpus":
            notes.append("CORPUS_ACTIVATION_REQUIRES_SEPARATE_APPROVAL")
            if origin != "PUBLIC_OFFICIAL_DOCUMENT" or any(
                w in extracted["preview"] for w in ("채점", "Gold", "FMT-", "교육", "강의")
            ):
                notes.append("PURPOSE_CONFLICT_REVIEW_REQUIRED")
        candidates = []
        if purpose == "question_candidates" and p.suffix.casefold() == ".json":
            from .candidate_import import import_drafts

            try:
                from dataclasses import asdict

                candidates = [
                    asdict(x) for x in import_drafts(p, expected_sha256=sha, source_id=source_id)
                ]
            except ValueError:
                notes.append("CANDIDATE_SCHEMA_REVIEW_REQUIRED")
        value = {
            "material_id": sha,
            "source_path": str(p),
            "sha256": sha,
            "bytes": len(raw),
            "file_type": p.suffix.casefold(),
            "purpose": purpose,
            "origin": origin,
            "source_id": source_id,
            "version": version,
            "extraction": extracted,
            "candidate_drafts": candidates,
            "review_status": "REVIEW_REQUIRED",
            "gold_approved": False,
            "corpus_active": False,
            "execution_allowed": False,
            "notes": notes,
            "instructions_executed": False,
        }
        with dest.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
        return value

    def register_many(self, paths, **metadata):
        result = []
        for path in paths:
            try:
                value = self.register(path, **metadata)
                result.append(
                    {
                        "source_path": str(path),
                        "status": "REGISTERED",
                        "material_id": value["material_id"],
                        "review_status": value["review_status"],
                        "candidate_count": len(value["candidate_drafts"]),
                    }
                )
            except (OSError, ValueError, UnicodeError, csv.Error, RuntimeError) as exc:
                error = {
                    "source_name": "REDACTED" if _secret(Path(path).name) else Path(path).name,
                    "status": "FAILED",
                    "error_code": type(exc).__name__,
                    "reason": str(exc)
                    if isinstance(exc, ValueError)
                    else "EXTRACTION_OR_IO_FAILED",
                }
                # No source content or key values in failure records.
                with (self.root / ("failure-" + uuid.uuid4().hex + ".json")).open(
                    "x", encoding="utf-8"
                ) as stream:
                    json.dump(error, stream, ensure_ascii=False)
                result.append(error)
        return result

    def list_materials(self):
        _no_links(self.root)
        result = []
        for p in sorted(self.root.glob("*.json")):
            _no_links(p)
            result.append(json.loads(p.read_text(encoding="utf-8")))
        return result

    def response_context(self, *args, **kwargs):
        raise ValueError("material_registration_is_not_response_corpus")
