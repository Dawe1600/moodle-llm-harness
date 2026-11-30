"""Tests for the shared base of session-keeping CLI AI Engines, via a fake non-agy subclass."""

from __future__ import annotations

import inspect
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from moodle_quiz_solver import solver as solver_module
from moodle_quiz_solver.cancellation import InMemoryCancellation
from moodle_quiz_solver.exceptions import CancellationError, SolverError
from moodle_quiz_solver.solver import AgyTransport, SessionCliTransport, TransportRequest


class _Proc:
    def __init__(self, returncode: int, stdout: str, polls: int = 0) -> None:
        self.returncode = returncode
        self._stdout = stdout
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
        return self._stdout, "boom" if self.returncode else ""

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def kill(self) -> None:
        pass


class _FakeCliTransport(SessionCliTransport):
    engine_label = "fake CLI"

    def _build_cmd(
        self,
        request: TransportRequest,
        *,
        prompt: str,
        temp_dir: Path | None,
        session_id: str | None,
    ) -> list[str]:
        cmd = ["fake", "--prompt", prompt]
        if temp_dir is not None:
            cmd += ["--dir", str(temp_dir)]
        if session_id:
            cmd += ["--resume", session_id]
        return cmd

    def _process_kwargs(self) -> dict[str, Any]:
        return {"cwd": "/fake"}

    session_id_field = "session"

    def _parse_payload(self, envelope: Mapping[str, Any]) -> str:
        return str(envelope["result"])


def _make(
    procs: list[_Proc], calls: list[tuple[list[str], dict[str, Any]]], **kw: Any
) -> _FakeCliTransport:
    def popen(cmd: list[str], **kwargs: Any) -> _Proc:
        calls.append((cmd, kwargs))
        return procs.pop(0)

    return _FakeCliTransport(popen_fn=popen, sleep_fn=lambda _s: None, **kw)


def _req(images: tuple[bytes, ...] = ()) -> TransportRequest:
    return TransportRequest(system_prompt="SYS", prompt="Q?", materials=(), images=images)


def test_subclass_controls_cmd_kwargs_and_session_field() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    t = _make(
        [_Proc(0, json.dumps({"result": "A1", "session": "s-1"})), _Proc(0, json.dumps({"result": "A2"}))],
        calls,
    )
    assert t.generate(_req()) == "A1"
    assert t.generate(_req()) == "A2"
    assert calls[0][1]["cwd"] == "/fake"
    assert "--resume" not in calls[0][0]
    assert calls[1][0][-2:] == ["--resume", "s-1"]


def test_images_are_written_to_temp_dir_and_cleaned_up() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    t = _make([_Proc(0, json.dumps({"result": "A"}))], calls)
    t.generate(_req(images=(b"png",)))
    temp_dir = Path(calls[0][0][calls[0][0].index("--dir") + 1])
    assert "image_0.png" in calls[0][0][2]
    assert not temp_dir.exists()


def test_failed_session_call_retries_once_without_session() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    t = _make(
        [
            _Proc(0, json.dumps({"result": "A", "session": "s-1"})),
            _Proc(1, ""),
            _Proc(0, json.dumps({"result": "B"})),
        ],
        calls,
    )
    t.generate(_req())
    assert t.generate(_req()) == "B"
    assert "--resume" in calls[1][0]
    assert "--resume" not in calls[2][0]


def test_failure_message_uses_engine_label() -> None:
    t = _make([_Proc(1, "")], [])
    with pytest.raises(SolverError, match="fake CLI failed: boom"):
        t.generate(_req())


def test_reset_session_discards_in_flight_session_id() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    holder: dict[str, _FakeCliTransport] = {}

    class _ResettingProc(_Proc):
        def communicate(self) -> tuple[str, str]:
            holder["t"].reset_session()
            return super().communicate()

    t = _make(
        [_ResettingProc(0, json.dumps({"result": "W", "session": "old"})), _Proc(0, json.dumps({"result": "A"}))],
        calls,
    )
    holder["t"] = t
    assert t.warm_up(_req()) == "W"
    t.generate(_req())
    assert "--resume" not in calls[1][0]


def test_cancellation_terminates_running_process() -> None:
    cancellation = InMemoryCancellation()
    proc = _Proc(0, "{}", polls=100)

    def popen(cmd: list[str], **kwargs: Any) -> _Proc:
        return proc

    def sleep(_s: float) -> None:
        cancellation.trigger()

    t = _FakeCliTransport(popen_fn=popen, sleep_fn=sleep, cancellation=cancellation)
    with pytest.raises(CancellationError):
        t.generate(_req())
    assert proc.terminated


def test_base_cannot_be_instantiated_without_hooks() -> None:
    with pytest.raises(TypeError):
        SessionCliTransport()  # type: ignore[abstract]


def test_agy_transport_is_a_session_cli_subclass() -> None:
    assert issubclass(AgyTransport, SessionCliTransport)


def test_base_contains_nothing_agy_specific() -> None:
    source = inspect.getsource(SessionCliTransport)
    for token in ("agy", "--conversation", "conversation_id", "USERPROFILE", '"HOME"'):
        assert token not in source
    assert solver_module.SessionCliTransport is SessionCliTransport
