"""`pip install` on Windows. The pins allowed only chromadb 0.6 (its chroma-hnswlib has no Windows
wheel for Python 3.12 or later) and numpy 1.26 (none for 3.13), so the README's install line ended
in "Microsoft Visual C++ 14.0 is required". Checked by real installs on 2026-12-22; this pins the
versions that installed.
"""
import re
from pathlib import Path

import pytest

requirements = pytest.importorskip("packaging.requirements")
PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _spec(name):
    text = PYPROJECT.read_text(encoding="utf-8").split("dependencies = [", 1)[1].split("\n]", 1)[0]
    reqs = [requirements.Requirement(r) for r in re.findall(r'^\s*"([^"]+)"', text, re.M)]
    return next(r.specifier for r in reqs if r.name == name)


@pytest.mark.parametrize("name, versions", [("chromadb", ["0.6.3", "1.5.9"]),
                                            ("numpy", ["1.26.4", "2.5.5"])])
def test_a_version_with_windows_wheels_is_allowed(name, versions):
    assert all(v in _spec(name) for v in versions)
