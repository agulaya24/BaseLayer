"""
A session that is re-imported with more turns while its extraction is running (a batch can be in
flight for hours) used to be marked fully extracted when the results were stored: the added turns
were never extracted unless the session grew again, and the run exited 0.

No API calls: fake clients only.
"""

import time

import pytest

from tests.test_failed_chunks import (  # noqa: F401  (env, benv are fixtures)
    ALL4, CONV, LLM, SENT, _batch_results, _log, _objects, _setup, _submit, benv, env)
from tests.test_turn_extraction import V


def _grow(env):
    """What turns.write_conversation does for a grown source: new rows, marked, imported now."""
    c = env.get_db()
    c.execute("INSERT INTO turns (turn_id, conversation_id, ordinal, speaker, voice_class, text, "
              "source, turn_contract_version) VALUES (?,?,?,?,?,?,?,?)",
              (f"{CONV}:8", CONV, 8, "subject", "own_typed", "Entry 9. " + (SENT + ". ") * 3,
               "chatgpt", V))
    c.execute("UPDATE import_state SET needs_extraction=1, imported_at=?, status='grown'",
              (time.time(),))
    c.commit()
    c.close()


NEW = "logs decisions Entry 9"


def test_turns_added_while_a_batch_is_in_flight_are_extracted_next(benv, monkeypatch):
    _submit(benv, monkeypatch)
    _grow(benv)
    benv.batches.results_for = _batch_results(benv)
    with pytest.raises(SystemExit) as ei:                    # says work is open, as for any gap
        benv.be.run_process()
    assert ei.value.code == 1
    assert _objects(benv) == ALL4
    assert _log(benv)[1] == [CONV]                           # selected again
    llm = LLM()
    monkeypatch.setattr(benv.ef, "call_llm", llm)
    benv.ef.run_extraction()
    assert set(_objects(benv)) == set(ALL4) | {NEW}
    assert any("Entry 9" in p for p in llm.prompts)
    assert _log(benv)[1] == []


def test_turns_added_during_a_sequential_run_are_extracted_next(env, monkeypatch):
    _setup(env, monkeypatch)
    base, state = LLM(), {"grown": False}

    def llm(prompt, **k):
        if not state["grown"]:
            state["grown"] = True
            _grow(env)
        return base(prompt, **k)
    monkeypatch.setattr(env.ef, "call_llm", llm)
    with pytest.raises(SystemExit):
        env.ef.run_extraction()
    env.ef.run_extraction()
    assert set(_objects(env)) == set(ALL4) | {NEW}


def test_an_unchanged_session_is_still_marked_extracted(benv, monkeypatch):
    _submit(benv, monkeypatch)
    benv.batches.results_for = _batch_results(benv)
    benv.be.run_process()
    assert _objects(benv) == ALL4 and _log(benv)[1] == []
