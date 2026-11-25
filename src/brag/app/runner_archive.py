"""Opt-in VM-only archive of the team's Runner exchanges."""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

KST = timezone(timedelta(hours=9), "KST")
RUNNER_ID = re.compile(r"r-[A-Za-z0-9_.-]{1,62}\Z")
DAILY_ARCHIVE = re.compile(r"\d{4}-\d{2}-\d{2}\.jsonl\Z")
DEFAULT_MAX_BYTES = 64 * 1024 * 1024


def is_runner_request_id(request_id: str | None) -> bool:
    return bool(
        request_id
        and not request_id.startswith("r-local-check")
        and RUNNER_ID.fullmatch(request_id)
    )


class ArchiveCapacityExceeded(OSError):
    """The private archive has reached its storage budget."""


class RunnerArchive:
    def __init__(self, directory: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        info = directory.lstat()
        if not directory.is_absolute() or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Runner archive needs an absolute directory path")
        if max_bytes <= 0:
            raise ValueError("Runner archive requires a positive storage limit")
        self._require_private(info)
        self.directory = directory
        self.max_bytes = max_bytes
        self._lock = Lock()

    @staticmethod
    def _require_private(info: os.stat_result) -> None:
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise PermissionError(
                "Runner archive requires service-user ownership and private permissions"
            )

    def append(self, received_at: datetime, request_id: str, question: str, body: bytes) -> None:
        timestamp = received_at.astimezone(KST)
        record = {
            "timestamp_kst": timestamp.isoformat(),
            "request_id": request_id,
            "question": question,
            "response": json.loads(body),
        }
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode()
        path = self.directory / f"{timestamp.date()}.jsonl"
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        with self._lock:
            with os.scandir(self.directory) as entries:
                used_bytes = sum(
                    entry.stat(follow_symlinks=False).st_size
                    for entry in entries
                    if DAILY_ARCHIVE.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                )
            if used_bytes + len(line) > self.max_bytes:
                raise ArchiveCapacityExceeded("Runner archive storage limit reached")
            fd = os.open(path, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise PermissionError("Runner archive requires a regular, unlinked file target")
                self._require_private(info)
                if os.write(fd, line) != len(line):
                    os.ftruncate(fd, info.st_size)
                    raise OSError("Incomplete Runner archive write")
            finally:
                os.close(fd)
