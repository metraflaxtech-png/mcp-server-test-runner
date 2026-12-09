"""Run allow-listed test commands in a project and remember the last run."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .frameworks import (Detection, RunResult, TestCase, ToolError, build_list, build_rerun, build_run, detect, display_command,
                         parse_cargo, parse_go, parse_js, parse_list, parse_pytest, pick, strip_ansi)

DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 3600
DEFAULT_MAX_OUTPUT_CHARS = 60_000


@dataclass
class LastRun:
    detection: Detection
    result: RunResult
    output: str


class Project:
    def __init__(self, root: Path, timeout: int = DEFAULT_TIMEOUT, max_output: int = DEFAULT_MAX_OUTPUT_CHARS,
                 python: str | None = None) -> None:
        root = root.expanduser().resolve()
        if not root.is_dir():
            raise ToolError(f"not a directory: {root}")
        self.root = root
        self.timeout = timeout
        self.max_output = max_output
        self.python = python
        self.last: LastRun | None = None

    def detect(self) -> list[Detection]:
        return detect(self.root, self.python)

    # -------------------------------------------------------------- process

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(CI="true", NO_COLOR="1", FORCE_COLOR="0", CARGO_TERM_COLOR="never", PYTHONDONTWRITEBYTECODE="1")
        env.pop("PYTEST_ADDOPTS", None)  # keep our output flags in control
        return env

    def _exec(self, cmd: list[str], timeout: int) -> tuple[int | None, str, str, bool, float]:
        start = time.monotonic()
        kwargs: dict = {}
        if os.name == "posix":
            kwargs["start_new_session"] = True  # so a timeout can kill the whole process tree
        else:
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        try:
            proc = subprocess.Popen(cmd, cwd=self.root, env=self._env(), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    encoding="utf-8", errors="replace", **kwargs)
        except FileNotFoundError:
            raise ToolError(f"command not found: {cmd[0]} (is it installed and on PATH?)") from None
        try:
            out, err = proc.communicate(timeout=timeout)
            return proc.returncode, out, err, False, time.monotonic() - start
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
            else:
                proc.kill()
            out, err = proc.communicate()
            return None, out or "", err or "", True, time.monotonic() - start

    def _timeout(self, value: object) -> int:
        if value is None:
            return self.timeout
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= MAX_TIMEOUT:
            raise ToolError(f"timeout_seconds must be an integer from 1 to {MAX_TIMEOUT}")
        return value

    # -------------------------------------------------------------- tools

    def run(self, framework: str | None = None, targets: list[str] | None = None, pattern: str | None = None,
            fail_fast: bool = False, timeout: int | None = None) -> RunResult:
        d = pick(self.detect(), framework)
        if not isinstance(targets, list):
            if targets is not None:
                raise ToolError("targets must be a list of strings")
            targets = []
        with tempfile.TemporaryDirectory(prefix="mcp-test-runner-") as tmp:
            report = Path(tmp) / ("report.xml" if d.framework == "pytest" else "report.json")
            cmd = build_run(d, self.root, targets, pattern, fail_fast, report)
            return self._run_and_parse(d, cmd, report, self._timeout(timeout))

    def rerun_failed(self, timeout: int | None = None) -> RunResult:
        if self.last is None:
            raise ToolError("no previous run in this session; call run_tests first")
        failed = [t for t in self.last.result.tests if t.status in ("failed", "error")]
        if not failed:
            if self.last.result.errors:
                raise ToolError("the last run had only collection/build errors, no failed tests; fix them and call run_tests")
            raise ToolError("the last run had no failed tests")
        d = self.last.detection
        with tempfile.TemporaryDirectory(prefix="mcp-test-runner-") as tmp:
            report = Path(tmp) / ("report.xml" if d.framework == "pytest" else "report.json")
            return self._run_and_parse(d, build_rerun(d, failed, report), report, self._timeout(timeout))

    def _run_and_parse(self, d: Detection, cmd: list[str], report: Path, timeout: int) -> RunResult:
        code, out, err, timed_out, duration = self._exec(cmd, timeout)
        result = RunResult(d.framework, display_command(self.root, cmd), code, duration, timed_out=timed_out)
        report_text = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
        if d.framework == "pytest":
            result.tests, result.errors = parse_pytest(self.root, report_text)
        elif d.framework == "go":
            result.tests, result.errors = parse_go(out)
        elif d.framework == "cargo":
            result.tests, result.errors = parse_cargo(out + "\n" + err)
        else:
            result.tests, result.errors = parse_js(self.root, report_text)
        if d.framework == "go":  # raw JSON events are noise for a human-readable log
            out = _go_text(out)
        combined = strip_ansi(out + ("\n" if out and err else "") + err)
        if not result.tests and not result.errors and code not in (0, 5, None):
            tail = "\n".join(combined.strip().splitlines()[-40:])
            result.errors.append(TestCase("runner", d.framework, "error", message=tail or f"{d.framework} exited with code {code}"))
        self.last = LastRun(d, result, combined)
        return result

    def list_tests(self, framework: str | None = None, targets: list[str] | None = None, timeout: int | None = None) -> list[str]:
        d = pick(self.detect(), framework)
        cmd = build_list(d, self.root, targets or [])
        code, out, err, timed_out, _ = self._exec(cmd, self._timeout(timeout))
        if timed_out:
            raise ToolError("listing tests timed out")
        names = parse_list(d.framework, self.root, out)
        if not names and code not in (0, 5):
            tail = "\n".join(strip_ansi(out + "\n" + err).strip().splitlines()[-30:])
            raise ToolError(f"{d.framework} could not list tests (exit {code}):\n{tail}")
        return names

    def output(self, tail_lines: int = 200) -> str:
        if self.last is None:
            raise ToolError("no previous run in this session; call run_tests first")
        lines = self.last.output.splitlines()
        shown = lines[-tail_lines:]
        head = f"$ {' '.join(self.last.result.command)}\n(exit code {self.last.result.exit_code}; showing last {len(shown)} of {len(lines)} lines)\n"
        return head + "\n".join(shown)


def _go_text(stdout: str) -> str:
    parts = []
    for raw in stdout.splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            parts.append(raw + "\n")
            continue
        if isinstance(ev, dict) and ev.get("Action") in ("output", "build-output"):
            parts.append(ev.get("Output", ""))
    return "".join(parts)

