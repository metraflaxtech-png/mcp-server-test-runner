import json
from pathlib import Path

import pytest
from conftest import FIXTURES, write

from mcp_test_runner.frameworks import (Detection, TestCase, ToolError, build_rerun, build_run, check_target, detect,
                                        parse_cargo, parse_go, parse_js, parse_list, parse_pytest, pick)


def names(found):
    return [d.framework for d in found]


def test_detect_each_framework(tmp_path):
    assert detect(tmp_path) == []
    write(tmp_path, {"pytest.ini": "[pytest]\n"})
    assert names(detect(tmp_path)) == ["pytest"]
    write(tmp_path, {"go.mod": "module x\n", "Cargo.toml": "[package]\nname='x'\n",
                     "package.json": json.dumps({"devDependencies": {"jest": "^29", "vitest": "^2"}})})
    found = detect(tmp_path)
    assert names(found) == ["pytest", "go", "cargo", "vitest", "jest"]
    assert found[3].command == ["node", "node_modules/vitest/vitest.mjs", "run"]
    assert "not installed" in found[4].reason  # no node_modules yet


@pytest.mark.parametrize("files, reason", [
    ({"pyproject.toml": "[tool.pytest.ini_options]\n"}, "pyproject.toml"),
    ({"setup.cfg": "[tool:pytest]\n"}, "setup.cfg"),
    ({"tox.ini": "[pytest]\n"}, "tox.ini"),
    ({"tests/conftest.py": ""}, "conftest.py"),
    ({"tests/test_x.py": ""}, "test_*.py"),
])
def test_detect_pytest_signals(tmp_path, files, reason):
    found = detect(write(tmp_path, files), python="py")
    assert found[0].framework == "pytest" and reason in found[0].reason
    assert found[0].command == ["py", "-m", "pytest"]


def test_project_virtualenv_is_preferred(tmp_path):
    write(tmp_path, {"pytest.ini": "[pytest]\n", ".venv/bin/python": ""})
    assert detect(tmp_path)[0].command[0] == str(tmp_path / ".venv/bin/python")


def test_pick():
    a, b = Detection("pytest", "", ["p"]), Detection("go", "", ["go", "test"])
    assert pick([a], None) is a
    assert pick([a, b], "go") is b
    with pytest.raises(ToolError, match="several"):
        pick([a, b], None)
    with pytest.raises(ToolError, match="not detected"):
        pick([a], "cargo")
    with pytest.raises(ToolError, match="no supported"):
        pick([], None)


@pytest.mark.parametrize("fw, target", [
    ("pytest", "--import-mode=append"), ("pytest", "../outside.py"), ("pytest", "/etc/passwd"),
    ("go", "-exec=evil"), ("go", "example.com/x"), ("go", "./../.."), ("jest", "../x.test.js"),
    ("cargo", "--nocapture"), ("pytest", "a\nb"), ("pytest", ""),
])
def test_unsafe_targets_rejected(tmp_path, fw, target):
    with pytest.raises(ToolError):
        check_target(tmp_path.resolve(), fw, target)


def test_safe_targets_accepted(tmp_path):
    root = tmp_path.resolve()
    assert check_target(root, "pytest", "tests/test_x.py::TestA::test_b[1-2]")
    assert check_target(root, "go", "./...") and check_target(root, "go", "./pkg/...")
    assert check_target(root, "cargo", "tests::adds")


def test_build_run_commands(tmp_path):
    root, rep = tmp_path.resolve(), Path("/tmp/r")
    py = build_run(Detection("pytest", "", ["py", "-m", "pytest"]), root, ["tests"], "add and not slow", True, rep)
    assert py[:3] == ["py", "-m", "pytest"] and f"--junitxml={rep}" in py and py[-3:] == ["-k", "add and not slow", "tests"] and "-x" in py
    go = build_run(Detection("go", "", ["go", "test"]), root, [], "TestAdd", False, rep)
    assert go == ["go", "test", "-json", "-run=TestAdd", "./..."]
    cargo = build_run(Detection("cargo", "", ["cargo", "test"]), root, [], "adds", False, rep)
    assert cargo == ["cargo", "test", "--no-fail-fast", "--", "adds"]
    jest = build_run(Detection("jest", "", ["node", "j"]), root, ["a.test.js"], None, True, rep)
    assert jest[-2:] == ["--runTestsByPath", "a.test.js"] and "--bail" in jest and f"--outputFile={rep}" in jest
    vit = build_run(Detection("vitest", "", ["node", "v", "run"]), root, [], "adds", False, rep)
    assert "--reporter=json" in vit and vit[-1] == "--testNamePattern=adds"
    with pytest.raises(ToolError):
        build_run(Detection("pytest", "", ["py"]), root, [], "-p evil", False, rep)


def test_build_rerun_commands():
    rep = Path("/tmp/r")
    fails = [TestCase("tests/test_a.py::test_x", "test_x", "failed")]
    assert build_rerun(Detection("pytest", "", ["py", "-m", "pytest"]), fails, rep)[-1] == "tests/test_a.py::test_x"
    go = build_rerun(Detection("go", "", ["go", "test"]), [TestCase("ex.com/m/a::TestMul/small", "", "failed"),
                                                           TestCase("ex.com/m/b::TestAdd", "", "failed")], rep)
    assert go == ["go", "test", "-json", "-run=^(TestAdd|TestMul)$", "ex.com/m/a", "ex.com/m/b"]
    cargo = build_rerun(Detection("cargo", "", ["cargo", "test"]), [TestCase("tests::muls", "", "failed")], rep)
    assert cargo[-3:] == ["--", "--exact", "tests::muls"]
    jest = build_rerun(Detection("jest", "", ["node", "j"]), [TestCase("a.test.js::calc broken add", "", "failed")], rep)
    assert r"--testNamePattern=^(?:calc\ broken\ add)$" in jest and jest[-1] == "a.test.js"


def _fixture_json(name, root):
    return (FIXTURES / name).read_text(encoding="utf-8").replace("{root}", json.dumps(str(root))[1:-1])


def test_parse_jest(tmp_path):
    tests, errors = parse_js(tmp_path, _fixture_json("jest.json", tmp_path))
    by = {t.id: t for t in tests}
    assert [t.status for t in tests] == ["passed", "failed", "skipped"]
    bad = by["j/calc.test.js::calc broken add"]
    assert (bad.file, bad.line) == ("j/calc.test.js", 4)
    assert "Expected: 3" in bad.message and "node_modules" not in bad.message
    assert [e.id for e in errors] == ["j/bad.test.js"] and "failed to run" in errors[0].message


def test_parse_vitest(tmp_path):
    tests, errors = parse_js(tmp_path, _fixture_json("vitest.json", tmp_path))
    failed = [t for t in tests if t.status == "failed"]
    assert len(tests) == 3 and len(failed) == 1
    assert failed[0].id == "v/calc.test.mjs::calc broken add" and failed[0].line == 5
    assert errors and errors[0].file == "v/bad.test.mjs"


def test_parse_go():
    tests, errors = parse_go((FIXTURES / "go.jsonl").read_text(encoding="utf-8"))
    by = {t.id: t for t in tests}
    small = by["example.com/demo/mathx::TestMul/small"]
    assert small.status == "failed" and (small.file, small.line) == ("mathx_test.go", 14)
    assert "want 6" in small.message
    assert "example.com/demo/mathx::TestMul" not in by  # parent of a failed subtest is not double-counted
    assert by["example.com/demo/mathx::TestSkip"].status == "skipped"
    assert by["example.com/demo/mathx::TestSkip"].message == "needs network"
    assert errors == []


def test_parse_go_build_failure():
    events = [
        {"ImportPath": "ex.com/b [ex.com/b.test]", "Action": "build-output", "Output": "b.go:2:23: cannot use \"s\"\n"},
        {"ImportPath": "ex.com/b [ex.com/b.test]", "Action": "build-fail"},
        {"Package": "ex.com/b", "Action": "output", "Output": "FAIL\tex.com/b [build failed]\n"},
        {"Package": "ex.com/b", "Action": "fail", "Elapsed": 0},
    ]
    tests, errors = parse_go("\n".join(json.dumps(e) for e in events))
    assert tests == [] and len(errors) == 1
    assert errors[0].id == "ex.com/b" and "cannot use" in errors[0].message


def test_parse_cargo():
    tests, errors = parse_cargo((FIXTURES / "cargo.txt").read_text(encoding="utf-8"))
    by = {t.id: t for t in tests}
    assert by["tests::adds"].status == "passed"
    assert by["tests::slow"].status == "skipped" and by["tests::slow"].message == "slow"
    muls = by["tests::muls"]
    assert muls.status == "failed" and (muls.file, muls.line) == ("src/lib.rs", 10) and "left: 5" in muls.message
    assert errors == []


def test_parse_cargo_compile_error():
    out = "   Compiling demo v0.1.0\nerror[E0308]: mismatched types\n --> src/lib.rs:1:40\n"
    tests, errors = parse_cargo(out)
    assert tests == [] and errors[0].status == "error" and "mismatched types" in errors[0].message


def test_parse_pytest_junit(tmp_path):
    xml = """<?xml version="1.0"?><testsuites><testsuite>
      <testcase classname="tests.test_a" name="test_ok" file="tests/test_a.py" line="3" time="0.01"/>
      <testcase classname="tests.test_a.TestK" name="test_p[1-2]" file="tests/test_a.py" line="9" time="0.02">
        <failure message="assert 1 == 2">tests/test_a.py:12: in test_p
    assert 1 == 2
E   assert 1 == 2</failure></testcase>
      <testcase classname="tests.test_a" name="test_s" file="tests/test_a.py" line="14" time="0">
        <skipped type="pytest.skip" message="later">later</skipped></testcase>
      <testcase classname="" name="tests.test_broken" time="0">
        <error message="collection failure">ImportError: no module named nope</error></testcase>
    </testsuite></testsuites>"""
    tests, errors = parse_pytest(tmp_path, xml)
    assert [t.id for t in tests] == ["tests/test_a.py::test_ok", "tests/test_a.py::TestK::test_p[1-2]", "tests/test_a.py::test_s"]
    assert tests[1].status == "failed" and tests[1].line == 12 and "assert 1 == 2" in tests[1].message
    assert tests[2].message == "later"
    assert len(errors) == 1 and "ImportError" in errors[0].message
    assert parse_pytest(tmp_path, "not xml") == ([], [])


def test_parse_list(tmp_path):
    assert parse_list("pytest", tmp_path, "tests/test_a.py::test_x\ntests/test_a.py::test_y\n\n2 tests collected in 0.01s\n") == \
        ["tests/test_a.py::test_x", "tests/test_a.py::test_y"]
    go = "TestA\nTestB\nok  \tex.com/m/a\t0.002s\n?   \tex.com/m/c\t[no test files]\nTestC\nok  \tex.com/m/b\t0.001s\n"
    assert parse_list("go", tmp_path, go) == ["ex.com/m/a::TestA", "ex.com/m/a::TestB", "ex.com/m/b::TestC"]
    assert parse_list("cargo", tmp_path, "tests::a: test\ntests::b: test\n\n2 tests, 0 benchmarks\n") == ["tests::a", "tests::b"]
    assert parse_list("jest", tmp_path, json.dumps([str(tmp_path / "a.test.js")])) == ["a.test.js"]
    vit = json.dumps([{"name": "calc > adds", "file": str(tmp_path / "v/c.test.ts")}])
    assert parse_list("vitest", tmp_path, vit) == ["v/c.test.ts::calc adds"]
