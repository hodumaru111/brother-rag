"""Frozen synthetic exams reuse the Phase1 engine, Store and verified Export."""

from __future__ import annotations

from pathlib import Path

from .config import LabConfig
from .contracts import Mode
from .exam import exam_jsonl, gold_jsonl, sha256_text
from .exam_freeze import FreezeError, read_pinned, verify_frozen, zero_mock_profile
from .providers import SyntheticBundle

SNAPSHOT_NAME = "frozen_exam.json"


class FrozenExamProvider:
    def __init__(self, path: Path, expected_sha256: str, use_kind: str = "REPLAY"):
        if use_kind not in {"NEW", "REGRESSION", "REPLAY"}:
            raise FreezeError("exam_kind_not_implemented")
        self.use_kind = use_kind
        self.path = path
        self.expected_sha256 = expected_sha256
        self.value, self.raw = read_pinned(path, expected_sha256)
        verify_frozen(self.value)

    def check_config(self, cfg: LabConfig) -> None:
        value, _ = read_pinned(self.path, self.expected_sha256)
        verify_frozen(value)
        if (cfg.questions, cfg.seed, cfg.difficulty.value, cfg.reuse_exam, cfg.adapter) != (
            value["profile"]["question_count"],
            value["seed"],
            value["difficulty"],
            True,
            "mock",
        ):
            raise FreezeError("frozen_config_mismatch")

    def supply(self, cfg: LabConfig, round_index: int) -> SyntheticBundle:
        self.check_config(cfg)
        value, _ = read_pinned(self.path, self.expected_sha256)
        items, gold = verify_frozen(value)
        return SyntheticBundle(
            tuple(items),
            tuple(gold),
            sha256_text(exam_jsonl({round_index: items})),
            sha256_text(gold_jsonl({round_index: gold})),
        )

    def install(self, out: Path) -> dict:
        value, raw = read_pinned(self.path, self.expected_sha256)
        verify_frozen(value)
        with (out / SNAPSHOT_NAME).open("xb") as stream:
            stream.write(raw)
            stream.flush()
        return {
            "use_kind": self.use_kind,
            "scope": value["scope"],
            "file_sha256": self.expected_sha256,
            "exam_sha256": value["exam_sha256"],
            "gold_sha256": value["gold_sha256"],
            "review_fingerprint": value["review_fingerprint"],
            "profile_fingerprint": value["profile_fingerprint"],
        }


def verify_run_binding(store, cfg: LabConfig, out: Path) -> None:
    binding = store.get_meta("frozen_exam_binding")
    if not binding:
        return
    if binding.get("use_kind") not in {"NEW", "REGRESSION", "REPLAY"}:
        raise FreezeError("invalid_run_exam_kind")
    value, _ = read_pinned(out / SNAPSHOT_NAME, binding["file_sha256"])
    items, gold = verify_frozen(value)
    expected = {
        key: value[key]
        for key in (
            "scope",
            "exam_sha256",
            "gold_sha256",
            "review_fingerprint",
            "profile_fingerprint",
        )
    }
    if any(binding.get(key) != val for key, val in expected.items()):
        raise FreezeError("run_binding_mismatch")
    if (cfg.questions, cfg.seed, cfg.difficulty.value, cfg.reuse_exam, cfg.adapter) != (
        len(items),
        value["seed"],
        value["difficulty"],
        True,
        "mock",
    ):
        raise FreezeError("run_config_mismatch")
    exams, golds = store.load_exam()
    if set(exams) != set(range(cfg.repeat)) or set(golds) != set(exams):
        raise FreezeError("run_round_mapping_mismatch")
    if any(exams[r] != items or golds[r] != gold for r in exams):
        raise FreezeError("run_exam_changed")


def run_frozen(
    path: Path,
    sha256: str,
    *,
    run_id: str,
    stop=None,
    repo_root: Path | None = None,
    base_dir: str | Path | None = None,
    emit=print,
    use_kind: str = "REPLAY",
):
    from .contracts import Difficulty
    from .engine import start_run

    provider = FrozenExamProvider(path, sha256, use_kind=use_kind)
    value = provider.value
    cfg = LabConfig(
        run_id=run_id,
        mode=Mode.CUSTOM,
        questions=len(value["items"]),
        seed=value["seed"],
        difficulty=Difficulty(value["difficulty"]),
        reuse_exam=True,
        mock=zero_mock_profile(),
    )
    return start_run(
        cfg, stop=stop, repo_root=repo_root, base_dir=base_dir, emit=emit, frozen_provider=provider
    )


def read_frozen_export(out: Path):
    from .export import read_verified_export
    from .storage import Store

    if not (out / SNAPSHOT_NAME).is_file():
        raise FreezeError("not_a_frozen_run")
    verified = read_verified_export(out, require_current=True)
    store = Store(out)
    try:
        cfg = LabConfig.from_json(store.get_meta("config"))
        if not store.get_meta("frozen_exam_binding"):
            raise FreezeError("not_a_frozen_run")
        verify_run_binding(store, cfg, out)
    finally:
        store.close()
    return verified
