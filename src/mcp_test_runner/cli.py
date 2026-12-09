"""Command line: run the MCP server, or call any tool from the terminal."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .frameworks import ToolError
from .runner import DEFAULT_MAX_OUTPUT_CHARS, DEFAULT_TIMEOUT, MAX_TIMEOUT, Project
from .server import TOOLS, call_tool, serve


def _bounded_int(low: int, high: int):
    def parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("must be an integer") from exc
        if not low <= parsed <= high:
            raise argparse.ArgumentTypeError(f"must be from {low} to {high}")
        return parsed
    return parse


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--root", default=".", help="Project directory (default: current directory)")
    p.add_argument("--timeout", type=_bounded_int(1, MAX_TIMEOUT), default=DEFAULT_TIMEOUT,
                   help=f"Default per-run timeout in seconds (default: {DEFAULT_TIMEOUT})")
    p.add_argument("--max-output", type=_bounded_int(1_000, 10_000_000), default=DEFAULT_MAX_OUTPUT_CHARS,
                   help=f"Maximum characters per tool result (default: {DEFAULT_MAX_OUTPUT_CHARS})")
    p.add_argument("--python", default=None,
                   help="Python interpreter for pytest (default: the project's .venv/venv, then $VIRTUAL_ENV, then python3 on PATH)")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mcp-server-test-runner",
                                description="Let AI coding agents discover and run a project's tests (pytest, go test, cargo test, jest, vitest) over MCP.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command")
    _common(sub.add_parser("serve", help="Run the MCP server on stdio (default)"))
    c = sub.add_parser("call", help="Call one tool from the terminal, e.g.: call run_tests '{\"pattern\": \"login\"}'")
    c.add_argument("tool", choices=[t["name"] for t in TOOLS])
    c.add_argument("arguments", nargs="?", default="{}", help="JSON object of tool arguments")
    _common(c)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["serve", *(argv if argv is not None else sys.argv[1:])])
    try:
        project = Project(Path(args.root), timeout=args.timeout, max_output=args.max_output, python=args.python)
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.command == "call":
        try:
            tool_args = json.loads(args.arguments)
            if not isinstance(tool_args, dict):
                raise ValueError
        except ValueError:
            print("error: arguments must be a JSON object", file=sys.stderr)
            return 2
        result = call_tool(project, args.tool, tool_args)
        text = result["content"][0]["text"]
        print(text, file=sys.stderr if result["isError"] else sys.stdout)
        if result["isError"]:
            return 1
        status = result.get("structuredContent", {}).get("status")
        return 1 if status == "failed" else 0
    print(f"mcp-server-test-runner: serving {project.root}", file=sys.stderr)
    serve(project)
    return 0
