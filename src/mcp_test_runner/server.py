"""Minimal Model Context Protocol server over stdio (newline-delimited JSON-RPC 2.0). No dependencies."""

from __future__ import annotations

import heapq
import json
import sys
from typing import IO, Any

from . import __version__
from .frameworks import FRAMEWORKS, RunResult, ToolError, display_command
from .runner import MAX_TIMEOUT, Project

SUPPORTED_PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"]

_FRAMEWORK = {"type": "string", "enum": FRAMEWORKS,
              "description": "Which runner to use. Optional when the project has only one; see detect_tests."}
_TARGETS = {"type": "array", "items": {"type": "string"}, "maxItems": 100,
            "description": "What to run, relative to the project root. pytest: files, dirs or node ids (tests/test_x.py::test_y). "
                           "go: packages (./..., ./pkg/...). jest/vitest: test files. cargo: test-name filters. Default: everything."}
_TIMEOUT = {"type": "integer", "minimum": 1, "maximum": MAX_TIMEOUT,
            "description": "Kill the run after this many seconds (default from the server, 300)"}

_RUN_RESULT = {
    "type": "object",
    "description": "Structured summary of a test run.",
    "properties": {
        "framework": {"type": "string", "enum": FRAMEWORKS, "description": "Test runner used."},
        "status": {"type": "string", "enum": ["passed", "failed", "error", "timeout", "no tests"],
                   "description": "Overall outcome of the run."},
        "exit_code": {"type": ["integer", "null"], "description": "Process exit code, or null if unavailable."},
        "duration_seconds": {"type": "number", "description": "Elapsed run time in seconds."},
        "counts": {
            "type": "object", "description": "Counts of test outcomes.",
            "properties": {
                "passed": {"type": "integer", "description": "Number of passed tests."},
                "failed": {"type": "integer", "description": "Number of failed tests."},
                "skipped": {"type": "integer", "description": "Number of skipped tests."},
                "errors": {"type": "integer", "description": "Number of test and suite-level errors."},
            },
            "required": ["passed", "failed", "skipped", "errors"],
        },
        "command": {"type": "array", "items": {"type": "string"},
                    "description": "Displayed runner command, with temporary report paths hidden."},
        "failures": {
            "type": "array", "description": "Failed tests and suite-level errors.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Test identifier or suite-level error identifier."},
                    "name": {"type": "string", "description": "Human-readable test or error name."},
                    "status": {"type": "string", "enum": ["failed", "error"],
                               "description": "Failure or error outcome."},
                    "file": {"type": ["string", "null"], "description": "Source file, or null if unknown."},
                    "line": {"type": ["integer", "null"], "description": "Source line, or null if unknown."},
                    "duration": {"type": ["number", "null"], "description": "Test duration in seconds, or null if unavailable."},
                    "message": {"type": "string", "description": "Failure excerpt or error detail."},
                },
                "required": ["id", "name", "status", "file", "line", "duration", "message"],
            },
        },
        "slowest": {
            "type": "array", "description": "Slowest tests with measured durations, included only when run_tests requests them.",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Test identifier."},
                    "duration": {"type": "number", "description": "Test duration in seconds."},
                },
                "required": ["id", "duration"],
            },
        },
    },
    "required": ["framework", "status", "exit_code", "duration_seconds", "counts", "command", "failures"],
}

TOOLS: list[dict[str, Any]] = [
    {"name": "detect_tests",
     "description": "Find which test frameworks this project uses (pytest, go test, cargo test, jest, vitest), why, and the exact command run_tests will use. Runs nothing. Call this first in an unfamiliar repo.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_tests",
     "description": "List the tests a runner can see (test ids you can pass to run_tests targets). Uses the runner's own collection, e.g. pytest --collect-only, go test -list, cargo test -- --list.",
     "inputSchema": {"type": "object", "properties": {"framework": _FRAMEWORK, "targets": _TARGETS, "timeout_seconds": _TIMEOUT}}},
    {"name": "run_tests",
     "description": "Run the project's tests and get a structured summary: pass/fail/skip counts, duration, and each failure with its test id, file:line and a short error excerpt. Narrow with targets or pattern to keep runs fast.",
     "inputSchema": {"type": "object", "properties": {
         "framework": _FRAMEWORK, "targets": _TARGETS,
         "pattern": {"type": "string", "description": "Only run tests whose name matches: pytest -k expression, go -run regex, jest/vitest --testNamePattern regex, or a cargo name filter"},
         "slowest": {"type": "integer", "minimum": 1, "maximum": 50,
                     "description": "Include up to this many slowest tests with recorded durations in seconds"},
         "fail_fast": {"type": "boolean", "description": "Stop at the first failure (default false)"},
         "timeout_seconds": _TIMEOUT}}, "outputSchema": _RUN_RESULT},
    {"name": "rerun_failed",
     "description": "Re-run only the tests that failed in the previous run_tests call, e.g. after editing code to fix them. Returns the same structured summary.",
     "inputSchema": {"type": "object", "properties": {"timeout_seconds": _TIMEOUT}}, "outputSchema": _RUN_RESULT},
    {"name": "get_test_output",
     "description": "The raw console output of the last run (stdout and stderr), for when the failure excerpts are not enough, such as print output or a crash before any test ran.",
     "inputSchema": {"type": "object", "properties": {
         "tail_lines": {"type": "integer", "minimum": 1, "maximum": 5000, "description": "How many lines from the end to return (default 200)"}}}},
]


def _text(value: str, is_error: bool = False, structured: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": value}], "isError": is_error}
    if structured is not None:
        out["structuredContent"] = structured
    return out


def format_result(r: RunResult, max_failures: int = 20, *, slowest: list[dict[str, Any]] | None = None) -> str:
    c = r.counts()
    parts = [f"{c['passed']} passed", f"{c['failed']} failed"]
    if c["skipped"]:
        parts.append(f"{c['skipped']} skipped")
    if c["errors"]:
        parts.append(f"{c['errors']} error" + ("s" if c["errors"] != 1 else ""))
    head = f"{r.framework}: {r.status.upper()}  {', '.join(parts)} in {r.duration:.2f}s"
    if r.timed_out:
        head += " (timed out; results are partial)"
    lines = [head, f"command: {' '.join(r.command)}"]
    fails = r.failures()
    for t in fails[:max_failures]:
        where = f" ({t.file}:{t.line})" if t.file and t.line else (f" ({t.file})" if t.file else "")
        lines += ["", f"{t.status.upper()} {t.id}{where}"]
        lines += [f"    {ln}" for ln in t.message.splitlines()]
    if len(fails) > max_failures:
        lines += ["", f"... {len(fails) - max_failures} more failures (narrow with targets, or see get_test_output)"]
    if r.status == "failed" and any(t.status in ("failed", "error") for t in r.tests):
        lines += ["", "Tip: fix the code, then call rerun_failed to re-run only these tests."]
    if r.status == "no tests":
        lines += ["", "No tests were collected. Check targets/pattern, or call list_tests."]
    if slowest:
        lines += ["", f"Slowest {len(slowest)} tests:"]
        lines.extend(f"    {t['id']}  {t['duration']:.3f}s" for t in slowest)
    elif slowest is not None:
        lines += ["", "No test durations reported by this runner."]
    return "\n".join(lines)


def _bounded(project: Project, text: str) -> str:
    if len(text) <= project.max_output:
        return text
    return text[: project.max_output] + f"\n... [truncated at {project.max_output} characters]"


def call_tool(project: Project, name: str, a: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "detect_tests":
            found = project.detect()
            if not found:
                return _text("No supported test framework found (looked for pytest, go.mod, Cargo.toml, jest and vitest in package.json).")
            rows = [f"{d.framework}: {d.reason}\n    command: {' '.join(display_command(project.root, d.command))}" for d in found]
            return _text(f"project: {project.root}\n" + "\n".join(rows),
                         structured={"frameworks": [{"framework": d.framework, "reason": d.reason, "command": display_command(project.root, d.command)} for d in found]})
        if name == "list_tests":
            names = project.list_tests(a.get("framework"), a.get("targets"), a.get("timeout_seconds"))
            body = "\n".join(names) if names else "No tests found."
            return _text(_bounded(project, f"{len(names)} test{'s' if len(names) != 1 else ''}\n{body}" if names else body))
        if name == "run_tests":
            fail_fast = a.get("fail_fast", False)
            if not isinstance(fail_fast, bool):
                raise ToolError("fail_fast must be a boolean")
            limit = a.get("slowest")
            if "slowest" in a and (not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50):
                raise ToolError("slowest must be an integer from 1 to 50")
            r = project.run(a.get("framework"), a.get("targets"), a.get("pattern"), fail_fast, a.get("timeout_seconds"))
            summary = r.to_dict()
            if limit is not None:
                timed = (t for t in r.tests if t.duration is not None)
                ranked = heapq.nlargest(limit, timed, key=lambda t: t.duration)
                summary["slowest"] = [{"id": t.id, "duration": t.duration} for t in ranked]
            text = format_result(r, slowest=summary.get("slowest"))
            return _text(_bounded(project, text), r.status in ("error", "timeout"), summary)
        if name == "rerun_failed":
            r = project.rerun_failed(a.get("timeout_seconds"))
            return _text(_bounded(project, format_result(r)), r.status in ("error", "timeout"), r.to_dict())
        if name == "get_test_output":
            tail = a.get("tail_lines", 200)
            if not isinstance(tail, int) or isinstance(tail, bool) or not 1 <= tail <= 5000:
                raise ToolError("tail_lines must be an integer from 1 to 5000")
            return _text(_bounded(project, project.output(tail)))
    except ToolError as exc:
        return _text(str(exc), True)
    return _text(f"unknown tool: {name}", True)


def handle(project: Project, message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    if msg_id is None:
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def err(code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": text}}

    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                   "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "mcp-server-test-runner", "version": __version__}})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if not any(t["name"] == name for t in TOOLS):
            return err(-32602, f"unknown tool: {name}")
        args = params.get("arguments")
        args = {} if args is None else args
        if not isinstance(args, dict):
            return err(-32602, "arguments must be an object")
        return ok(call_tool(project, name, args))
    return err(-32601, f"method not found: {method}")


def serve(project: Project, stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError("not an object")
        except ValueError:
            reply: dict[str, Any] | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(project, message)
        if reply is not None:
            stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            stdout.flush()
