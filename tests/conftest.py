import sys
import textwrap
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(body).lstrip("\n"))
    return root


@pytest.fixture()
def pyproj(tmp_path: Path) -> Path:
    """A tiny pytest project with one bug, a parametrized class test and a skip."""
    return write(tmp_path / "py", {
        "pyproject.toml": '[tool.pytest.ini_options]\npythonpath = ["."]\n',
        "calc.py": """
            def add(a, b):
                return a + b


            def div(a, b):
                return a * b  # bug
            """,
        "tests/test_calc.py": """
            import pytest
            from calc import add, div


            def test_add():
                assert add(2, 3) == 5


            def test_div():
                assert div(6, 3) == 2


            class TestEdge:
                @pytest.mark.parametrize("a,b", [(1, 1), (2, 0)])
                def test_add_param(self, a, b):
                    assert add(a, b) >= a

                @pytest.mark.skip(reason="not implemented yet")
                def test_later(self):
                    pass
            """,
    })


PYTHON = sys.executable  # the interpreter running these tests has pytest installed
