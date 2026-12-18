"""Shared helpers for offline tests (stdlib unittest, no network)."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = ROOT / ".test-tmp"


def new_workdir(label: str = "test") -> Path:
    """Create a normal-permission temporary directory under the repository."""
    path = TMP_ROOT / f"{label}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cleanup(path: Path | None) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)
