"""Remembered Choice: the last AI Engine and Claude model, kept between runs in state.json."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast, get_args

from moodle_quiz_solver.config import CLAUDE_MODEL_CHOICES
from moodle_quiz_solver.domain import BackendKind
from moodle_quiz_solver.solver import app_cache_dir

STATE_FILE_NAME = "state.json"


@dataclass(frozen=True, slots=True)
class RememberedChoice:
    """Last chosen AI Engine and Claude model; None means "nothing (valid) remembered"."""

    backend: BackendKind | None = None
    claude_model: str | None = None


def default_state_path() -> Path:
    """Location of state.json in the app cache directory (next to the agy home)."""
    return app_cache_dir() / STATE_FILE_NAME


def load_remembered_choice(path: Path) -> RememberedChoice:
    """Read the remembered choice; a missing/corrupted file or unknown values give defaults."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return RememberedChoice()
    if not isinstance(raw, dict):
        return RememberedChoice()
    backend = raw.get("backend")
    claude_model = raw.get("claude_model")
    return RememberedChoice(
        backend=cast(BackendKind, backend) if backend in get_args(BackendKind) else None,
        claude_model=claude_model if claude_model in CLAUDE_MODEL_CHOICES else None,
    )


def save_remembered_choice(path: Path, choice: RememberedChoice) -> None:
    """Atomically write the remembered choice to `path` (temp file + replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"backend": choice.backend, "claude_model": choice.claude_model}, indent=2
    )
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
