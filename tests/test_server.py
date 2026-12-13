import io
import json
import subprocess
import sys

from conftest import PYTHON

from mcp_test_runner.cli import main
from mcp_test_runner.frameworks import RunResult, TestCase
from mcp_test_runner.runner import Project
from mcp_test_runner.server import TOOLS, handle, serve


def call(project, name, args):
    return handle(project, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]


def test_initialize_and_tools_list(pyproj):
    p = Project(pyproj, python=PYTHON)
    init = handle(p, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    assert init["result"]["protocolVersion"] == "2024-11-05"
    assert init["result"]["serverInfo"]["name"] == "mcp-server-test-runner"
    tools = handle(p, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["detect_tests", "list_tests", "run_tests", "rerun_failed", "get_test_output"]
    prop = tools[2]["inputSchema"]["properties"]["slowest"]
    assert prop["type"] == "integer" and prop["minimum"] == 1 and prop["maximum"] == 50
    for t in TOOLS:  # every parameter documented, so models fill them in correctly
        assert t["description"]
        for prop in t["inputSchema"]["properties"].values():
            assert prop.get("description")


def test_tools_end_to_end(pyproj):
    p = Project(pyproj, python=PYTHON)
    assert "pytest: pyproject.toml" in call(p, "detect_tests", {})["content"][0]["text"]
    assert call(p, "list_tests", {})["content"][0]["text"].startswith("5 tests\n")
    res = call(p, "run_tests", {})
    text = res["content"][0]["text"]
    assert not res["isError"]  # failing tests are a normal result, not a tool error
    assert text.startswith("pytest: FAILED  3 passed, 1 failed, 1 skipped in ")
    assert "FAILED tests/test_calc.py::test_div (tests/test_calc.py:10)" in text and "rerun_failed" in text
    s = res["structuredContent"]
    assert s["status"] == "failed" and s["counts"]["failed"] == 1 and s["failures"][0]["line"] == 10
    assert "--junitxml=<tmp>" in s["command"]
    assert "slowest" not in s and "Slowest" not in text
    assert call(p, "rerun_failed", {})["structuredContent"]["status"] == "failed"
    assert "test_div" in call(p, "get_test_output", {"tail_lines": 40})["content"][0]["text"]


def test_slowest_pytest(pyproj):
    p = Project(pyproj, python=PYTHON)
    res = call(p, "run_tests", {"slowest": 2})
    assert not res["isError"]
    rows = res["structuredContent"]["slowest"]
    timed = [t for t in p.last.result.tests if t.duration is not None]
    expected = sorted(timed, key=lambda t: t.duration, reverse=True)[:2]
    assert len(rows) == 2
    assert rows == [{"id": t.id, "duration": t.duration} for t in expected]
    section = res["content"][0]["text"].split("Slowest 2 tests:\n")[1]
    assert section.splitlines() == [f"    {t.id}  {t.duration:.3f}s" for t in expected]


def test_slowest_ignores_missing_times_but_keeps_zero(pyproj, monkeypatch):
    p = Project(pyproj, python=PYTHON)
    run = RunResult("pytest", ["pytest"], 0, 2.0, tests=[
        TestCase("unknown", "unknown", "passed"),
        TestCase("fast", "fast", "passed", duration=0.0),
        TestCase("slow", "slow", "passed", duration=1.5),
    ])
    monkeypatch.setattr(p, "run", lambda *args: run)
    res = call(p, "run_tests", {"slowest": 50})
    assert res["structuredContent"]["slowest"] == [
        {"id": "slow", "duration": 1.5}, {"id": "fast", "duration": 0.0},
    ]
    assert res["content"][0]["text"].endswith("Slowest 2 tests:\n    slow  1.500s\n    fast  0.000s")
    run.tests = run.tests[:1]
    res = call(p, "run_tests", {"slowest": 1})
    assert res["structuredContent"]["slowest"] == []
    assert "No test durations reported" in res["content"][0]["text"]


def test_invalid_slowest_does_not_run_tests(pyproj):
    p = Project(pyproj, python=PYTHON)
    for value in (0, 51, True, 1.5, "2", None):
        res = call(p, "run_tests", {"slowest": value})
        assert res["isError"] and "slowest" in res["content"][0]["text"]
    assert p.last is None


def test_tool_errors(pyproj):
    p = Project(pyproj, python=PYTHON)
    assert call(p, "rerun_failed", {})["isError"]
    assert call(p, "get_test_output", {})["isError"]
    assert call(p, "run_tests", {"targets": ["../../etc"]})["isError"]
    assert call(p, "run_tests", {"fail_fast": "yes"})["isError"]
    assert call(p, "get_test_output", {"tail_lines": 0})["isError"]
    bad = handle(p, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
    assert bad["error"]["code"] == -32602
    assert handle(p, {"jsonrpc": "2.0", "id": 4, "method": "nope"})["error"]["code"] == -32601
    assert handle(p, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_serve_stdio(pyproj):
    lines = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}), "not json",
             json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "run_tests", "arguments": {"pattern": "test_add"}}})]
    out = io.StringIO()
    serve(Project(pyproj, python=PYTHON), io.StringIO("\n".join(lines) + "\n"), out)
    replies = [json.loads(l) for l in out.getvalue().splitlines()]
    assert replies[0]["result"] == {} and replies[1]["error"]["code"] == -32700
    assert replies[2]["result"]["structuredContent"]["status"] == "passed"


def test_cli_call_exit_codes(pyproj, capsys):
    root = ["--root", str(pyproj), "--python", PYTHON]
    assert main(["call", "run_tests", '{"pattern": "test_add"}', *root]) == 0
    assert main(["call", "run_tests", *root]) == 1
    assert "FAILED tests/test_calc.py::test_div" in capsys.readouterr().out
    assert main(["call", "run_tests", "[1]", *root]) == 2
    assert main(["call", "detect_tests", "--root", str(pyproj / "missing")]) == 2


def test_module_entrypoint_version():
    out = subprocess.run([sys.executable, "-m", "mcp_test_runner", "--version"], capture_output=True, text=True)
    assert out.returncode == 0 and "0.1.0" in out.stdout


def assert_schema_matches(schema, value):
    """Check the JSON types and required keys used by the result schema."""
    expected = schema["type"]
    types = {"object": dict, "array": list, "string": str, "integer": int,
             "number": (int, float), "null": type(None)}
    allowed = expected if isinstance(expected, list) else [expected]
    assert any(isinstance(value, types[t]) and not isinstance(value, bool) for t in allowed)
    if "enum" in schema:
        assert value in schema["enum"]
    if isinstance(value, dict):
        assert set(schema.get("required", [])) == set(schema["properties"]) - ({"slowest"} if "slowest" in schema["properties"] else set())
        assert set(schema["required"]) <= value.keys()
        assert all(prop.get("description") for prop in schema["properties"].values())
        for key, item in value.items():
            assert key in schema["properties"]
            assert_schema_matches(schema["properties"][key], item)
    elif isinstance(value, list):
        for item in value:
            assert_schema_matches(schema["items"], item)


def test_run_output_schemas(pyproj):
    p = Project(pyproj, python=PYTHON)
    tools = handle(p, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    schemas = {t["name"]: t["outputSchema"] for t in tools if "outputSchema" in t}
    assert set(schemas) == {"run_tests", "rerun_failed"}
    assert schemas["run_tests"] == schemas["rerun_failed"]
    for name, args in (("run_tests", {}), ("rerun_failed", {}), ("run_tests", {"slowest": 2}),
                       ("run_tests", {"pattern": "test_add"}),
                       ("run_tests", {"pattern": "nonexistent_test"})):
        result = call(p, name, args)["structuredContent"]
        assert_schema_matches(schemas[name], result)
        assert ("slowest" in result) == ("slowest" in args)
    # Timeout and missing location data are nullable in real runner reports.
    timeout = RunResult("pytest", ["pytest"], None, 1.0, timed_out=True,
                        errors=[TestCase("collection", "collection", "error")])
    assert_schema_matches(schemas["run_tests"], timeout.to_dict())
