"""Lab-only corpus/evidence contracts. Metadata validation is not PDF verification."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from brag.models import INKJET, LASER, TARGET_MODELS

DATASET_VERSION = "BROTHER10-PUBLIC-v2"
DOCUMENT_IDS = {
    "inkjet_ko": "MAN-INKJET-CVT830",
    "laser_ko": "MAN-LASER-CVL2508",
    "qsg_inkjet_ko": "QSG-INKJET-CVT830",
    "qsg_laser_ko": "QSG-LASER-CVL2480",
}
DOCUMENT_TYPES = {
    DOCUMENT_IDS["inkjet_ko"]: INKJET,
    DOCUMENT_IDS["laser_ko"]: LASER,
    DOCUMENT_IDS["qsg_inkjet_ko"]: INKJET,
    DOCUMENT_IDS["qsg_laser_ko"]: LASER,
}


class CorpusError(ValueError):
    pass


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def require_hash(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise CorpusError("invalid_sha256")


def require_text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise CorpusError("missing_text")


@dataclass(frozen=True)
class CorpusDocument:
    document_id: str
    document_sha256: str
    document_type: str
    applicable_models: tuple[str, ...]
    pages: int
    source_url: str

    def validate(self) -> None:
        if self.document_id not in DOCUMENT_TYPES:
            raise CorpusError("document_not_allowed")
        if self.document_type != DOCUMENT_TYPES[self.document_id]:
            raise CorpusError("document_type_mismatch")
        require_hash(self.document_sha256)
        if type(self.pages) is not int or self.pages < 1:
            raise CorpusError("invalid_page_count")
        expected = {m for m, kind in TARGET_MODELS.items() if kind == self.document_type}
        if not isinstance(self.applicable_models, tuple) or set(self.applicable_models) != expected:
            raise CorpusError("document_model_scope")
        if len(self.applicable_models) != len(expected):
            raise CorpusError("duplicate_model")
        require_text(self.source_url)
        if not re.fullmatch(r"https://(?:support|download)\.brother\.com/[^\s]+", self.source_url):
            raise CorpusError("source_not_allowed")


@dataclass(frozen=True)
class SourceCorpus:
    corpus_id: str
    dataset_version: str
    manifest_sha256: str
    documents: tuple[CorpusDocument, ...]
    synthetic: bool = False
    chunks_sha256: str | None = None
    index_fingerprint: str | None = None

    def __post_init__(self) -> None:
        require_text(self.corpus_id)
        if self.dataset_version != DATASET_VERSION:
            raise CorpusError("dataset_not_allowed")
        require_hash(self.manifest_sha256)
        if type(self.synthetic) is not bool:
            raise CorpusError("invalid_source_kind")
        if not isinstance(self.documents, tuple):
            raise CorpusError("immutable_documents_required")
        if any(not isinstance(d, CorpusDocument) for d in self.documents):
            raise CorpusError("invalid_document_contract")
        ids = [d.document_id for d in self.documents]
        if len(ids) != len(set(ids)) or set(ids) != set(DOCUMENT_TYPES):
            raise CorpusError("missing_or_duplicate_documents")
        for document in self.documents:
            document.validate()
        for value in (self.chunks_sha256, self.index_fingerprint):
            if value is not None:
                require_hash(value)

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))

    def document(self, document_id: str) -> CorpusDocument:
        for document in self.documents:
            if document.document_id == document_id:
                return document
        raise CorpusError("document_not_allowed")


@dataclass(frozen=True)
class EvidenceReference:
    document_id: str
    document_sha256: str
    page: int
    section: str | None = None

    def validate(self, corpus: SourceCorpus, models: tuple[str, ...]) -> None:
        document = corpus.document(self.document_id)
        if self.document_sha256 != document.document_sha256:
            raise CorpusError("document_sha_mismatch")
        if type(self.page) is not int or not 1 <= self.page <= document.pages:
            raise CorpusError("invalid_pdf_page")
        if not models or not set(models) <= set(document.applicable_models):
            raise CorpusError("evidence_model_scope")
        if self.section is not None:
            require_text(self.section)


def load_corpus(
    manifest_path: Path,
    *,
    trusted_manifest_sha256: str,
    corpus_id: str,
    dataset_version: str = DATASET_VERSION,
) -> SourceCorpus:
    """Read only an explicitly supplied manifest; no PDF, network or index access."""
    require_hash(trusted_manifest_sha256)
    raw = manifest_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != trusted_manifest_sha256:
        raise CorpusError("manifest_sha_mismatch")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not isinstance(obj.get("documents"), list):
        raise CorpusError("invalid_manifest_shape")
    documents = []
    for item in obj["documents"]:
        required = {"document_id", "sha256", "document_type", "models", "pages", "source_url"}
        if not isinstance(item, dict) or not required <= item.keys():
            raise CorpusError("invalid_manifest_shape")
        if not isinstance(item["models"], list):
            raise CorpusError("invalid_manifest_models")
        internal = item["document_id"]
        if internal not in DOCUMENT_IDS:
            raise CorpusError("material_not_allowed")
        documents.append(
            CorpusDocument(
                DOCUMENT_IDS[internal],
                item["sha256"],
                item["document_type"],
                tuple(item["models"]),
                item["pages"],
                item["source_url"],
            )
        )
    return SourceCorpus(corpus_id, dataset_version, trusted_manifest_sha256, tuple(documents))
