"""verify-spec used to exit 0 without checking anything: a specification in the format
`baselayer run` writes (`**A1. NAME**`) loaded as 0 claims and every check "ran", and a
specification whose every citation was invented also exited 0. No model calls.
"""
import json

import pytest

from baselayer.verification import run as vrun
from baselayer.verification.spec_io import load_spec, parse_markdown_layer
from tests.test_verification import LIVE, LIVE2, claim, make_db, make_spec

STATIC = """## Injectable Block

**A1. PLAIN WORDS**
They say the thing plainly.

Active when: a draft is being edited

provenance: [F-%s]

**P2. HARD NEWS**: bad news arrives → they ask for the number first
Detection: a loss is reported
provenance: [F-%s, F-%s]
"""


@pytest.fixture
def corpus(tmp_path):
    make_db(tmp_path / "corpus" / "data" / "database" / "memory.db")
    return tmp_path / "corpus"


def _run(tmp_path, corpus, spec, name="o"):
    return vrun.main([str(spec), "--label", "t", "--corpus", str(corpus), "--out",
                      str(tmp_path / name)])


def test_the_static_format_is_read(tmp_path, corpus, capsys):
    a, b = parse_markdown_layer(STATIC % (LIVE[:8], LIVE[:8], LIVE2[:8]), "anchors", "t")
    assert (a.id, a.name, a.statement) == ("A1", "PLAIN WORDS", "They say the thing plainly.")
    assert a.active_when == "a draft is being edited" and a.fact_ids == [LIVE[:8]]
    assert (b.id, b.name) == ("P2", "HARD NEWS") and b.fact_ids == [LIVE[:8], LIVE2[:8]]
    assert b.statement.startswith("bad news arrives") and "provenance" not in b.statement
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "anchors_v4.md").write_text(STATIC % (LIVE[:8], LIVE[:8], LIVE2[:8]), encoding="utf-8")
    assert _run(tmp_path, corpus, spec) == 0
    assert json.loads((tmp_path / "o" / "t.verification.json").read_text("utf-8"))["summary"]["claims"] == 2


def test_an_unreadable_specification_is_not_a_pass(tmp_path, corpus, capsys):
    spec = tmp_path / "spec"
    spec.mkdir()
    (spec / "anchors.md").write_text("Prose with no claim headings.\n", encoding="utf-8")
    assert _run(tmp_path, corpus, spec) == 2
    assert "nothing was verified" in capsys.readouterr().out


def test_one_unreadable_layer_among_good_ones_is_not_a_pass(tmp_path, corpus, capsys):
    spec = tmp_path / "spec"
    make_spec(spec, {"anchors": [claim("A1", "X", [LIVE])]})
    (spec / "core.md").write_text("Prose with no claim headings.\n", encoding="utf-8")
    assert _run(tmp_path, corpus, spec) == 2
    assert "core: 0 claims parsed" in capsys.readouterr().out


@pytest.mark.parametrize("facts", [["99999999"], []])
def test_invented_or_missing_citations_exit_nonzero(tmp_path, corpus, facts, capsys):
    spec = tmp_path / "spec"
    make_spec(spec, {"anchors": [claim("A1", "X", facts)]})
    assert _run(tmp_path, corpus, spec) == 1
    assert "the specification is broken" in capsys.readouterr().out


def test_a_sound_specification_still_exits_zero(tmp_path, corpus):
    spec = tmp_path / "spec"
    make_spec(spec, {"anchors": [claim("A1", "X", [LIVE])]})
    assert _run(tmp_path, corpus, spec) == 0
    assert len(load_spec(spec, "t").claims) == 1
