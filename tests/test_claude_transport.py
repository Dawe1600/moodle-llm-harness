"""Tests for the Claude Code AI Engine transport (fake popen only, never the real CLI)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from moodle_quiz_solver.cancellation import InMemoryCancellation
from moodle_quiz_solver.domain import ReferenceMaterial
from moodle_quiz_solver.exceptions import CancellationError, SolverError
from moodle_quiz_solver.solver import (
    ANSWER_SCHEMA,
    ClaudeTransport,
    SessionCliTransport,
    TransportRequest,
)

ANSWER = {"answer_type": "radio", "selected_indices": [1], "reasoning": "ok"}


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "", polls: int = 0) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self._polls = polls
        self.terminated = False

    def poll(self) -> int | None:
        if self.terminated:
            return self.returncode
        if self._polls > 0:
            self._polls -= 1
            return None
        return self.returncode

    def communicate(self) -> tuple[str, str]:
        return self._stdout, self._stderr

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        pass


def _env(session: str | None = "s-1", **extra: Any) -> str:
    data: dict[str, Any] = {"type": "result", "is_error": False, "structured_output": ANSWER}
    if session:
        data["session_id"] = session
    data.update(extra)
    return json.dumps(data)


Calls = list[tuple[list[str], dict[str, Any]]]


def _make(
    procs: list[_Proc], calls: Calls, tmp_path: Path, model: str = "claude-sonnet-5-5", **kw: Any
) -> ClaudeTransport:
    def popen(cmd: list[str], **kwargs: Any) -> _Proc:
        calls.append((cmd, kwargs))
        return procs.pop(0)

    return ClaudeTransport(
        claude_bin="/usr/bin/claude",
        model=model,
        workdir=tmp_path / "claude-work",
        popen_fn=popen,
        sleep_fn=lambda _s: None,
        **kw,
    )


def _req(tmp_path: Path, images: tuple[bytes, ...] = ()) -> TransportRequest:
    mat_dir = tmp_path / "materials"
    mat_dir.mkdir(exist_ok=True)
    mat = mat_dir / "wyklad.pdf"
    mat.write_text("x", encoding="utf-8")
    return TransportRequest(
        system_prompt="Jesteś ekspertem od matematyki.",
        prompt="2+2?",
        materials=(ReferenceMaterial(path=mat),),
        images=images,
    )


def _flag(cmd: list[str], name: str) -> str:
    return cmd[cmd.index(name) + 1]


def test_claude_is_session_cli_subclass() -> None:
    assert issubclass(ClaudeTransport, SessionCliTransport)


def test_command_has_required_flags_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", "/home/real-user")
    calls: Calls = []
    t = _make([_Proc(stdout=_env())], calls, tmp_path)
    request = _req(tmp_path)
    assert json.loads(t.generate(request)) == ANSWER

    cmd, kwargs = calls[0]
    assert cmd[0] == "/usr/bin/claude"
    assert "-p" in cmd
    assert _flag(cmd, "--model") == "claude-sonnet-5-5"
    assert _flag(cmd, "--effort") == "medium"
    assert _flag(cmd, "--output-format") == "json"
    assert json.loads(_flag(cmd, "--json-schema")) == ANSWER_SCHEMA
    assert _flag(cmd, "--system-prompt") == request.system_prompt
    tools_idx = cmd.index("--tools")
    assert cmd[tools_idx + 1 : tools_idx + 4] == ["Read", "Glob", "Grep"]
    allowed_idx = cmd.index("--allowedTools")
    assert cmd[allowed_idx + 1 : allowed_idx + 4] == ["Read", "Glob", "Grep"]
    assert _flag(cmd, "--setting-sources") == ""
    assert "--strict-mcp-config" in cmd
    assert "--disable-slash-commands" in cmd
    assert _flag(cmd, "--add-dir") == str(tmp_path / "materials")
    for forbidden in ("--dangerously-skip-permissions", "--no-session-persistence", "--bare", "--resume"):
        assert forbidden not in cmd

    prompt = cmd[-1]
    assert request.system_prompt not in prompt
    assert "wyklad.pdf" in prompt and "2+2?" in prompt

    workdir = Path(kwargs["cwd"])
    assert workdir == tmp_path / "claude-work"
    assert workdir.is_dir() and not any(workdir.iterdir())
    assert kwargs.get("env", os.environ)["HOME"] == "/home/real-user"


def test_warm_up_stores_session_and_next_solve_resumes_without_materials(tmp_path: Path) -> None:
    calls: Calls = []
    t = _make([_Proc(stdout=_env("s-warm")), _Proc(stdout=_env("s-warm"))], calls, tmp_path)
    request = _req(tmp_path)
    t.warm_up(request)
    t.generate(request)
    resumed = calls[1][0]
    assert _flag(resumed, "--resume") == "s-warm"
    assert _flag(resumed, "--system-prompt") == request.system_prompt
    assert "wyklad.pdf" not in resumed[-1]
    assert "2+2?" in resumed[-1]


@pytest.mark.parametrize(
    "failing",
    [_Proc(returncode=1, stderr="session gone"), _Proc(stdout=_env(None, is_error=True, result="No conversation"))],
)
def test_resume_failure_retries_once_without_session(tmp_path: Path, failing: _Proc) -> None:
    calls: Calls = []
    t = _make([_Proc(stdout=_env("s-1")), failing, _Proc(stdout=_env("s-2"))], calls, tmp_path)
    request = _req(tmp_path)
    t.generate(request)
    assert json.loads(t.generate(request)) == ANSWER
    assert "--resume" in calls[1][0]
    assert "--resume" not in calls[2][0]
    assert "wyklad.pdf" in calls[2][0][-1]


def test_double_failure_raises_readable_solver_error(tmp_path: Path) -> None:
    t = _make(
        [
            _Proc(stdout=_env("s-1")),
            _Proc(stdout=_env(None, is_error=True, result="overloaded")),
            _Proc(stdout=_env(None, is_error=True, result="still overloaded")),
        ],
        [],
        tmp_path,
    )
    request = _req(tmp_path)
    t.generate(request)
    with pytest.raises(SolverError, match="Claude Code failed: still overloaded"):
        t.generate(request)


def test_is_error_without_session_is_a_solver_error(tmp_path: Path) -> None:
    t = _make([_Proc(stdout=_env(None, is_error=True, result="bad"))], [], tmp_path)
    with pytest.raises(SolverError, match="Claude Code failed: bad"):
        t.generate(_req(tmp_path))


def test_payload_falls_back_to_result_string(tmp_path: Path) -> None:
    stdout = json.dumps({"is_error": False, "result": json.dumps(ANSWER), "session_id": "s"})
    t = _make([_Proc(stdout=stdout)], [], tmp_path)
    assert json.loads(t.generate(_req(tmp_path))) == ANSWER


def test_string_structured_output_is_used(tmp_path: Path) -> None:
    stdout = json.dumps({"structured_output": '{"a": 1}', "result": "ignored"})
    t = _make([_Proc(stdout=stdout)], [], tmp_path)
    assert t.generate(_req(tmp_path)) == '{"a": 1}'


def test_empty_envelope_raises(tmp_path: Path) -> None:
    t = _make([_Proc(stdout=json.dumps({"structured_output": "", "result": " "}))], [], tmp_path)
    with pytest.raises(SolverError, match="Claude Code"):
        t.generate(_req(tmp_path))


def test_cancellation_kills_claude_process(tmp_path: Path) -> None:
    cancellation = InMemoryCancellation()
    proc = _Proc(stdout=_env(), polls=100)
    calls: Calls = []

    def popen(cmd: list[str], **kwargs: Any) -> _Proc:
        calls.append((cmd, kwargs))
        return proc

    t = ClaudeTransport(
        claude_bin="claude",
        model="m",
        workdir=tmp_path / "w",
        cancellation=cancellation,
        popen_fn=popen,
        sleep_fn=lambda _s: cancellation.trigger(),
    )
    with pytest.raises(CancellationError):
        t.generate(_req(tmp_path))
    assert proc.terminated


def test_reset_session_discards_in_flight_session_id(tmp_path: Path) -> None:
    calls: Calls = []
    holder: dict[str, ClaudeTransport] = {}

    class _ResettingProc(_Proc):
        def communicate(self) -> tuple[str, str]:
            holder["t"].reset_session()
            return super().communicate()

    t = _make([_ResettingProc(stdout=_env("old")), _Proc(stdout=_env("new"))], calls, tmp_path)
    holder["t"] = t
    t.warm_up(_req(tmp_path))
    t.generate(_req(tmp_path))
    assert "--resume" not in calls[1][0]


def test_images_go_to_temp_add_dir_and_are_cleaned_up(tmp_path: Path) -> None:
    calls: Calls = []
    t = _make([_Proc(stdout=_env())], calls, tmp_path)
    t.generate(_req(tmp_path, images=(b"png",)))
    cmd = calls[0][0]
    add_dirs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-dir"]
    temp_dirs = [Path(d) for d in add_dirs if d != str(tmp_path / "materials")]
    assert len(temp_dirs) == 1
    assert str(temp_dirs[0] / "image_0.png") in cmd[-1]
    assert not temp_dirs[0].exists()


@pytest.mark.parametrize(
    ("model", "fallback"),
    [
        ("claude-opus-5-5", "claude-sonnet-5-5"),
        ("claude-sonnet-5-5", None),
        ("my-custom-model", None),
    ],
)
def test_fallback_model_only_for_opus(tmp_path: Path, model: str, fallback: str | None) -> None:
    calls: Calls = []
    transport = _make([_Proc(stdout=_env())], calls, tmp_path, model=model)
    transport.generate(_req(tmp_path))
    cmd = calls[0][0]
    assert _flag(cmd, "--model") == model
    if fallback is None:
        assert "--fallback-model" not in cmd
    else:
        assert _flag(cmd, "--fallback-model") == fallback
        assert cmd.index("--fallback-model") < cmd.index("--")
