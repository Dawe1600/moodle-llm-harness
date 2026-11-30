from __future__ import annotations

import json
from pathlib import Path

import pytest

from moodle_quiz_solver.config import CLAUDE_OPUS_MODEL
from moodle_quiz_solver.runtime_state import (
    RememberedChoice,
    default_state_path,
    load_remembered_choice,
    save_remembered_choice,
)


def test_save_then_load_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "state.json"
    save_remembered_choice(path, RememberedChoice(backend="claude", claude_model=CLAUDE_OPUS_MODEL))
    assert load_remembered_choice(path) == RememberedChoice("claude", CLAUDE_OPUS_MODEL)
    assert not list(path.parent.glob("*.tmp"))


def test_missing_file_gives_empty_choice(tmp_path: Path) -> None:
    assert load_remembered_choice(tmp_path / "state.json") == RememberedChoice()


@pytest.mark.parametrize("content", ["{not json", "[]", '"x"'])
def test_corrupted_file_gives_empty_choice(tmp_path: Path, content: str) -> None:
    path = tmp_path / "state.json"
    path.write_text(content, encoding="utf-8")
    assert load_remembered_choice(path) == RememberedChoice()


def test_unknown_values_are_ignored_independently(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"backend": "gpt", "claude_model": CLAUDE_OPUS_MODEL}), encoding="utf-8")
    assert load_remembered_choice(path) == RememberedChoice(None, CLAUDE_OPUS_MODEL)
    path.write_text(json.dumps({"backend": "api", "claude_model": "claude-x"}), encoding="utf-8")
    assert load_remembered_choice(path) == RememberedChoice("api", None)


def test_default_state_path_lives_in_app_cache_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert default_state_path() == tmp_path / "moodle-llm-harness" / "state.json"
