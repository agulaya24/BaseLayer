"""`baselayer review` hides facts and flags them. No model and no API calls.

- `f` (flag) crashed the session unless a fact had been hidden first (`time` was imported only in
  the `d` branch).
- A hidden fact kept its vector, so a restated fact was dropped as its duplicate, and nothing said
  the layers were out of date; `forget` does both.
- MCP trace_claim still showed the text of a fact hidden in review.
"""
import types

import pytest

import baselayer.config as cfg
from baselayer import cli, mcp_server
from tests.test_new_user_messages import _init, root  # noqa: F401  (root is a fixture)


@pytest.fixture
def corpus(root, monkeypatch):
    _init()
    monkeypatch.setattr(cfg, "IDENTITY_LAYERS_DIR", root / "data" / "identity_layers")
    monkeypatch.setattr(mcp_server, "DATABASE_FILE", cfg.DATABASE_FILE)
    monkeypatch.setattr(mcp_server, "_log_call", lambda *a, **k: None)
    with cfg.get_db() as c:
        c.executemany("INSERT INTO memory_facts (id, fact_text, significance_score) VALUES (?,?,?)",
                      [("f1", "Keeps a dated backup.", 2.0), ("f2", "Asks for the decision.", 1.0)])
        c.execute("INSERT INTO layer_claim_provenance (layer_name, claim_id, fact_id) "
                  "VALUES ('ANCHORS', 'A1', 'f1')")
    return root


def _review(monkeypatch, *keys):
    it = iter(keys)

    def answer(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError
    monkeypatch.setattr("builtins.input", answer)
    cli.cmd_review(types.SimpleNamespace(tier=None, limit=None))


def test_flagging_a_fact_first_does_not_crash(corpus, monkeypatch, capsys):
    _review(monkeypatch, "f", "only at work")
    with cfg.get_db() as c:
        assert [tuple(r) for r in c.execute(
            "SELECT original_fact_id, annotation FROM user_corrections")] == [("f1", "only at work")]


def test_hiding_a_fact_removes_its_vector_and_marks_the_layers_stale(corpus, monkeypatch, capsys):
    layer = corpus / "data" / "identity_layers" / "anchors_v4.md"
    layer.write_text("x", encoding="utf-8")
    import os
    os.utime(layer, (1, 1))
    import baselayer.spec_staleness as ss
    monkeypatch.setattr(ss, "default_spec_files", lambda: [layer])
    gone = []
    monkeypatch.setattr(cli, "_delete_vectors", lambda ids: gone.extend(ids) or len(ids))
    _review(monkeypatch, "d", "q")
    assert gone == ["f1"]
    assert "your specification is now stale" in capsys.readouterr().out
    assert "Keeps a dated backup" not in mcp_server.trace_claim("A1")


def test_keeping_everything_touches_nothing(corpus, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_delete_vectors", lambda ids: pytest.fail("nothing was hidden"))
    _review(monkeypatch, "", "")
    assert not (corpus / "data" / "identity_layers" / "stale_after_forget.json").exists()
    assert "Keeps a dated backup" in mcp_server.trace_claim("A1")
