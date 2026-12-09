# Contributing to mcp-server-test-runner

Thanks for helping. New test runners, better failure excerpts for agents, and docs fixes are all welcome. The [good first issues](https://github.com/metraflaxtech-png/mcp-server-test-runner/labels/good%20first%20issue) are a concrete starting point; comment on one to claim it.

## Quick start

```bash
git clone https://github.com/metraflaxtech-png/mcp-server-test-runner.git
cd mcp-server-test-runner
python3 -m pip install -e ".[dev]"
python3 -m pytest
mcp-server-test-runner call run_tests '{"targets": ["tests/test_frameworks.py"]}'
```

Python 3.10+ is required. There are **no runtime Python dependencies**; please keep it that way. Go and Rust are optional locally: their end-to-end tests are skipped when `go` or `cargo` is missing, and CI runs them.

## Project layout

```
src/mcp_test_runner/frameworks.py   # detection, allow-listed command building, input validation, result parsers (pure)
src/mcp_test_runner/runner.py       # Project: runs commands with timeouts, remembers the last run
src/mcp_test_runner/server.py       # MCP JSON-RPC over stdio, tool schemas, text formatting
src/mcp_test_runner/cli.py          # `serve` and `call` commands
tests/fixtures/                     # real recorded runner output (jest, vitest, go -json, cargo)
```

## Adding a test runner

1. Detection in `detect()` from a config file; never run anything to detect.
2. Command building in `build_run`, `build_rerun`, and `build_list`. Prefer the runner's machine-readable report (JSON, JUnit XML) over scraping text.
3. A parser that returns `(tests, errors)` as `TestCase` lists. Each test `id` must be something `run_tests` `targets` or `rerun_failed` can use to run that test again.
4. Record real output from the runner into `tests/fixtures/` and test the parser against it.
5. Add the runner to the README tables.

## Ground rules

- **Allow-listed commands only.** No tool may accept a command or arbitrary flags.
- **No shell.** Build argument lists; never `shell=True`.
- Validate user input with `check_arg` / `check_path` / `check_target`: nothing that starts with `-`, no paths outside the project.
- Every tool parameter needs a `description` (check: `llm-tool-schema-lint --strict --mcp "mcp-server-test-runner serve"`).
- Failing tests are a normal result (`isError: false`); use `isError` for problems running the tool. Never print to stdout outside the protocol.

Please follow the [Code of Conduct](CODE_OF_CONDUCT.md).
