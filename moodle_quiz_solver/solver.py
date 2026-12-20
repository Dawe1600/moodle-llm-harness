"""Deep Solver module with Reference Material caching and AI model-transport adapters."""

from __future__ import annotations

import csv
import importlib
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast, runtime_checkable

from moodle_quiz_solver.cancellation import Cancellation
from moodle_quiz_solver.config import CLAUDE_DEFAULT_MODEL, CLAUDE_OPUS_MODEL
from moodle_quiz_solver.domain import (
    SPREADSHEET_MATERIAL_SUFFIXES,
    SUPPORTED_MATERIAL_SUFFIXES,
    Answer,
    AnswerType,
    Question,
    ReferenceMaterial,
    SubjectProfile,
)
from moodle_quiz_solver.exceptions import CancellationError, SolverError

_T = TypeVar("_T")
_VALID_ANSWER_TYPES: tuple[AnswerType, ...] = ("radio", "checkbox", "text", "select")
_QUESTION_LABEL = "PYTANIE Z MOODLE:\n"
_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "answer_type": {
            "type": "string",
            "enum": list(_VALID_ANSWER_TYPES),
            "description": "Typ odpowiedzi na Moodle.",
        },
        "selected_indices": {
            "type": "array",
            "items": {"type": "integer"},
            "description": "Indeksy poprawnych opcji (np. [0] lub [1, 2]) dla radio/checkbox.",
        },
        "selected_options": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Lista dokładnych tekstów opcji dla pytań typu select.",
        },
        "text_answers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Lista dokładnych odpowiedzi do wpisania w polach tekstowych.",
        },
        "reasoning": {
            "type": "string",
            "description": "Krótkie (1-2 zdania) uzasadnienie wyboru odpowiedzi.",
        },
    },
    "required": ["answer_type", "reasoning"],
}


@dataclass(frozen=True, slots=True)
class TransportRequest:
    """Normalized request passed from Solver to a ModelTransport."""

    prompt: str
    system_prompt: str
    materials: tuple[ReferenceMaterial, ...]
    images: tuple[bytes, ...]


WARM_UP_PROMPT = (
    "ROZGRZEWANIE SESJI: zanim padnie pierwsze pytanie, przeczytaj teraz w całości każdy z "
    "powyższych materiałów źródłowych (definicje, wzory, numery stron) i zapamiętaj je na "
    "potrzeby kolejnych pytań w tej rozmowie. Potwierdź gotowość: zwróć JSON zgodny ze "
    'schematem z answer_type "text", a w polu reasoning wypisz przeczytane pliki.\n'
    + json.dumps(ANSWER_SCHEMA, ensure_ascii=False)
)


@runtime_checkable
class WarmableTransport(Protocol):
    """Optional ModelTransport extension for backends that keep a conversation (Session Warm-up)."""

    def warm_up(self, request: TransportRequest) -> str:
        """Open a fresh conversation with the session context and return the raw response."""
        ...


class ModelTransport(Protocol):
    """Internal seam for AI backend adapters."""

    def generate(self, request: TransportRequest) -> str:
        """Send a prompt, materials, and images to the AI backend and return raw response text."""
        ...

    def reset_session(self) -> None:
        """Reset any session state held by the transport."""
        ...


def _check_cancelled(cancellation: Cancellation | None) -> None:
    if cancellation is not None:
        cancellation.raise_if_cancelled()


def _strip_markdown_fences(raw: str) -> str:
    stripped = raw.strip()
    match = _FENCE_RE.search(stripped)
    if match is not None:
        return match.group(1).strip()
    return stripped


def _require_typed_tuple(
    raw: Any,
    field_name: str,
    predicate: Callable[[Any], bool],
    expected_desc: str,
) -> tuple[Any, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(predicate(item) for item in raw):
        raise SolverError(f"Field '{field_name}' must be a list of {expected_desc}.")
    return tuple(raw)


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value: Any) -> bool:
    return isinstance(value, str)


def _parse_answer(raw_text: str) -> Answer:
    cleaned = _strip_markdown_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise SolverError(f"Model returned invalid JSON: {exc}") from exc

    if not isinstance(parsed, Mapping):
        raise SolverError("Model JSON payload must be an object.")

    answer_type = parsed.get("answer_type")
    if answer_type not in _VALID_ANSWER_TYPES:
        raise SolverError(f"Invalid or missing 'answer_type': {answer_type!r}.")

    reasoning = parsed.get("reasoning")
    if not isinstance(reasoning, str):
        raise SolverError("Field 'reasoning' must be a string.")

    selected_indices = cast(
        tuple[int, ...],
        _require_typed_tuple(
            parsed.get("selected_indices"), "selected_indices", _is_strict_int, "integers"
        ),
    )
    selected_options = cast(
        tuple[str, ...],
        _require_typed_tuple(
            parsed.get("selected_options"), "selected_options", _is_str, "strings"
        ),
    )

    if "text_answers" in parsed and parsed["text_answers"] is not None:
        text_answers = cast(
            tuple[str, ...],
            _require_typed_tuple(parsed["text_answers"], "text_answers", _is_str, "strings"),
        )
    elif "text_answer" in parsed and parsed["text_answer"] is not None:
        legacy = parsed["text_answer"]
        if not isinstance(legacy, str):
            raise SolverError("Legacy field 'text_answer' must be a string.")
        text_answers = (legacy,)
    else:
        text_answers = ()

    return Answer(
        answer_type=cast(AnswerType, answer_type),
        reasoning=reasoning,
        selected_indices=selected_indices,
        selected_options=selected_options,
        text_answers=text_answers,
    )


def _build_question_prompt(question: Question) -> str:
    parts: list[str] = [f"Treść:\n{question.prompt}"]
    if question.image_bytes:
        parts.append(f"[Załączono {len(question.image_bytes)} obrazek(ów) do pytania]")
    if question.options:
        option_lines = "\n".join(f"Opcja {idx}: {opt}" for idx, opt in enumerate(question.options))
        parts.append(f"Dostępne opcje:\n{option_lines}")
    if question.question_type is not None:
        parts.append(f"Oczekiwany typ odpowiedzi (answer_type): {question.question_type}")
    if question.question_type == "text":
        parts.append(
            f"Liczba pól odpowiedzi: {question.slot_count}\n"
            f"Pole text_answers musi mieć dokładnie {question.slot_count} element(y), po jednym "
            "na pole. Znaki podkreślenia w treści (np. „_ , _”) pokazują format cyfr w jednym "
            "polu, a nie osobne pola."
        )
    elif question.slot_count > 1:
        parts.append(f"Liczba pól odpowiedzi: {question.slot_count}")
    parts.append(
        "Zwróć wynik wyłącznie w formacie JSON zgodnym ze schematem:\n"
        + json.dumps(ANSWER_SCHEMA, ensure_ascii=False)
    )
    return "\n\n".join(parts)


def _slot_mismatch(question: Question, answer: Answer) -> str | None:
    """Describe an Answer that fills more fields than the Question has or leaves one empty."""
    if question.question_type == "text" and not any(t.strip() for t in answer.text_answers):
        return (
            "text_answers jest puste lub zawiera tylko puste pola. Podaj konkretną wartość; "
            "jeśli brakuje danych, poszukaj ich w materiałach źródłowych."
        )
    if question.question_type == "text" and len(answer.text_answers) > question.slot_count:
        return (
            f"text_answers ma {len(answer.text_answers)} element(y), a pytanie ma tylko "
            f"{question.slot_count} pole(a) tekstowe."
        )
    if question.question_type == "select" and len(answer.selected_options) > question.slot_count:
        return (
            f"selected_options ma {len(answer.selected_options)} element(y), a pytanie ma tylko "
            f"{question.slot_count} list(y) rozwijane."
        )
    return None


def spreadsheet_to_csv_text(path: Path) -> str:
    """Render every sheet of an .xlsx workbook as CSV, with a header line per sheet.

    Cells keep the values Excel last calculated, so formulas appear as their results.
    """
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises many unrelated types for unreadable files
        raise SolverError(f"Nie udało się odczytać arkusza '{path.name}': {exc}") from exc
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    try:
        for sheet in workbook.worksheets:
            buffer.write(f"# Arkusz: {sheet.title}\n")
            for row in sheet.iter_rows(values_only=True):
                if all(cell is None for cell in row):
                    continue
                writer.writerow("" if cell is None else cell for cell in row)
    finally:
        workbook.close()
    return buffer.getvalue()


class Solver:
    """Deep quiz solver orchestrating Reference Material caching, prompting, and validation."""

    def __init__(
        self,
        profile: SubjectProfile,
        transport: ModelTransport,
        cancellation: Cancellation | None = None,
        *,
        converted_materials_dir: Path | None = None,
    ) -> None:
        self._profile = profile
        self._transport = transport
        self._cancellation = cancellation
        self._converted_materials_dir = converted_materials_dir
        self._cached_materials: tuple[ReferenceMaterial, ...] | None = None

    def _load_materials(self) -> tuple[ReferenceMaterial, ...]:
        if self._cached_materials is not None:
            return self._cached_materials

        loaded: list[ReferenceMaterial] = []
        for path in self._profile.materials_paths:
            if not path.exists() or not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix not in SUPPORTED_MATERIAL_SUFFIXES:
                continue
            if suffix == ".pdf":
                loaded.append(ReferenceMaterial(path=path, raw_bytes=path.read_bytes()))
            elif suffix in SPREADSHEET_MATERIAL_SUFFIXES:
                loaded.append(self._convert_spreadsheet(path))
            else:
                loaded.append(
                    ReferenceMaterial(path=path, content=path.read_text(encoding="utf-8"))
                )
        self._cached_materials = tuple(loaded)
        return self._cached_materials

    def _convert_spreadsheet(self, path: Path) -> ReferenceMaterial:
        """Turn a workbook into CSV text saved on disk, since CLI engines cannot read .xlsx."""
        content = spreadsheet_to_csv_text(path)
        target_dir = self._converted_materials_dir or app_cache_dir() / "converted-materials"
        target_dir.mkdir(parents=True, exist_ok=True)
        csv_path = target_dir / f"{path.stem}.csv"
        csv_path.write_text(content, encoding="utf-8", newline="")
        return ReferenceMaterial(path=csv_path, content=content)

    def solve(self, question: Question) -> Answer:
        """Solve a single Question using cached Reference Materials and the ModelTransport."""
        _check_cancelled(self._cancellation)

        materials = self._load_materials()
        prompt = _build_question_prompt(question)
        request = TransportRequest(
            prompt=prompt,
            system_prompt=self._profile.system_prompt,
            materials=materials,
            images=question.image_bytes,
        )
        answer = _parse_answer(self._transport.generate(request))
        problem = _slot_mismatch(question, answer)
        if problem is None:
            return answer

        _check_cancelled(self._cancellation)
        retry = TransportRequest(
            prompt=f"POPRAW ODPOWIEDŹ: {problem}\n\n{prompt}",
            system_prompt=request.system_prompt,
            materials=request.materials,
            images=request.images,
        )
        answer = _parse_answer(self._transport.generate(retry))
        problem = _slot_mismatch(question, answer)
        if problem is not None:
            raise SolverError(problem)
        return answer

    def warm_up(self) -> bool:
        """Run a Session Warm-up; return False when the transport has no conversation to warm.

        Raises SolverError (or CancellationError) when the warm-up fails; the next Question then
        simply falls back to sending the full session context.
        """
        transport = self._transport
        if not isinstance(transport, WarmableTransport):
            return False
        _check_cancelled(self._cancellation)
        request = TransportRequest(
            prompt=WARM_UP_PROMPT,
            system_prompt=self._profile.system_prompt,
            materials=self._load_materials(),
            images=(),
        )
        # Validated only to confirm the model followed the schema; the content is not used.
        _parse_answer(transport.warm_up(request))
        return True

    def reset_session(self) -> None:
        """Clear cached Reference Materials and reset underlying transport session."""
        self._cached_materials = None
        self._transport.reset_session()


def app_cache_dir() -> Path:
    """Per-user app cache directory (`%LOCALAPPDATA%` or `~/.cache`, then `moodle-llm-harness`)."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".cache")
    return Path(base) / "moodle-llm-harness"


def default_agy_home() -> Path:
    """Persistent private agy home used for Agy Isolation (outside the repo)."""
    return app_cache_dir() / "agy-home"


def _terminate_process(proc: Any) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
    except OSError:
        pass


class SessionCliTransport(ABC):
    """Shared base for CLI AI Engines that keep a conversation (session) between calls.

    Owns the engine-agnostic parts: subprocess launch with cancellation polling, the lock
    serializing Session Warm-up vs. solve, the epoch invalidating results after
    `reset_session`, temp images, and one session-less retry. Subclasses only build the
    command, supply process kwargs (env/cwd) and parse the JSON envelope.
    """

    # Engine name used in error messages, e.g. "<label> failed: ...".
    engine_label: str
    # Name of the envelope field carrying the session id to resume.
    session_id_field: str
    # Whether the Subject Profile system instruction is pasted into the first prompt
    # (engines with a dedicated system-prompt flag set this to False).
    system_prompt_in_prompt: bool = True

    def __init__(
        self,
        *,
        cancellation: Cancellation | None = None,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        sleep_fn: Callable[[float], None] = time.sleep,
        poll_interval: float = 0.15,
    ) -> None:
        self._cancellation = cancellation
        self._popen = popen_fn
        self._sleep = sleep_fn
        self._poll_interval = poll_interval
        self._session_id: str | None = None
        # Serializes CLI calls (warm-up vs. solve); the epoch invalidates in-flight results.
        self._call_lock = threading.Lock()
        self._epoch = 0

    # --- subclass hooks -------------------------------------------------------------

    @abstractmethod
    def _build_cmd(
        self,
        request: TransportRequest,
        *,
        prompt: str,
        temp_dir: Path | None,
        session_id: str | None,
    ) -> list[str]:
        """Return the full CLI command (with session resume flag when `session_id` is set)."""

    def _process_kwargs(self) -> dict[str, Any]:
        """Extra Popen kwargs (e.g. env, cwd) for engine isolation."""
        return {}

    # Envelope text field used when `structured_output` is absent (None = no fallback).
    text_fallback_field: str | None = None

    def _parse_payload(self, envelope: Mapping[str, Any]) -> str:
        """Return `structured_output` (object or non-empty string), else the text field."""
        structured = envelope.get("structured_output")
        if isinstance(structured, Mapping):
            return json.dumps(structured, ensure_ascii=False)
        if isinstance(structured, str) and structured.strip():
            return structured
        if self.text_fallback_field is not None:
            text = envelope.get(self.text_fallback_field)
            if isinstance(text, str) and text.strip():
                return text
        raise SolverError(f"{self.engine_label} returned an empty response envelope.")

    def _build_prompt(
        self,
        request: TransportRequest,
        *,
        image_paths: list[Path],
        include_session_context: bool,
        prompt_label: str = _QUESTION_LABEL,
    ) -> str:
        parts: list[str] = []
        if include_session_context:
            if self.system_prompt_in_prompt:
                parts.append(f"INSTRUKCJA SYSTEMOWA:\n{request.system_prompt}")
            if request.materials:
                mat_list = "\n".join(f"- {m.path}" for m in request.materials)
                parts.append(
                    "GŁÓWNE MATERIAŁY ŹRÓDŁOWE (przeczytaj / przeszukaj je narzędziami przed "
                    "udzieleniem odpowiedzi, aby zachować pełną zgodność z wykładami):\n" + mat_list
                )
        if image_paths:
            img_list = "\n".join(f"- {p}" for p in image_paths)
            parts.append(
                "OBRAZKI Z PYTANIA (odczytaj je dokładnie z dysku, zwracając uwagę na wykresy, "
                "wzory i liczby):\n" + img_list
            )
        parts.append(prompt_label + request.prompt)
        return "\n\n".join(parts)

    # --- shared machinery -----------------------------------------------------------

    def reset_session(self) -> None:
        """Clear the preserved session id and discard any in-flight session result."""
        self._epoch += 1
        self._session_id = None

    def _acquire_call_lock(self) -> None:
        timeout = max(self._poll_interval, 0.01)
        while not self._call_lock.acquire(timeout=timeout):
            _check_cancelled(self._cancellation)

    def warm_up(self, request: TransportRequest) -> str:
        """Session Warm-up: start a fresh session that reads the session context."""
        self._acquire_call_lock()
        try:
            epoch = self._epoch
            returncode, stdout, stderr = self._run_once(
                request,
                image_paths=[],
                temp_dir=None,
                session_id=None,
                prompt_label="",
            )
            self._raise_on_failure(returncode, stderr, action="warm-up failed")
            return self._extract_envelope_payload(stdout, epoch=epoch)
        finally:
            self._call_lock.release()

    def _raise_on_failure(self, returncode: int, stderr: str, *, action: str) -> None:
        if returncode != 0:
            detail = stderr.strip() or f"exit code {returncode}"
            raise SolverError(f"{self.engine_label} {action}: {detail}")

    def _run_once(
        self,
        request: TransportRequest,
        *,
        image_paths: list[Path],
        temp_dir: Path | None,
        session_id: str | None,
        prompt_label: str = _QUESTION_LABEL,
    ) -> tuple[int, str, str]:
        _check_cancelled(self._cancellation)

        prompt = self._build_prompt(
            request,
            image_paths=image_paths,
            include_session_context=session_id is None,
            prompt_label=prompt_label,
        )
        cmd = self._build_cmd(
            request,
            prompt=prompt,
            temp_dir=temp_dir,
            session_id=session_id,
        )
        try:
            proc = self._popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                **self._process_kwargs(),
            )
        except OSError as exc:
            raise SolverError(f"Failed to launch {self.engine_label}: {exc}") from exc

        while proc.poll() is None:
            if self._cancellation is not None and self._cancellation.is_cancelled():
                _terminate_process(proc)
                self._cancellation.raise_if_cancelled()
            self._sleep(self._poll_interval)

        _check_cancelled(self._cancellation)

        stdout, stderr = proc.communicate()
        return int(proc.returncode), str(stdout or ""), str(stderr or "")

    def _extract_envelope_payload(self, stdout: str, *, epoch: int) -> str:
        try:
            envelope = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise SolverError(f"Failed to parse {self.engine_label} JSON envelope: {exc}") from exc

        if not isinstance(envelope, Mapping):
            raise SolverError(f"{self.engine_label} envelope must be a JSON object.")

        new_session_id = envelope.get(self.session_id_field)
        if isinstance(new_session_id, str) and new_session_id and epoch == self._epoch:
            self._session_id = new_session_id
        return self._parse_payload(envelope)

    def generate(self, request: TransportRequest) -> str:
        """Invoke the CLI with scoped temp images and retry once if a session errors.

        Waits for an in-flight Session Warm-up so the CLI never runs twice in parallel.
        """
        self._acquire_call_lock()
        try:
            return self._generate_locked(request)
        finally:
            self._call_lock.release()

    def _generate_locked(self, request: TransportRequest) -> str:
        epoch = self._epoch
        with tempfile.TemporaryDirectory(prefix="moodle_quiz_solver_") as tmp_dir:
            tmp_path = Path(tmp_dir)
            image_paths: list[Path] = []
            for idx, img_bytes in enumerate(request.images):
                img_path = tmp_path / f"image_{idx}.png"
                img_path.write_bytes(img_bytes)
                image_paths.append(img_path)

            temp_dir = tmp_path if image_paths else None
            used_session_id = self._session_id
            returncode, stdout, stderr = self._run_once(
                request,
                image_paths=image_paths,
                temp_dir=temp_dir,
                session_id=used_session_id,
            )

            if returncode != 0 and used_session_id is not None:
                self._session_id = None
                returncode, stdout, stderr = self._run_once(
                    request,
                    image_paths=image_paths,
                    temp_dir=temp_dir,
                    session_id=None,
                )

            self._raise_on_failure(returncode, stderr, action="failed")

            return self._extract_envelope_payload(stdout, epoch=epoch)


class AgyTransport(SessionCliTransport):
    """ModelTransport adapter for the `agy` CLI subprocess."""

    engine_label = "agy CLI"
    session_id_field = "conversation_id"
    text_fallback_field = "response"

    def __init__(
        self,
        *,
        agy_bin: str,
        model: str,
        cancellation: Cancellation | None = None,
        home_dir: Path | None = None,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        sleep_fn: Callable[[float], None] = time.sleep,
        poll_interval: float = 0.15,
    ) -> None:
        super().__init__(
            cancellation=cancellation,
            popen_fn=popen_fn,
            sleep_fn=sleep_fn,
            poll_interval=poll_interval,
        )
        self._agy_bin = agy_bin
        self._model = model
        # Agy Isolation: a private home keeps the user's agy MCP servers, hooks and plugins
        # (which cost ~35 s per call) out of quiz calls; it must persist for --conversation.
        self._home_dir = home_dir

    def _build_cmd(
        self,
        request: TransportRequest,
        *,
        prompt: str,
        temp_dir: Path | None,
        session_id: str | None,
    ) -> list[str]:
        schema_str = json.dumps(ANSWER_SCHEMA, ensure_ascii=False)
        cmd = [
            self._agy_bin,
            "--model",
            self._model,
            "--output-format",
            "json",
            "--json-schema",
            schema_str,
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
        ]
        seen_dirs: set[str] = set()
        for material in request.materials:
            parent = str(material.path.parent)
            if parent not in seen_dirs:
                seen_dirs.add(parent)
                cmd.extend(["--add-dir", parent])
        if temp_dir is not None:
            temp_str = str(temp_dir)
            if temp_str not in seen_dirs:
                cmd.extend(["--add-dir", temp_str])
        if session_id:
            cmd.extend(["--conversation", session_id])
        cmd.extend(["-p", prompt])
        return cmd

    def _process_kwargs(self) -> dict[str, Any]:
        """Private home (USERPROFILE/HOME) and an empty workspace dir for the agy process."""
        if self._home_dir is None:
            return {}
        workdir = self._home_dir / "workspace"
        workdir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["USERPROFILE"] = str(self._home_dir)
        env["HOME"] = str(self._home_dir)
        return {"env": env, "cwd": str(workdir)}


def default_claude_workdir() -> Path:
    """Empty private working directory for Claude Code calls (outside the repo)."""
    return app_cache_dir() / "claude-workdir"


_CLAUDE_TOOLS: tuple[str, ...] = ("Read", "Glob", "Grep")


class ClaudeTransport(SessionCliTransport):
    """ModelTransport adapter for the Claude Code CLI (`claude -p`)."""

    engine_label = "Claude Code"
    session_id_field = "session_id"
    text_fallback_field = "result"
    system_prompt_in_prompt = False

    def __init__(
        self,
        *,
        claude_bin: str,
        model: str,
        workdir: Path,
        cancellation: Cancellation | None = None,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        sleep_fn: Callable[[float], None] = time.sleep,
        poll_interval: float = 0.15,
    ) -> None:
        super().__init__(
            cancellation=cancellation,
            popen_fn=popen_fn,
            sleep_fn=sleep_fn,
            poll_interval=poll_interval,
        )
        self._claude_bin = claude_bin
        self._model = model
        self._workdir = workdir

    def _build_cmd(
        self,
        request: TransportRequest,
        *,
        prompt: str,
        temp_dir: Path | None,
        session_id: str | None,
    ) -> list[str]:
        cmd = [
            self._claude_bin,
            "-p",
            "--model",
            self._model,
            # Opus falls back to Sonnet when overloaded; other models run without a fallback.
            *(
                ["--fallback-model", CLAUDE_DEFAULT_MODEL]
                if self._model == CLAUDE_OPUS_MODEL
                else []
            ),
            "--effort",
            "medium",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(ANSWER_SCHEMA, ensure_ascii=False),
            # The Subject Profile instruction replaces Claude Code's default system prompt
            # on every call, including resumed ones.
            "--system-prompt",
            request.system_prompt,
            "--tools",
            *_CLAUDE_TOOLS,
            "--allowedTools",
            *_CLAUDE_TOOLS,
            # Isolation: no user/project settings (hooks, plugins, CLAUDE.md), no MCP servers.
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--disable-slash-commands",
        ]
        dirs = list(dict.fromkeys(str(m.path.parent) for m in request.materials))
        if temp_dir is not None and str(temp_dir) not in dirs:
            dirs.append(str(temp_dir))
        for directory in dirs:
            cmd.extend(["--add-dir", directory])
        if session_id:
            cmd.extend(["--resume", session_id])
        # `--` ends the variadic flags above so the prompt stays a positional argument.
        cmd.extend(["--", prompt])
        return cmd

    def _process_kwargs(self) -> dict[str, Any]:
        """Run in an empty private workdir; HOME stays real.

        Unlike agy, HOME is not swapped: Claude Code keeps the subscription credentials
        under the real home, so a private HOME would log the user out. Isolation comes from
        the flags (`--setting-sources ""`, `--strict-mcp-config`, read-only tools) instead.
        """
        self._workdir.mkdir(parents=True, exist_ok=True)
        return {"cwd": str(self._workdir)}

    def _run_once(
        self,
        request: TransportRequest,
        *,
        image_paths: list[Path],
        temp_dir: Path | None,
        session_id: str | None,
        prompt_label: str = _QUESTION_LABEL,
    ) -> tuple[int, str, str]:
        """Treat an `is_error: true` envelope like a non-zero exit (enables the retry)."""
        returncode, stdout, stderr = super()._run_once(
            request,
            image_paths=image_paths,
            temp_dir=temp_dir,
            session_id=session_id,
            prompt_label=prompt_label,
        )
        if returncode == 0:
            try:
                envelope = json.loads(stdout)
            except json.JSONDecodeError:
                return returncode, stdout, stderr
            if isinstance(envelope, Mapping) and envelope.get("is_error") is True:
                detail = envelope.get("result")
                message = detail if isinstance(detail, str) and detail.strip() else "is_error"
                return 1, stdout, message
        return returncode, stdout, stderr



def _import_genai_modules() -> tuple[Any, Any]:
    try:
        genai = importlib.import_module("google.genai")
        types = importlib.import_module("google.genai.types")
    except ImportError as exc:
        raise SolverError("google-genai package is not installed.") from exc
    return genai, types


class GenAiTransport:
    """ModelTransport adapter for the `google-genai` API with model fallback rotation."""

    def __init__(
        self,
        *,
        api_key: str,
        models: Sequence[str],
        cancellation: Cancellation | None = None,
        client_factory: Callable[[], Any] | None = None,
        types_module: Any = None,
    ) -> None:
        self._api_key = api_key
        self._models = tuple(models)
        self._cancellation = cancellation
        self._client_factory = client_factory
        self._types_module = types_module
        self._client: Any = None

    def reset_session(self) -> None:
        """Reset session state (stateless per API request)."""

    def _get_client(self) -> Any:
        if self._client is None:
            if self._client_factory is not None:
                self._client = self._client_factory()
            else:
                genai, types = _import_genai_modules()
                if self._types_module is None:
                    self._types_module = types
                self._client = genai.Client(api_key=self._api_key)
        return self._client

    def _get_types(self) -> Any:
        if self._types_module is None:
            _, types = _import_genai_modules()
            self._types_module = types
        return self._types_module

    def _build_contents(self, request: TransportRequest) -> list[Any]:
        types = self._get_types()
        contents: list[Any] = [request.system_prompt]
        for material in request.materials:
            if material.raw_bytes:
                contents.append(
                    types.Part.from_bytes(data=material.raw_bytes, mime_type="application/pdf")
                )
            elif material.content:
                contents.append(f"Materiał ({material.path.name}):\n{material.content}")
        for img_bytes in request.images:
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/png"))
        contents.append(request.prompt)
        return contents

    def generate(self, request: TransportRequest) -> str:
        """Send multimodal contents across fallback models until one succeeds."""
        if not self._models:
            raise SolverError("No Gemini API models configured.")

        client = self._get_client()
        contents = self._build_contents(request)
        config = self._get_types().GenerateContentConfig(response_mime_type="application/json")

        errors: list[str] = []
        for model in self._models:
            _check_cancelled(self._cancellation)
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                )
            except CancellationError:
                raise
            except Exception as exc:
                errors.append(f"{model}: {exc}")
                continue

            text = getattr(response, "text", None)
            if isinstance(text, str) and text.strip():
                return text
            errors.append(f"{model}: empty response")

        raise SolverError("All Gemini API models failed: " + "; ".join(errors))
