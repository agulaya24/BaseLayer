"""`baselayer run` over conversations whose extraction failed (an outage, a bad key half way).

They were logged as errored, the run went on to author and printed "Your specification is ready",
and no command could retry them: a plain rerun skips them, and `baselayer extract` rejected the
--retry-errors flag its own message named. No API calls.
"""
import sys
import types

import pytest

import baselayer.author_layers as al
import baselayer.config as cfg
from baselayer import cli
from tests.test_turn_extraction import env  # noqa: F401  (a temp corpus)


@pytest.fixture
def run(env, monkeypatch, tmp_path):
    f = tmp_path / "notes.md"
    f.write_text("x", encoding="utf-8")
    calls = []

    def extract(args):
        calls.append("extract")
        c = env.get_db()
        c.executemany("INSERT INTO extraction_log (conversation_id, facts_extracted, processed_at) "
                      "VALUES (?, ?, 1)", [("ok", 4), ("bad", -1)])
        c.commit()
        c.close()
    monkeypatch.setattr(cli, "_check_api_key", lambda: None)
    monkeypatch.setattr(cfg, "database_initialized", lambda: True)
    monkeypatch.setattr(cfg, "DATABASE_FILE", env.db)
    monkeypatch.setattr(cli, "cmd_import", lambda a: None)
    monkeypatch.setattr(cli, "cmd_estimate", lambda a: None)
    monkeypatch.setattr(cli, "cmd_extract", extract)
    monkeypatch.setattr(cli, "cmd_author", lambda a: calls.append("author"))
    monkeypatch.setattr(cli, "_run_traceability", lambda: None)
    monkeypatch.setattr(cli, "_conversation_counts", lambda db: (2, 1))
    monkeypatch.setattr(al, "COVERAGE_GAPS_ACCEPTED", False)
    return lambda **kw: (cli.cmd_run(types.SimpleNamespace(
        file=str(f), yes=True, document_mode=False, limit=None, accept_gaps=kw.get("accept", False))),
        calls)


def test_run_does_not_author_over_a_failed_conversation(run, capsys):
    with pytest.raises(SystemExit) as e:
        run()
    out = capsys.readouterr().out
    assert e.value.code == 1 and "1 conversation(s) could not be extracted" in out
    assert "--retry-errors" in out and "Done!" not in out


def test_the_gap_can_be_accepted(run, capsys):
    _none, calls = run(accept=True)
    assert calls == ["extract", "author"]


def test_the_flag_the_message_names_exists(monkeypatch):
    import baselayer.extract_facts as ef
    seen = []
    monkeypatch.setattr(ef, "main", lambda: seen.append(list(sys.argv)))
    monkeypatch.setattr(cli, "_check_api_key", lambda: None)
    monkeypatch.setattr(sys, "argv", ["baselayer", "extract", "--retry-errors"])
    cli.main()
    assert seen and "--retry-errors" in seen[0]
