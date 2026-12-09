import shutil

import pytest
from conftest import PYTHON, write

from mcp_test_runner.frameworks import ToolError
from mcp_test_runner.runner import Project


def test_run_pytest_reports_failure_with_location(pyproj):
    r = Project(pyproj, python=PYTHON).run()
    assert r.status == "failed" and r.exit_code == 1
    assert r.counts() == {"passed": 3, "failed": 1, "skipped": 1, "errors": 0}
    (bad,) = r.failures()
    assert bad.id == "tests/test_calc.py::test_div" and (bad.file, bad.line) == ("tests/test_calc.py", 10)
    assert "assert 18 == 2" in bad.message
    ids = {t.id for t in r.tests}
    assert "tests/test_calc.py::TestEdge::test_add_param[2-0]" in ids


def test_targets_pattern_and_fail_fast(pyproj):
    p = Project(pyproj, python=PYTHON)
    assert p.run(targets=["tests/test_calc.py::test_add"]).counts()["passed"] == 1
    assert p.run(pattern="add_param").counts() == {"passed": 2, "failed": 0, "skipped": 0, "errors": 0}
    assert p.run(fail_fast=True).counts()["failed"] == 1
    assert p.run(pattern="nothing_matches").status == "no tests"


def test_rerun_failed_after_fix(pyproj):
    p = Project(pyproj, python=PYTHON)
    with pytest.raises(ToolError, match="no previous run"):
        p.rerun_failed()
    assert p.run().status == "failed"
    (pyproj / "calc.py").write_text((pyproj / "calc.py").read_text().replace("a * b  # bug", "a / b"))
    again = p.rerun_failed()
    assert again.status == "passed" and [t.id for t in again.tests] == ["tests/test_calc.py::test_div"]
    with pytest.raises(ToolError, match="no failed tests"):
        p.rerun_failed()


def test_output_and_collection_error(pyproj):
    write(pyproj, {"tests/test_broken.py": "import does_not_exist\n"})
    p = Project(pyproj, python=PYTHON)
    r = p.run()
    assert r.status == "failed" and any("does_not_exist" in e.message for e in r.failures())
    out = p.output(50)
    assert out.startswith("$ ") and "does_not_exist" in out


def test_timeout_kills_the_run(tmp_path):
    write(tmp_path, {"tests/test_slow.py": "import time\n\ndef test_slow():\n    time.sleep(30)\n"})
    r = Project(tmp_path, python=PYTHON).run(timeout=2)
    assert r.timed_out and r.status == "timeout" and r.duration < 20


def test_bad_inputs(pyproj):
    p = Project(pyproj, python=PYTHON)
    for kwargs in ({"targets": ["../x"]}, {"targets": "tests"}, {"pattern": "-p evil"}, {"timeout": 0}, {"framework": "go"}):
        with pytest.raises(ToolError):
            p.run(**kwargs)
    with pytest.raises(ToolError, match="not found"):
        Project(pyproj, python="/nonexistent/python").run()


def test_list_pytest(pyproj):
    names = Project(pyproj, python=PYTHON).list_tests()
    assert len(names) == 5 and "tests/test_calc.py::TestEdge::test_later" in names


@pytest.mark.skipif(shutil.which("go") is None, reason="go not installed")
def test_go_end_to_end(tmp_path):
    write(tmp_path, {
        "go.mod": "module example.com/demo\n\ngo 1.21\n",
        "mathx/mathx.go": "package mathx\n\nfunc Mul(a, b int) int { return a + b }\n",
        "mathx/mathx_test.go": 'package mathx\n\nimport "testing"\n\nfunc TestMul(t *testing.T) {\n\tif got := Mul(2, 3); got != 6 {\n\t\tt.Errorf("Mul(2, 3) = %d, want 6", got)\n\t}\n}\n\nfunc TestOne(t *testing.T) {}\n',
    })
    p = Project(tmp_path)
    assert p.list_tests() == ["example.com/demo/mathx::TestMul", "example.com/demo/mathx::TestOne"]
    r = p.run()
    assert r.counts()["failed"] == 1 and r.failures()[0].line == 7
    (tmp_path / "mathx/mathx.go").write_text("package mathx\n\nfunc Mul(a, b int) int { return a * b }\n")
    again = p.rerun_failed()
    assert again.status == "passed" and [t.name for t in again.tests] == ["TestMul"]


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_cargo_end_to_end(tmp_path):
    write(tmp_path, {
        "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
        "src/lib.rs": "pub fn mul(a: i32, b: i32) -> i32 { a + b }\n\n#[cfg(test)]\nmod tests {\n    use super::*;\n    #[test]\n    fn muls() { assert_eq!(mul(2, 3), 6); }\n    #[test]\n    fn ones() { assert_eq!(mul(1, 1), 2); }\n}\n",
    })
    p = Project(tmp_path, timeout=600)
    r = p.run()
    assert r.counts()["failed"] == 1 and r.failures()[0].id == "tests::muls"
    assert sorted(p.list_tests()) == ["tests::muls", "tests::ones"]
