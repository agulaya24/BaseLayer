"""`baselayer import` on the exports the README names. A Claude export could not be imported: the
.json was refused as "not a valid ZIP" and the .zip was read as a ChatGPT one, both with "0 new
conversations" and exit 0. A ChatGPT zip read only one file, which could be the list of shared
links. Synthetic exports, no API calls.
"""
import json
import types
import zipfile

import pytest

import baselayer.config as cfg
import baselayer.import_conversations as ic
from baselayer import cli
from tests.test_new_user_messages import _init, root  # noqa: F401  (root is a fixture)

CLAUDE = [{"uuid": "c-1", "name": "Planning", "created_at": "2026-01-01T00:00:00Z",
           "updated_at": "2026-01-01T00:00:00Z", "chat_messages": [
               {"uuid": "m1", "sender": "human", "text": "I write the plan first.",
                "created_at": "2026-01-01T00:00:00Z"},
               {"uuid": "m2", "sender": "assistant", "text": "Understood.",
                "created_at": "2026-01-01T00:00:01Z"}]}]


def _gpt(cid):
    return {"conversation_id": cid, "title": "t", "create_time": 1, "update_time": 2, "mapping": {
        "r": {"id": "r", "message": None, "parent": None, "children": ["a"]},
        "a": {"id": "a", "parent": "r", "children": [], "message": {
            "id": "a", "author": {"role": "user"}, "create_time": 1, "metadata": {},
            "content": {"content_type": "text", "parts": ["I keep a dated backup."]}}}}}


@pytest.fixture
def imp(root, monkeypatch):
    _init()
    monkeypatch.setattr(ic, "get_db_connection", cfg.get_db)

    def run(name, files, source=None):
        p = root / name
        if name.endswith(".zip"):
            with zipfile.ZipFile(p, "w") as z:
                for n, data in files.items():
                    z.writestr(n, json.dumps(data))
        else:
            p.write_text(json.dumps(files), encoding="utf-8")
        cli.cmd_import(types.SimpleNamespace(file=str(p), source=source))
        with cfg.get_db() as c:
            return sorted((r[0], r[1]) for r in c.execute("SELECT id, source FROM conversations"))
    return run


@pytest.mark.parametrize("name, files", [
    ("claude-export.json", CLAUDE),
    ("export.json", CLAUDE),
    ("data-2026-01-01-batch-0000.zip", {"conversations.json": CLAUDE, "users.json": []})])
def test_a_claude_export_is_imported_as_one(imp, name, files):
    got = imp(name, files)
    assert len(got) == 1 and got[0][1] == "claude_web"


@pytest.mark.parametrize("files, ids", [
    ({"shared_conversations.json": [{"id": "x"}], "conversations.json": [_gpt("g1")]}, ["g1"]),
    ({"conversations-000.json": [_gpt("g1")], "conversations-001.json": [_gpt("g2")]},
     ["g1", "g2"])])
def test_a_chatgpt_zip_is_read_whole_and_not_from_the_shared_links(imp, files, ids):
    assert imp("export.zip", files) == [(i, "chatgpt") for i in ids]


@pytest.mark.parametrize("name, files, source", [
    ("photos.zip", {"list.json": []}, None),                    # no conversations in it
    ("export.zip", {"conversations.json": CLAUDE}, "chatgpt"),  # named as the other service
    ("claude.json", {"a": 1}, "claude_web")])
def test_a_file_that_cannot_be_imported_is_an_error(imp, capsys, name, files, source):
    with pytest.raises(SystemExit) as e:
        imp(name, files, source)
    assert e.value.code == 1 and "Nothing was imported" in capsys.readouterr().out
