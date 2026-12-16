# mcp-server-test-runner

**MCP server (Model Context Protocol) that lets Claude Code, Cursor, and other AI coding agents discover and run a project's tests (pytest, go test, cargo test, Jest, Vitest) and get structured results: pass/fail counts, failing test ids, `file:line`, and short error excerpts. Python, zero dependencies.**

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-metraflaxtech-png-mcp-server-test-runner-69b08d9e/badge.svg)](https://www.tensorblock.co/mcp/servers/github-metraflaxtech-png-mcp-server-test-runner-69b08d9e)

[![CI](https://github.com/metraflaxtech-png/mcp-server-test-runner/actions/workflows/ci.yml/badge.svg)](https://github.com/metraflaxtech-png/mcp-server-test-runner/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)
![MCP](https://img.shields.io/badge/MCP-stdio%20server-8A2BE2)
[![metraflaxtech-png/mcp-server-test-runner MCP server](https://glama.ai/mcp/servers/metraflaxtech-png/mcp-server-test-runner/badges/score.svg)](https://glama.ai/mcp/servers/metraflaxtech-png/mcp-server-test-runner)

When an agent runs tests through a shell, it gets hundreds of lines of runner output and has to guess which part matters. This server gives it the part that matters: which tests failed, where, and why, in a few lines, plus `rerun_failed` to check a fix without re-running the whole suite. It only ever runs each runner's own test command, built from an argument list, never a shell string.

## Quick start (under a minute)

```bash
pipx install git+https://github.com/metraflaxtech-png/mcp-server-test-runner.git
# or: uvx --from git+https://github.com/metraflaxtech-png/mcp-server-test-runner.git mcp-server-test-runner --help
```

**Claude Code**

```bash
claude mcp add test-runner -- mcp-server-test-runner serve --root .
```

**Cursor** (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "test-runner": {
      "command": "mcp-server-test-runner",
      "args": ["serve", "--root", "."]
    }
  }
}
```

**Claude Desktop / other MCP clients**: the same `command` and `args`, with an absolute `--root`.

Try any tool from the terminal, no MCP client needed:

```bash
mcp-server-test-runner call detect_tests
mcp-server-test-runner call run_tests '{"targets": ["tests/test_api.py"], "pattern": "login"}'
```

## Tools

| Tool | What it does |
| --- | --- |
| `detect_tests` | Which frameworks the project uses, why (which config file), and the exact command. Runs nothing. |
| `list_tests` | Test ids the runner can see (`pytest --collect-only`, `go test -list`, `cargo test -- --list`, `jest --listTests`, `vitest list`) |
| `run_tests` | Run everything, or narrow with `targets` (files, dirs, node ids, packages) and `pattern` (`-k` / `-run` / `--testNamePattern` / name filter). Options: `fail_fast`, `timeout_seconds`. Set `slowest` (1–50) to list the slowest timed tests in text and `structuredContent.slowest` (`id` and `duration` in seconds). Tests without a duration are omitted from this list. |
| `rerun_failed` | Re-run only the tests that failed last time, e.g. after a fix |
| `get_test_output` | The raw console output of the last run, for print output or crashes |

`run_tests` and `rerun_failed` also return `structuredContent` (status, counts, duration, command, and a list of failures with `id`, `file`, `line`, `message`), so clients that read structured tool output get JSON as well as text.

## Supported runners

| Framework | Detected from | How results are read |
| --- | --- | --- |
| pytest | `[tool.pytest.ini_options]`, `pytest.ini`, `tox.ini`, `setup.cfg`, `conftest.py`, or `test_*.py` files | JUnit XML report |
| go test | `go.mod` | `go test -json` events |
| cargo test | `Cargo.toml` | libtest output |
| Jest | `jest` in `package.json` | `--json` report |
| Vitest | `vitest` in `package.json` | `--reporter=json` report |

pytest runs with the project's own `.venv`/`venv` interpreter when there is one, then `$VIRTUAL_ENV`, then `python3` on `PATH`; pass `--python` to choose. Jest and Vitest run from the project's `node_modules`, so install dependencies first. In a repo with several frameworks, pass `framework` to choose one.

## Example output

A small Python project with one bug:

```text
$ mcp-server-test-runner call run_tests
pytest: FAILED  3 passed, 1 failed, 1 skipped in 0.15s
command: .venv/bin/python -m pytest -q --tb=short --color=no -o junit_family=xunit1 --junitxml=<tmp>

FAILED tests/test_calc.py::test_div (tests/test_calc.py:10)
    tests/test_calc.py:10: in test_div
        assert div(6, 3) == 2
    E   assert 18 == 2
    E    +  where 18 = div(6, 3)

Tip: fix the code, then call rerun_failed to re-run only these tests.
```

Go, with a failing subtest and a package that does not compile:

```text
$ mcp-server-test-runner call run_tests
go: FAILED  2 passed, 1 failed, 1 skipped, 1 error in 0.13s
command: go test -json ./...

ERROR example.com/demo/broken
    FAIL	example.com/demo/broken [build failed]
    # example.com/demo/broken [example.com/demo/broken.test]
    broken/b.go:2:23: cannot use "s" (untyped string constant) as int value in return statement

FAILED example.com/demo/mathx::TestMul/small (mathx_test.go:14)
        mathx_test.go:14: Mul(2, 3) = 5, want 6
```

Rust:

```text
$ mcp-server-test-runner call run_tests
cargo: FAILED  1 passed, 1 failed, 1 skipped in 0.04s
command: cargo test --no-fail-fast

FAILED tests::muls (src/lib.rs:10)
    thread 'tests::muls' panicked at src/lib.rs:10:17:
    assertion `left == right` failed
      left: 5
     right: 6
```

## Safety

Running tests runs the project's code, so **only point `--root` at projects you trust**, the same as running the tests yourself.

- **Allow-listed commands only.** The server can run exactly five things: `python -m pytest`, `go test`, `cargo test`, and the project's installed Jest or Vitest entry point under `node_modules`. No tool takes a command.
- **No shell.** Commands are argument lists; nothing is passed through a shell.
- **Validated input.** `targets` and `pattern` may not start with `-` (no option injection) or contain newlines, and path targets must stay inside the project.
- **Timeouts.** Each run is killed after `timeout_seconds` (default 300, set with `--timeout`), including child processes on Linux and macOS.
- **Bounded output.** Failure excerpts are capped at 30 lines each and 20 failures per result; `--max-output N` (default 60000) caps any tool result.
- Runs get `CI=true` and `NO_COLOR=1` so runners do not prompt, watch, or print color codes. Whatever the agent reads goes to your model provider, as with any tool.

## FAQ

**How do I let Claude Code run my tests and see which ones failed?**
Run `claude mcp add test-runner -- mcp-server-test-runner serve --root .` in your repo. Claude can then call `run_tests`, read the failures, fix the code, and call `rerun_failed`.

**Can't the agent just run pytest in a terminal?**
If it has shell access, yes. This server is for clients without a shell, for setups where you would rather not grant one, and for compact results: a failing run comes back as the failing test ids with `file:line` and a short excerpt instead of the full log, which costs far fewer tokens.

**Does it work with monorepos?**
Point `--root` at the package you want, or run one server per package. When one root has several frameworks (say pytest and Vitest), pass `framework` to `run_tests`.

**Does it support unittest, Mocha, or other runners?**
Not yet. pytest also runs most `unittest` test cases. Adding a runner is a well-scoped contribution; see the open issues.

**Does `rerun_failed` work from the `call` command?**
No. It remembers the last run for the life of the server process, so it works inside an MCP session; each `call` is a new process.

**Does it work with Windsurf, Zed, VS Code, or other MCP clients?**
Any client that runs MCP servers over stdio should work. It implements `initialize`, `ping`, `tools/list`, and `tools/call` (protocol versions 2025-06-18, 2025-03-26, 2024-11-05).

## Development

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest
```

Parser tests use real recorded output from each runner (`tests/fixtures/`). End-to-end tests run real pytest, go test, and cargo test projects (skipped when Go or Rust is missing). CI runs Python 3.10–3.13 on Linux plus macOS and Windows, a stdio smoke test against this repository, and real Jest and Vitest projects. See [CONTRIBUTING.md](CONTRIBUTING.md) and the [good first issues](https://github.com/metraflaxtech-png/mcp-server-test-runner/labels/good%20first%20issue). Questions or ideas? Open a [discussion](https://github.com/metraflaxtech-png/mcp-server-test-runner/discussions). Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Contributors

Thanks to everyone who contributes. Your name goes here when your first pull request is merged.

## License

[MIT](LICENSE) © 2026 Sangram More

## Glama listing

This server is listed on [Glama](https://glama.ai/mcp/servers/metraflaxtech-png/mcp-server-test-runner), where you can browse its tools, check its quality score, and try it in [MCP Inspector](https://glama.ai/mcp/inspector).

## More from metraflaxtech-png

- [llm-output-extract](https://github.com/metraflaxtech-png/llm-output-extract): extract and validate structured output from LLM replies (Markdown fences, broken JSON, XML/tool-call tags, JSON Schema checks)
- [claude-code-subagents](https://github.com/metraflaxtech-png/claude-code-subagents): ready-to-use Claude Code subagents (code-reviewer, test-writer, doc-updater, debugger, security-auditor) plus a subagent front matter linter
- [claude-code-hooks-starter](https://github.com/metraflaxtech-png/claude-code-hooks-starter): tested Claude Code hooks that block secret-file edits, auto-format after edits, and run tests on Stop
- [mcp-server-git-history](https://github.com/metraflaxtech-png/mcp-server-git-history): MCP server giving AI coding agents read-only git history (log, blame, line history, churn)
- [mcp-server-repo-context](https://github.com/metraflaxtech-png/mcp-server-repo-context): MCP server giving Claude Code and Cursor token-budgeted repo context
- [mcp-server-docs-search](https://github.com/metraflaxtech-png/mcp-server-docs-search): MCP server that lets AI agents search your local Markdown docs
- [llm-tool-schema-lint](https://github.com/metraflaxtech-png/llm-tool-schema-lint): lint LLM function-calling and MCP tool schemas before your model sees them
- [agents-md-sync](https://github.com/metraflaxtech-png/agents-md-sync): one source for AGENTS.md, CLAUDE.md, Cursor rules, and Copilot instructions
- [agent-toolbelt](https://github.com/metraflaxtech-png/agent-toolbelt): ready-to-use skills, rules, and prompts for AI coding agents (Claude Code, Cursor, AGENTS.md)
- [prompttest](https://github.com/metraflaxtech-png/prompttest): regression-test LLM prompts with YAML suites in CI
