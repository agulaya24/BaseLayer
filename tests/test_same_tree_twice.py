"""assemble marks a one-off VERIFIED when a majority of runs found it. The same tree given twice
agreed with itself, so everything in it was marked verified. No API calls.
"""
import json

import pytest

from baselayer.distillation import assemble as asm
from tests.test_artifact_stamps import V, _tree


def test_the_same_tree_given_twice_is_refused(tmp_path):
    p, q = tmp_path / "a.json", tmp_path / "copy.json"
    for f in (p, q):
        f.write_text(json.dumps(_tree("r1", V)), encoding="utf-8")
    for paths in ([p, p], [p, q]):
        with pytest.raises(SystemExit, match="given more than once"):
            asm.assemble(asm.load(paths))


def test_different_runs_still_verify(capsys):
    pkg = asm.assemble([_tree("r1", V), _tree("r2", V)])
    assert pkg["singularities_verified"] and pkg["stamp"]
