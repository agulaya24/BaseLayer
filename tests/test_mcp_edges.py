"""MCP arguments and rows at the edge: limit -1 returned every fact, limit 0 the whole call log,
and one conversation with no source broke get_stats and `baselayer stats`."""
import pytest

import baselayer.config as cfg
from baselayer import cli, mcp_server
from tests.test_new_user_messages import _init, root  # noqa: F401  (root is a fixture)


@pytest.fixture
def db(root, monkeypatch):
    _init()
    monkeypatch.setattr(mcp_server, "DATABASE_FILE", cfg.DATABASE_FILE)
    monkeypatch.setattr(mcp_server, "_log_call", lambda *a, **k: None)
    with cfg.get_db() as c:
        c.executemany("INSERT INTO memory_facts (id, fact_text) VALUES (?, ?)",
                      [(f"f{i}", f"Keeps backup number {i}.") for i in range(9)])
        c.execute("INSERT INTO conversations (id, title, source) VALUES ('c1', 't', NULL)")


@pytest.mark.parametrize("limit", [-1, 0])
def test_a_limit_below_one_does_not_mean_everything(db, limit):
    assert mcp_server.search_facts("backup", limit=limit).count("Keeps backup number") == 1


def test_stats_survive_a_conversation_with_no_source(db, capsys):
    assert "unknown" in mcp_server.get_stats()
    cli.cmd_stats(None)
    assert "unknown" in capsys.readouterr().out
