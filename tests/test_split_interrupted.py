"""
A chunk that stopped on max_tokens is re-chunked and its parts are called at once. A stop during
those calls (spend ceiling, Ctrl-C, kill) used to leave a `split` ledger row with no parts, which
every reader treats as settled: later runs exited 0 with no error and the chunk's text was never
extracted.

No API calls: fake clients only.
"""

import pytest

from tests.test_chunk_ledger import PartsLLM, _rows
from tests.test_failed_chunks import (  # noqa: F401  (env, benv are fixtures)
    ALL4, LLM, _batch_results, _objects, _setup, _submit, benv, env, _facts_for)


def _stop_inside_rechunk(env, monkeypatch, stop):
    _setup(env, monkeypatch)
    n = {"i": 0}

    def llm(prompt, schema=None, retries=None, max_tokens=None):
        n["i"] += 1
        if n["i"] == 1:
            return {"facts": _facts_for(prompt)}
        if n["i"] == 2:
            raise env.ef.ExtractionResponseError("max_tokens")
        raise stop
    monkeypatch.setattr(env.ef, "call_llm", llm)
    with pytest.raises(type(stop)):
        env.ef.run_extraction()


@pytest.mark.parametrize("which", ["ceiling", "interrupt"])
def test_stop_during_the_rechunk_calls_loses_nothing(env, monkeypatch, which):
    stop = (env.ef.SpendCeilingExceeded("ceiling") if which == "ceiling"
            else KeyboardInterrupt())
    _stop_inside_rechunk(env, monkeypatch, stop)
    rows = _rows(env)
    parents = {r["parent_id"] for r in rows}
    assert not [r for r in rows if r["status"] == "split" and r["block_id"] not in parents]
    monkeypatch.setattr(env.ef, "call_llm", PartsLLM())
    env.ef.run_extraction()                                  # exits normally
    assert _objects(env) == ALL4


def test_stop_while_storing_a_part_keeps_the_other_parts_open(env, monkeypatch):
    _setup(env, monkeypatch)
    real_store, stored = env.ef.ChunkRunner.store, []

    def store(self, w, *a, **k):
        if w.parent_id:
            stored.append(w.key)
            raise KeyboardInterrupt()
        return real_store(self, w, *a, **k)
    base, n = PartsLLM(), {"i": 0}

    def llm(prompt, **k):
        n["i"] += 1
        if n["i"] == 1:
            raise env.ef.ExtractionResponseError("max_tokens")
        return base(prompt, **k)
    monkeypatch.setattr(env.ef, "call_llm", llm)
    monkeypatch.setattr(env.ef.ChunkRunner, "store", store)
    with pytest.raises(KeyboardInterrupt):
        env.ef.run_extraction()
    assert stored
    monkeypatch.setattr(env.ef.ChunkRunner, "store", real_store)
    monkeypatch.setattr(env.ef, "call_llm", PartsLLM())
    env.ef.run_extraction()
    assert _objects(env) == ALL4


def test_batch_stop_during_the_rechunk_calls_is_recovered_by_resume(benv, monkeypatch):
    _submit(benv, monkeypatch)
    good = _batch_results(benv)

    def results(_ids):
        out = good(_ids)
        out[1].result.message.stop_reason = "max_tokens"
        return out
    benv.batches.results_for = results

    def refuse(*a, **k):
        raise benv.ef.SpendCeilingExceeded("ceiling")
    monkeypatch.setattr(benv.ef, "call_llm", refuse)
    with pytest.raises(SystemExit):
        benv.be.run_process()
    monkeypatch.setattr(benv.ef, "call_llm", PartsLLM())
    benv.be.run_process(resume=True)                         # what the message tells you to run
    assert _objects(benv) == ALL4


def test_a_split_row_already_left_without_parts_is_reopened(env, monkeypatch):
    """A corpus an earlier version stopped in the middle: the next run finds the chunk."""
    _setup(env, monkeypatch)
    monkeypatch.setattr(env.ef, "call_llm", LLM(fail={2}))
    with pytest.raises(SystemExit):
        env.ef.run_extraction()
    c = env.get_db()
    c.execute("UPDATE extraction_chunks SET status = 'split' WHERE status = 'failed'")
    c.commit()
    c.close()
    assert _objects(env) != ALL4
    llm = LLM()
    monkeypatch.setattr(env.ef, "call_llm", llm)
    env.ef.run_extraction()
    assert len(llm.prompts) == 1 and _objects(env) == ALL4
