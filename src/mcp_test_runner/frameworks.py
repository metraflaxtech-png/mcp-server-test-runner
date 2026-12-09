"""Test framework detection, allow-listed command building, and result parsers.

Everything here is pure: functions take paths or runner output and return data.
Running processes is the job of ``runner.py``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

FRAMEWORKS = ["pytest", "go", "cargo", "jest", "vitest"]

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class ToolError(Exception):
    """An expected failure that is reported to the agent as an ``isError`` result."""


@dataclass
class TestCase:
    __test__ = False  # not a pytest test class

    id: str                      # id that can be passed back to run_tests ``targets`` / rerun_failed
    name: str
    status: str                  # passed | failed | error | skipped
    file: str | None = None
    line: int | None = None
    duration: float | None = None  # seconds
    message: str = ""            # failure excerpt or skip reason


@dataclass
class Detection:
    framework: str
    reason: str
    command: list[str]           # base command, without per-run options


@dataclass
class RunResult:
    framework: str
    command: list[str]
    exit_code: int | None
    duration: float
    tests: list[TestCase] = field(default_factory=list)
    errors: list[TestCase] = field(default_factory=list)  # collection, build or suite-level errors
    timed_out: bool = False

    def counts(self) -> dict[str, int]:
        c = {"passed": 0, "failed": 0, "skipped": 0, "errors": len(self.errors)}
        for t in self.tests:
            if t.status == "passed":
                c["passed"] += 1
            elif t.status == "skipped":
                c["skipped"] += 1
            elif t.status == "error":
                c["errors"] += 1
            else:
                c["failed"] += 1
        return c

    @property
    def status(self) -> str:
        if self.timed_out:
            return "timeout"
        c = self.counts()
        if c["failed"] or c["errors"]:
            return "failed"
        if not self.tests:
            return "error" if self.exit_code not in (0, 5) else "no tests"
        return "passed" if self.exit_code == 0 else "error"

    def failures(self) -> list[TestCase]:
        return self.errors + [t for t in self.tests if t.status in ("failed", "error")]

    def to_dict(self) -> dict[str, Any]:
        return {
            "framework": self.framework,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration, 3),
            "counts": self.counts(),
            "command": self.command,
            "failures": [asdict(t) for t in self.failures()],
        }


def display_command(root: Path, cmd: list[str]) -> list[str]:
    """The command as shown to the agent: temp report paths hidden, project-local interpreter made relative."""
    shown = []
    for i, part in enumerate(cmd):
        if part.startswith(("--junitxml=", "--outputFile=")):
            part = part.split("=", 1)[0] + "=<tmp>"
        elif i == 0 and part.startswith(str(root) + os.sep):
            part = Path(part).relative_to(root).as_posix()
        shown.append(part)
    return shown


def strip_ansi(text: str) -> str:
    return ANSI.sub("", text)


def excerpt(text: str, max_lines: int = 30) -> str:
    lines = strip_ansi(text).strip("\n").splitlines()
    if len(lines) <= max_lines:
        return "\n".join(lines)
    return "\n".join(lines[:max_lines] + [f"... ({len(lines) - max_lines} more lines; see get_test_output)"])


# ---------------------------------------------------------------- detection

def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def find_python(root: Path, override: str | None = None) -> str:
    """The interpreter to run pytest with: --python, then a project virtualenv, then $VIRTUAL_ENV, then PATH."""
    if override:
        return override
    for venv in (".venv", "venv", "env"):
        for rel in ("bin/python", "Scripts/python.exe"):
            cand = root / venv / rel
            if cand.is_file():
                return str(cand)
    active = os.environ.get("VIRTUAL_ENV")
    if active:
        for rel in ("bin/python", "Scripts/python.exe"):
            if (Path(active) / rel).is_file():
                return str(Path(active) / rel)
    return shutil.which("python3") or shutil.which("python") or sys.executable


def _has_python_tests(root: Path) -> bool:
    for d in (root / "tests", root / "test", root):
        if d.is_dir() and (any(d.glob("test_*.py")) or any(d.glob("*_test.py"))):
            return True
    return False


def _package_json(root: Path) -> dict[str, Any]:
    try:
        data = json.loads(_read(root / "package.json") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


JS_ENTRY = {"jest": "node_modules/jest/bin/jest.js", "vitest": "node_modules/vitest/vitest.mjs"}


def detect(root: Path, python: str | None = None) -> list[Detection]:
    """Find the test frameworks a project uses, from its config files. Never runs anything."""
    found: list[Detection] = []
    pyproject = _read(root / "pyproject.toml")
    py_reason = None
    if "[tool.pytest" in pyproject:
        py_reason = "pyproject.toml [tool.pytest.ini_options]"
    elif (root / "pytest.ini").is_file():
        py_reason = "pytest.ini"
    elif "[pytest]" in _read(root / "tox.ini"):
        py_reason = "tox.ini [pytest]"
    elif "[tool:pytest]" in _read(root / "setup.cfg"):
        py_reason = "setup.cfg [tool:pytest]"
    elif (root / "conftest.py").is_file() or (root / "tests" / "conftest.py").is_file():
        py_reason = "conftest.py"
    elif _has_python_tests(root):
        py_reason = "test_*.py files"
    if py_reason:
        found.append(Detection("pytest", py_reason, [find_python(root, python), "-m", "pytest"]))
    if (root / "go.mod").is_file():
        found.append(Detection("go", "go.mod", ["go", "test"]))
    if (root / "Cargo.toml").is_file():
        found.append(Detection("cargo", "Cargo.toml", ["cargo", "test"]))
    pkg = _package_json(root)
    deps: dict[str, Any] = {}
    for key in ("dependencies", "devDependencies"):
        if isinstance(pkg.get(key), dict):
            deps.update(pkg[key])
    for name in ("vitest", "jest"):
        if name in deps:
            entry = JS_ENTRY[name]
            reason = f"package.json {name}"
            if not (root / entry).is_file():
                reason += f" (not installed: run your package manager's install; {entry} is missing)"
            found.append(Detection(name, reason, ["node", entry] + (["run"] if name == "vitest" else [])))
    return found


def pick(detections: list[Detection], framework: str | None) -> Detection:
    if framework:
        for d in detections:
            if d.framework == framework:
                return d
        names = ", ".join(d.framework for d in detections) or "none"
        raise ToolError(f"{framework} was not detected in this project (detected: {names})")
    if not detections:
        raise ToolError("no supported test framework found (looked for pytest, go.mod, Cargo.toml, jest, vitest)")
    if len(detections) > 1:
        names = ", ".join(d.framework for d in detections)
        raise ToolError(f"several test frameworks detected ({names}); pass `framework` to choose one")
    return detections[0]


# ---------------------------------------------------------------- input validation

def check_arg(value: Any, what: str) -> str:
    """User-supplied strings may never become options, and may not contain control characters."""
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"{what} must be a non-empty string")
    if value.startswith("-"):
        raise ToolError(f"{what} may not start with '-': {value!r}")
    if any(ch in value for ch in "\x00\n\r") or len(value) > 1000:
        raise ToolError(f"{what} contains invalid characters or is too long")
    return value


def check_path(root: Path, value: str, what: str = "target") -> str:
    check_arg(value, what)
    full = (root / value).resolve()
    if full != root and root not in full.parents:
        raise ToolError(f"{what} is outside the project: {value!r}")
    return value


def check_target(root: Path, framework: str, target: str) -> str:
    """Validate one run target. Paths must stay inside the project; ids follow each runner's syntax."""
    check_arg(target, "target")
    if framework == "pytest":
        check_path(root, target.split("::", 1)[0].split("[", 1)[0])
    elif framework == "go":
        if not target.startswith("./"):
            raise ToolError(f"go target must be a relative package like ./... or ./pkg/...: {target!r}")
        check_path(root, target[2:].removesuffix("...").rstrip("/") or ".")
    elif framework in ("jest", "vitest"):
        check_path(root, target)
    return target  # cargo: a test-name filter


# ---------------------------------------------------------------- command building

def build_run(d: Detection, root: Path, targets: list[str], pattern: str | None, fail_fast: bool, report: Path) -> list[str]:
    fw = d.framework
    targets = [check_target(root, fw, t) for t in targets]
    if pattern is not None:
        check_arg(pattern, "pattern")
    cmd = list(d.command)
    if fw == "pytest":
        cmd += ["-q", "--tb=short", "--color=no", "-o", "junit_family=xunit1", f"--junitxml={report}"]
        cmd += ["-x"] if fail_fast else []
        cmd += ["-k", pattern] if pattern else []
        cmd += targets
    elif fw == "go":
        cmd += ["-json"] + (["-failfast"] if fail_fast else []) + ([f"-run={pattern}"] if pattern else [])
        cmd += targets or ["./..."]
    elif fw == "cargo":
        cmd += [] if fail_fast else ["--no-fail-fast"]
        filters = targets + ([pattern] if pattern else [])
        cmd += ["--", *filters] if filters else []
    elif fw == "jest":
        cmd += ["--ci", "--json", f"--outputFile={report}", "--testLocationInResults"]
        cmd += ["--bail"] if fail_fast else []
        cmd += [f"--testNamePattern={pattern}"] if pattern else []
        cmd += ["--runTestsByPath", *targets] if targets else []
    elif fw == "vitest":
        cmd += ["--reporter=default", "--reporter=json", f"--outputFile={report}"]
        cmd += ["--bail=1"] if fail_fast else []
        cmd += [f"--testNamePattern={pattern}"] if pattern else []
        cmd += targets
    return cmd


def build_rerun(d: Detection, failed: list[TestCase], report: Path) -> list[str]:
    """A command that re-runs exactly the given failed tests."""
    fw = d.framework
    cmd = list(d.command)
    ids = [t.id for t in failed]
    if fw == "pytest":
        return cmd + ["-q", "--tb=short", "--color=no", "-o", "junit_family=xunit1", f"--junitxml={report}", *ids]
    if fw == "go":
        pkgs = sorted({i.split("::", 1)[0] for i in ids})
        names = sorted({re.escape(i.split("::", 1)[1].split("/", 1)[0]) for i in ids if "::" in i})
        run = [f"-run=^({'|'.join(names)})$"] if names else []
        return cmd + ["-json", *run, *pkgs]
    if fw == "cargo":
        return cmd + ["--no-fail-fast", "--", "--exact", *ids]
    files = sorted({i.split("::", 1)[0] for i in ids})
    names = sorted({re.escape(i.split("::", 1)[1]) for i in ids if "::" in i})
    name_opt = [f"--testNamePattern=^(?:{'|'.join(names)})$"] if names else []
    if fw == "jest":
        return cmd + ["--ci", "--json", f"--outputFile={report}", "--testLocationInResults", *name_opt, "--runTestsByPath", *files]
    return cmd + ["--reporter=default", "--reporter=json", f"--outputFile={report}", *name_opt, *files]


def build_list(d: Detection, root: Path, targets: list[str]) -> list[str]:
    fw = d.framework
    targets = [check_target(root, fw, t) for t in targets]
    cmd = list(d.command)
    if fw == "pytest":
        return cmd + ["--collect-only", "-q", "--color=no", *targets]
    if fw == "go":
        return cmd + ["-list", ".", *(targets or ["./..."])]
    if fw == "cargo":
        return cmd + ["--", "--list", *targets]
    if fw == "jest":
        return cmd + ["--listTests", "--json", *targets]
    return ["node", JS_ENTRY["vitest"], "list", "--json", *targets]


def parse_list(fw: str, root: Path, stdout: str) -> list[str]:
    out = strip_ansi(stdout)
    if fw == "pytest":
        return [ln for ln in out.splitlines() if "::" in ln and not ln.startswith(" ")]
    if fw == "go":
        tests, pkg_tests = [], []
        for ln in out.splitlines():
            if ln.startswith(("Test", "Example", "Benchmark", "Fuzz")) and " " not in ln:
                pkg_tests.append(ln)
            elif ln.startswith("ok ") or ln.startswith("?"):
                parts = ln.split()
                pkg = parts[1] if len(parts) > 1 else "?"
                tests += [f"{pkg}::{t}" for t in pkg_tests]
                pkg_tests = []
        return tests
    if fw == "cargo":
        return [ln[: -len(": test")] for ln in out.splitlines() if ln.endswith(": test")]
    try:
        data = json.loads(out[out.index("[") : out.rindex("]") + 1])
    except ValueError:
        return []
    names = []
    for item in data:
        if isinstance(item, str):
            names.append(_rel(root, item))
        elif isinstance(item, dict) and "file" in item:
            names.append(f"{_rel(root, item['file'])}::{item['name'].replace(' > ', ' ')}" if item.get("name") else _rel(root, item["file"]))
    return names


# ---------------------------------------------------------------- parsers

def _rel(root: Path, path: str) -> str:
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return path


def _last_location(text: str, prefer: str | None = None) -> tuple[str | None, int | None]:
    """The last ``file:line`` in a traceback, preferring a given file."""
    hits = [(f.replace("\\", "/"), n) for f, n in re.findall(r"([\w./\\-]+\.\w+):(\d+)", text)]
    if prefer:
        own = [h for h in hits if h[0].endswith(prefer) or prefer.endswith(h[0])]
        hits = own or hits
    if not hits:
        return None, None
    return hits[-1][0], int(hits[-1][1])


def parse_pytest(root: Path, junit_xml: str) -> tuple[list[TestCase], list[TestCase]]:
    tests: list[TestCase] = []
    errors: list[TestCase] = []
    try:
        tree = ET.fromstring(junit_xml)
    except ET.ParseError:
        return tests, errors
    for case in tree.iter("testcase"):
        name = case.get("name", "?")
        classname = case.get("classname", "")
        file = case.get("file")
        if file:
            file = file.replace("\\", "/")  # Windows reports backslashes; node ids accept forward slashes
            module = file[:-3].replace("/", ".").replace("\\", ".") if file.endswith(".py") else ""
            rest = classname[len(module):].lstrip(".") if module and classname.startswith(module) else ""
            node_id = "::".join([file, *([p for p in rest.split(".") if p]), name])
        else:
            node_id = f"{classname}::{name}" if classname else name
        line = case.get("line")
        tc = TestCase(node_id, name, "passed", file, int(line) + 1 if line and line.isdigit() else None,
                      float(case.get("time", 0) or 0))
        for tag in ("failure", "error", "skipped"):
            el = case.find(tag)
            if el is None:
                continue
            body = (el.text or "").strip()
            msg = el.get("message", "")
            if tag == "skipped":
                tc.status, tc.message = "skipped", msg
            else:
                tc.status = "failed" if tag == "failure" else "error"
                tc.message = excerpt(body or msg)
                f, ln = _last_location(body, file)
                if f and ln:
                    tc.file, tc.line = f, ln
            break
        if not file and tc.status == "error" and not classname:
            errors.append(tc)  # collection error for a module
        else:
            tests.append(tc)
    return tests, errors


def parse_go(stdout: str) -> tuple[list[TestCase], list[TestCase]]:
    outputs: dict[tuple[str, str], list[str]] = {}
    results: dict[tuple[str, str], TestCase] = {}
    pkg_fail: dict[str, float] = {}
    for raw in stdout.splitlines():
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        pkg = ev.get("Package") or ev.get("ImportPath", "")
        test = ev.get("Test") or ""
        action = ev.get("Action")
        key = (pkg, test)
        if action in ("output", "build-output"):
            outputs.setdefault(key, []).append(ev.get("Output", ""))
        elif action in ("pass", "fail", "skip"):
            if test:
                status = {"pass": "passed", "fail": "failed", "skip": "skipped"}[action]
                results[key] = TestCase(f"{pkg}::{test}", test, status, duration=ev.get("Elapsed"))
            elif action == "fail":
                pkg_fail[pkg] = ev.get("Elapsed") or 0.0
        elif action == "build-fail":
            pkg_fail.setdefault(pkg.split(" [", 1)[0], 0.0)
    tests = list(results.values())
    for t in tests:
        pkg, name = t.id.split("::", 1)
        text = "".join(outputs.get((pkg, name), []))
        if t.status == "failed":
            body = "\n".join(ln for ln in text.splitlines()
                             if not ln.lstrip().startswith(("=== RUN", "=== PAUSE", "=== CONT", "--- FAIL", "--- PASS")))
            t.message = excerpt(body)
            t.file, t.line = _last_location(body)
        elif t.status == "skipped":
            m = re.search(r"\S+\.go:\d+: (.*)", text)
            t.message = m.group(1) if m else ""
    # parent tests fail when a subtest fails; keep the leaf failures only
    failed_names = {t.id for t in tests if t.status == "failed"}
    for t in tests:
        if t.status == "failed" and any(o.startswith(t.id + "/") for o in failed_names):
            t.status = "failed-parent"
    tests = [t for t in tests if t.status != "failed-parent"]
    errors = []
    failed_pkgs = {t.id.split("::", 1)[0] for t in tests if t.status == "failed"}
    for pkg in pkg_fail:
        if pkg not in failed_pkgs:
            text = "".join(outputs.get((pkg, ""), []))
            for (p, _t), chunks in outputs.items():
                if p.startswith(pkg) and p != pkg and not _t:
                    text += "".join(chunks)
            errors.append(TestCase(pkg, pkg, "error", message=excerpt(text or "package failed (build error?)")))
    return tests, errors


_CARGO_LINE = re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)(?:, (.*))?$")


def parse_cargo(output: str) -> tuple[list[TestCase], list[TestCase]]:
    text = strip_ansi(output)
    tests: dict[str, TestCase] = {}
    for ln in text.splitlines():
        m = _CARGO_LINE.match(ln.strip())
        if m:
            status = {"ok": "passed", "FAILED": "failed", "ignored": "skipped"}[m.group(2)]
            tests[m.group(1)] = TestCase(m.group(1), m.group(1), status, message=m.group(3) or "")
    for m in re.finditer(r"^---- (\S+) stdout ----\n(.*?)(?=^---- |^failures:|^test result:|\Z)", text, re.M | re.S):
        t = tests.get(m.group(1))
        if t:
            t.message = excerpt(m.group(2))
            loc = re.search(r"panicked at ([^:\s]+):(\d+)", m.group(2))
            if loc:
                t.file, t.line = loc.group(1), int(loc.group(2))
    errors = []
    if re.search(r"^error(\[\w+\])?: ", text, re.M) and not any(t.status == "failed" for t in tests.values()):
        first = re.search(r"^error(\[\w+\])?: .*", text, re.M)
        errors.append(TestCase("build", "cargo build", "error", message=excerpt(text[first.start():] if first else text)))
    return list(tests.values()), errors


def parse_js(root: Path, report_json: str) -> tuple[list[TestCase], list[TestCase]]:
    """Jest ``--json`` and Vitest ``--reporter=json`` share this format."""
    try:
        data = json.loads(report_json)
    except ValueError:
        return [], []
    tests: list[TestCase] = []
    errors: list[TestCase] = []
    status_map = {"passed": "passed", "failed": "failed", "pending": "skipped", "skipped": "skipped", "todo": "skipped", "disabled": "skipped"}
    for suite in data.get("testResults", []):
        file = _rel(root, suite.get("name", "?"))
        cases = suite.get("assertionResults") or []
        for a in cases:
            full = a.get("fullName") or " ".join([*a.get("ancestorTitles", []), a.get("title", "")]).strip()
            loc = a.get("location") or {}
            dur = a.get("duration")
            tc = TestCase(f"{file}::{full}", full, status_map.get(a.get("status"), "failed"), file,
                          loc.get("line"), dur / 1000 if isinstance(dur, (int, float)) else None)
            if tc.status == "failed":
                msg = "\n".join(a.get("failureMessages") or [])
                msg = "\n".join(ln for ln in msg.splitlines() if "node_modules" not in ln and "node:internal" not in ln and "<anonymous>" not in ln)
                tc.message = excerpt(msg)
                if tc.line is None:
                    _f, tc.line = _last_location(msg, Path(file).name)
            tests.append(tc)
        if suite.get("status") == "failed" and not any(t.status == "failed" for t in tests if t.file == file):
            errors.append(TestCase(file, file, "error", file, message=excerpt(suite.get("message") or "test file failed to run")))
    return tests, errors
