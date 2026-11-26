"""Explicit local file/diagnostic intake commands; no evaluation is started."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .config import ConfigError, find_repo_root
from .diagnostic_sets import parse_fmt_pdf
from .exam_freeze import write_new
from .materials import ORIGINS, PURPOSES, MaterialStore, load_import_policy

IO_COMMANDS = {"material-register", "material-list", "material-preview", "fmt-import"}


def register_io_commands(sub):
    for name in ("material-register", "material-list", "material-preview"):
        p = sub.add_parser(name)
        p.add_argument("--registry", required=True)
        p.add_argument("--policy", required=True)
        if name == "material-register":
            p.add_argument("--files", nargs="+", required=True)
            p.add_argument("--purpose", choices=PURPOSES, required=True)
            p.add_argument("--origin", choices=ORIGINS, required=True)
            p.add_argument("--source-id", required=True)
            p.add_argument("--version", required=True)
        if name == "material-preview":
            p.add_argument("--material-id", required=True)
    p = sub.add_parser("fmt-import")
    p.add_argument("--file", required=True)
    p.add_argument("--sha", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--registry", required=True)
    p.add_argument("--policy", required=True)


def _registry(args):
    root = find_repo_root()
    registry = Path(args.registry)
    if (
        not registry.is_absolute()
        or ".." in registry.parts
        or not registry.resolve().is_relative_to((root / ".cache/evaluation-lab").resolve())
    ):
        raise ValueError("registry_must_be_lab_local")
    return MaterialStore(registry, load_import_policy(Path(args.policy)))


def run_io_command(args):
    try:
        store = _registry(args)
        if args.cmd == "material-register":
            result = {
                "files": store.register_many(
                    args.files,
                    purpose=args.purpose,
                    origin=args.origin,
                    source_id=args.source_id,
                    version=args.version,
                ),
                "evaluation_started": False,
                "gold_approved": False,
            }
        elif args.cmd == "fmt-import":
            # Source must first pass registry path/type/size/security checks.
            source = store._source(args.file)
            matches = [
                v
                for v in store.list_materials()
                if v.get("sha256") == args.sha and v.get("purpose") == "question_candidates"
            ]
            if not matches or matches[0]["source_path"] != str(source):
                raise ValueError("registered_question_source_required")
            diagnostic = parse_fmt_pdf(source, expected_sha256=args.sha)
            output = Path(args.out)
            if not output.is_absolute() or not output.resolve().is_relative_to(
                (find_repo_root() / ".cache/evaluation-lab").resolve()
            ):
                raise ValueError("diagnostic_output_must_be_lab_local")
            sha = write_new(output, asdict(diagnostic))
            result = {
                "dataset_id": diagnostic.dataset_id,
                "items": len(diagnostic.items),
                "sha256": sha,
                "status": "DRAFT",
                "evaluation_started": False,
            }
        else:
            rows = store.list_materials()
            if args.cmd == "material-preview":
                found = next((v for v in rows if v.get("material_id") == args.material_id), None)
                if found is None:
                    raise ValueError("material_not_found")
                result = {
                    "material_id": found["material_id"],
                    "extraction": found["extraction"],
                    "review_status": found["review_status"],
                }
            else:
                result = {
                    "materials": [
                        {
                            k: v[k]
                            for k in (
                                "material_id",
                                "purpose",
                                "file_type",
                                "version",
                                "review_status",
                            )
                            if k in v
                        }
                        for v in rows
                        if "material_id" in v
                    ],
                    "failures": sum(v.get("status") == "FAILED" for v in rows),
                }
    except (ValueError, OSError, TypeError, KeyError) as exc:
        raise ConfigError("local_import_invalid: " + str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if any(v.get("status") == "FAILED" for v in result.get("files", ())) else 0
