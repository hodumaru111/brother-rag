"""Explicit PDF-backed hierarchy; titles alone do not attest a tree."""

from __future__ import annotations

from dataclasses import dataclass

from .corpus import EvidenceReference, SourceCorpus, digest
from .grading import _norm

CAPABILITY_TAGS = (
    "document_hierarchy",
    "section_path",
    "section_order",
    "heading_inheritance",
    "format_following",
)


@dataclass(frozen=True)
class StructureNode:
    node_id: str
    title: str
    parent_id: str | None
    order: int
    reference: EvidenceReference
    applicable_models: tuple[str, ...]
    source_verified: bool = False


class DocumentStructure:
    def __init__(
        self,
        corpus: SourceCorpus,
        nodes: tuple[StructureNode, ...],
        *,
        printed_offsets: dict[str, int],
    ):
        self.corpus = corpus
        self.nodes = {n.node_id: n for n in nodes}
        self.printed_offsets = dict(printed_offsets)
        if len(self.nodes) != len(nodes):
            raise ValueError("duplicate_structure_id")
        sibling_orders = set()
        for n in nodes:
            n.reference.validate(corpus, n.applicable_models)
            if (
                not n.node_id
                or not n.title.strip()
                or type(n.order) is not int
                or n.order < 0
                or type(n.source_verified) is not bool
            ):
                raise ValueError("invalid_structure_node")
            key = (n.reference.document_id, n.parent_id, n.order)
            if key in sibling_orders:
                raise ValueError("duplicate_sibling_order")
            sibling_orders.add(key)
            if n.parent_id:
                p = self.nodes.get(n.parent_id)
                if (
                    p is None
                    or p.reference.document_id != n.reference.document_id
                    or not set(n.applicable_models) <= set(p.applicable_models)
                ):
                    raise ValueError("invalid_parent_or_model_inheritance")
            self.path(n.node_id)
        if any(type(v) is not int or v < 0 for v in self.printed_offsets.values()):
            raise ValueError("invalid_printed_offset")

    def path(self, node_id):
        path = []
        seen = set()
        current = self.nodes[node_id]
        while True:
            if current.node_id in seen:
                raise ValueError("structure_cycle")
            seen.add(current.node_id)
            path.append(current)
            if current.parent_id is None:
                break
            if current.parent_id not in self.nodes:
                raise ValueError("missing_parent")
            current = self.nodes[current.parent_id]
        return tuple(reversed(path))

    def check_path(self, answer, node_id, *, models: tuple[str, ...], include_leaf=True):
        if not models:
            return {"status": "REVIEW_REQUIRED", "reason": "MODEL_SCOPE_UNSPECIFIED"}
        chain = self.path(node_id)
        if not include_leaf:
            chain = chain[:-1]
        if not chain:
            raise ValueError("empty_expected_path")
        if any(not set(models) <= set(n.applicable_models) for n in chain):
            return {"status": "FAIL", "reason": "MODEL_SCOPE"}
        if not all(n.source_verified for n in chain):
            return {"status": "REVIEW_REQUIRED", "reason": "SOURCE_STRUCTURE_UNVERIFIED"}
        actual = [_norm(s) for s in answer.split(">")]
        expected = [_norm(n.title) for n in chain]
        return {
            "status": "PASS" if actual == expected else "FAIL",
            "expected_node_ids": [n.node_id for n in chain],
            "reason": "EXACT_ORDERED_PATH",
        }

    def check_order(self, answer_titles, expected_ids, *, models=None):
        if not models:
            return {"status": "REVIEW_REQUIRED", "reason": "MODEL_SCOPE_UNSPECIFIED"}
        nodes = [self.nodes[i] for i in expected_ids]
        if any(not set(models) <= set(n.applicable_models) for n in nodes):
            return {"status": "FAIL", "reason": "MODEL_SCOPE"}
        if not nodes or len({(n.reference.document_id, n.parent_id) for n in nodes}) != 1:
            raise ValueError("not_siblings")
        if [n.order for n in nodes] != sorted({n.order for n in nodes}):
            raise ValueError("invalid_expected_order")
        if not all(n.source_verified for n in nodes):
            return {"status": "REVIEW_REQUIRED"}
        return {
            "status": "PASS"
            if list(map(_norm, answer_titles)) == [_norm(n.title) for n in nodes]
            else "FAIL"
        }

    def printed_page(self, node_id):
        n = self.nodes[node_id]
        if n.reference.document_id not in self.printed_offsets:
            raise ValueError("printed_offset_unknown")
        return n.reference.page - self.printed_offsets[n.reference.document_id]

    @property
    def fingerprint(self):
        from dataclasses import asdict

        return digest(
            {
                "corpus": self.corpus.fingerprint,
                "nodes": [asdict(self.nodes[k]) for k in sorted(self.nodes)],
                "offsets": self.printed_offsets,
            }
        )


def read_bookmark_paths(pdf_path, document, *, expected_sha256):
    """Metadata only; bookmark extraction is not independent source verification."""
    import hashlib

    import pymupdf

    raw = pdf_path.read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != expected_sha256
        or document.document_sha256 != expected_sha256
    ):
        raise ValueError("source_pdf_changed")
    paths = []
    stack = []
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        for order, (level, title, page) in enumerate(doc.get_toc()):
            if level < 1 or level > len(stack) + 1 or not 1 <= page <= len(doc):
                raise ValueError("invalid_pdf_outline")
            stack = stack[: level - 1]
            stack.append(title)
            paths.append(
                {
                    "id": digest((document.document_id, order, tuple(stack))),
                    "path": list(stack),
                    "pdf_page_1based": page,
                    "document_id": document.document_id,
                    "source_verified": False,
                }
            )
    return paths
