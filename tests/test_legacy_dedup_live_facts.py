"""The older extraction paths compared a new fact with facts already replaced: their vectors stay
in the store. A statement made again matched the old wording, was dropped as a duplicate, and the
wording it matched is hidden, so it was nowhere. The turn path already skipped them.

Real chromadb in tmp_path, a fake embedding model and a fake model reply, no API calls.
"""
import pytest

pytest.importorskip("chromadb")

import baselayer.extract_facts as ef  # noqa: E402
from tests.test_audn_superseded_guard import (  # noqa: E402,F401  (db and col are fixtures)
    _live, _Model, _row, _store_and_embed, col, db)

FACT = {"fact": "user likes tea", "category": "preference", "confidence": 0.9,
        "predicate": "prefers", "object_text": "tea", "qualifier": None}


def _noop_if_seen(text, similar):
    """What the model does: a duplicate only when shown the same fact."""
    same = any(s["fact_text"] == text for s in similar)
    return {"action": "NOOP" if same else "ADD", "reasoning": "x", "updated_fact": text}


@pytest.fixture
def replaced(db, col, monkeypatch):
    """`user likes tea` was replaced, and its replacement was itself replaced by another topic."""
    monkeypatch.delenv("BASELAYER_TURN_CONTRACT", raising=False)
    a = _store_and_embed(db, col, "user likes tea")
    _store_and_embed(db, col, "unrelated", "UPDATE", a)
    db.commit()
    return a


def test_sequential_a_restated_fact_is_kept(db, col, replaced, monkeypatch):
    monkeypatch.setattr(ef, "get_conversation_messages", lambda *a, **k: [
        {"role": "user", "text": "x" * 50}])
    monkeypatch.setattr(ef, "extract_facts_from_conversation", lambda *a, **k: [dict(FACT)])
    monkeypatch.setattr(ef, "make_audn_decision", _noop_if_seen)
    assert ef.process_conversation({"id": "c1", "title": "t", "source": "chatgpt"}, db, col,
                                   _Model()) == 1
    texts = [db.execute("SELECT fact_text FROM memory_facts WHERE id = ?", (i,)).fetchone()[0]
             for i in _live(db)]
    assert "user likes tea" in texts


def test_batch_a_restated_fact_is_kept(db, col, replaced, monkeypatch):
    import sqlite3
    from baselayer import batch_extract as be
    from tests.test_turn_batch_extract import _result
    db.row_factory = sqlite3.Row
    db.execute("INSERT INTO conversations (id, title, message_count, source) "
               "VALUES ('c1', 't', 10, 'chatgpt')")
    be._ensure_extraction_chunks_done_table(db)
    monkeypatch.setattr(be, "validate_structured_response", lambda *a, **k: [dict(
        FACT, subject="user", intent=None, temporal="current", raw_llm_confidence=0.9,
        fact_class=None, knowledge_tier="untiered")])
    monkeypatch.setattr(be, "make_audn_decision", _noop_if_seen)
    counts = {"facts": 0, "errors": 0, "noops": 0, "processed": 0}
    be._process_legacy_result(db, _result("c_0", [FACT]), "c_0",
                              {"parent_conv_id": "c1", "chunk_idx": 0, "source": "chatgpt"}, "b",
                              collection=col, embed_model=_Model(), corrections=[],
                              source_map={}, counts=counts)
    assert (counts["facts"], counts["noops"]) == (1, 0)


def test_a_contradiction_does_not_overwrite_an_earlier_replacement(db, replaced, monkeypatch):
    before = _row(db, replaced)[0]
    monkeypatch.setattr(ef, "get_conversation_messages", lambda *a, **k: [
        {"role": "user", "text": "x" * 50}])
    monkeypatch.setattr(ef, "extract_facts_from_conversation", lambda *a, **k: [dict(FACT)])
    monkeypatch.setattr(ef, "find_similar_facts", lambda *a, **k: [
        {"fact_id": replaced, "fact_text": "user likes tea", "similarity": 0.99}])
    monkeypatch.setattr(ef, "make_audn_decision", lambda t, s: {
        "action": "DELETE", "reasoning": "x", "updated_fact": t})
    ef.process_conversation({"id": "c1", "title": "t", "source": "chatgpt"}, db, None, None)
    assert _row(db, replaced)[0] == before
