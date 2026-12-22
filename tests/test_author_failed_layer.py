"""`baselayer author` (and `baselayer run`) with a layer that was not written.

A layer whose reply was empty was skipped without a word, and one cut off at the output limit was
stored as if complete. The command exited 0 either way, `run` printed "Your specification is
ready", and an older file for that layer stayed served. No API calls: fake generators and client.
"""
import sys
from types import SimpleNamespace as NS

import pytest

import baselayer.api_client as ac
import baselayer.author_layers as al
from tests.test_turn_extraction import env  # noqa: F401  (a temp corpus)

GOOD = "**A1. PLAIN**\nThey say it plainly."


@pytest.fixture
def layers(env, monkeypatch, tmp_path):
    d = tmp_path / "layers"
    monkeypatch.setattr(al, "get_db", env.get_db)
    monkeypatch.setattr(al, "IDENTITY_LAYERS_DIR", d)
    for n in ("anchors", "core", "predictions"):
        monkeypatch.setattr(al, "%s_LAYER_FILE" % n.upper(), d / ("%s_v4.md" % n))
        monkeypatch.setattr(al, "retrieve_%s_facts" % n, lambda conn: {"count": 3, "source": "x"})
        monkeypatch.setattr(al, "generate_%s" % n, lambda conn, use_citations: (GOOD, None))
    import baselayer.verify_provenance as vp
    monkeypatch.setattr(vp, "generate_vector_provenance", lambda layer: [])
    c = env.get_db()
    c.execute("INSERT INTO memory_facts (id, fact_text) VALUES ('f1', 'x')")
    c.commit()
    c.close()
    monkeypatch.setattr(sys, "argv", ["author_layers.py", "--generate", "all"])
    return d


def _boom(conn, use_citations):
    raise al.LayerNotWritten("cut off")


@pytest.mark.parametrize("bad", [lambda conn, use_citations: ("", []), _boom])
def test_a_layer_that_failed_stops_the_command_and_the_others_are_kept(layers, monkeypatch,
                                                                       capsys, bad):
    layers.mkdir()
    (layers / "core_v4.md").write_text("old", encoding="utf-8")
    monkeypatch.setattr(al, "generate_core", bad)
    with pytest.raises(SystemExit) as e:
        al.main()
    assert e.value.code == 1
    assert (layers / "anchors_v4.md").exists() and (layers / "predictions_v4.md").exists()
    assert (layers / "core_v4.md").read_text(encoding="utf-8") == "old"
    out = capsys.readouterr().out
    assert "1 of 3 layer(s) not written: CORE" in out and "core_v4.md is from an earlier run" in out


def test_all_layers_written_exits_normally(layers, capsys):
    al.main()
    assert len(list(layers.glob("*_v4.md"))) == 3 and "not written" not in capsys.readouterr().out


def test_a_layer_with_no_facts_is_not_a_failure(layers, monkeypatch, capsys):
    """Thin corpora may have no prediction facts; the author says so and goes on."""
    monkeypatch.setattr(al, "generate_predictions", lambda conn, use_citations: None)
    al.main()
    assert len(list(layers.glob("*_v4.md"))) == 2


class _Client:
    def __init__(self, stops):
        self.stops, self.messages = list(stops), self

    def create(self, **kw):
        return NS(content=[NS(type="text", text=GOOD, citations=None)], stop_reason=self.stops.pop(0),
                  usage=NS(input_tokens=1, output_tokens=1))


def test_a_reply_cut_off_at_the_limit_is_never_stored(monkeypatch):
    monkeypatch.setattr(ac, "get_anthropic_client", lambda *a, **k: _Client(["max_tokens"] * 3))
    with pytest.raises(al.LayerNotWritten):
        al.generate_layer("CORE", "prompt")
    # the citations call hands over to the plain one, which has the last word
    assert al.generate_layer_with_citations("CORE", "p", [{"type": "text", "text": "f"}],
                                            {0: "f1"}) == (None, None)
    assert al.generate_layer_with_citations_multi_doc(
        "CORE", "p", [("t", [{"type": "text", "text": "f"}], {0: "f1"})]) == (None, None)


def test_a_complete_reply_is_returned(monkeypatch):
    monkeypatch.setattr(ac, "get_anthropic_client", lambda *a, **k: _Client(["end_turn"]))
    assert al.generate_layer("CORE", "prompt") == GOOD
