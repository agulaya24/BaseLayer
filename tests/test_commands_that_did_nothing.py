"""Commands that did nothing must not exit 0, crash with a traceback, or lose what was typed.
No model and no API calls.
"""
import types

import pytest

import baselayer.config as cfg
from baselayer import batch_extract, cli
from tests.test_new_user_messages import _init, root  # noqa: F401  (root is a fixture)


def test_search_before_embed_says_what_to_run(root, capsys):
    _init()
    with pytest.raises(SystemExit) as e:
        cli.cmd_search(types.SimpleNamespace(query="decisions"))
    assert e.value.code == 1 and "baselayer embed" in capsys.readouterr().out


@pytest.mark.parametrize("kw", [{"fact": "nope"}, {"conversation": "nope"}])
def test_forgetting_something_that_is_not_there_is_an_error(root, capsys, kw):
    _init()
    with pytest.raises(SystemExit) as e:
        cli.cmd_forget(types.SimpleNamespace(**{"all": False, "fact": None, "conversation": None,
                                                **kw}))
    assert e.value.code == 1 and "Nothing was hidden" in capsys.readouterr().out


def _client(status):
    def retrieve(batch_id):
        if status is None:
            raise RuntimeError("connection refused")
        return types.SimpleNamespace(processing_status=status)
    return types.SimpleNamespace(messages=types.SimpleNamespace(
        batches=types.SimpleNamespace(retrieve=retrieve)))


@pytest.mark.parametrize("state, status", [(None, "ended"), ({"batch_id": "b"}, None),
                                           ({"batch_id": "b"}, "in_progress")])
def test_processing_a_batch_that_cannot_be_processed_is_an_error(monkeypatch, state, status):
    """`batch-extract --process && baselayer author` went on to author over the old facts."""
    monkeypatch.setattr(batch_extract, "_load_batch_state", lambda: state)
    monkeypatch.setattr(batch_extract, "_get_anthropic_client", lambda: _client(status))
    with pytest.raises(SystemExit) as e:
        batch_extract.run_process()
    assert e.value.code == 1


@pytest.mark.parametrize("typed, saved", [([], 0), (["I plan first.", ""], 1)])
def test_leaving_the_journal_early_keeps_what_was_answered(root, monkeypatch, typed, saved):
    """Ctrl-C at the first question crashed; at a later one it only moved to the next."""
    _init()
    it = iter(typed)
    asked = []

    def answer(prompt=""):
        asked.append(1)
        try:
            return next(it)
        except StopIteration:
            raise KeyboardInterrupt
    monkeypatch.setattr("builtins.input", answer)
    cli.cmd_journal(types.SimpleNamespace())
    assert len(asked) == len(typed) + 1                     # the interrupt ended it
    with cfg.get_db() as c:
        assert c.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == saved
