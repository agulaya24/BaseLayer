"""What a new user is told at the start must be true: the privacy notice they consent to, and the
commands they are pointed at. No API calls.
"""
import json
import re
import types
from pathlib import Path

import pytest

import baselayer.config as cfg
from baselayer import cli

SRC = Path(cli.__file__).parent


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A new, empty data root for the CLI commands, whatever root this process was started with."""
    import baselayer.init_database as idb
    db = tmp_path / "data" / "database" / "memory.db"
    for mod in (cfg, idb):
        for name, value in (("PROJECT_ROOT", tmp_path), ("DATABASE_FILE", db),
                            ("DATABASE_DIR", db.parent), ("VECTORS_DIR", tmp_path / "data" / "vectors")):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, value)
    return tmp_path


def _init(**kw):
    cli.cmd_init(types.SimpleNamespace(**{"force": False, "accept_data_processing": True,
                                          "name": "Sam", "pronouns": "she/her", **kw}))


def test_the_consent_notice_does_not_promise_zero_retention(root, capsys):
    _init()
    notice = capsys.readouterr().out.split("Saved identity config")[0]
    assert "zero-retention by default" not in notice
    assert "limited time" in notice and "anthropic.com/legal/privacy" in notice


def test_import_points_only_at_commands_that_exist():
    text = (SRC / "import_conversations.py").read_text(encoding="utf-8")
    named = set(re.findall(r"print\(.*?baselayer ([a-z][a-z-]*)", text))
    known = set(re.findall(r'add_parser\(\s*"([a-z-]+)"',
                           (SRC / "cli.py").read_text(encoding="utf-8")))
    assert named and named <= known


def _saved(root):
    return json.loads((root / "data" / "entity_map.json").read_text(encoding="utf-8"))


def test_init_force_keeps_the_names_it_was_not_given(root, monkeypatch):
    """`init --force` says it deletes nothing. Without a terminal it replaced the saved names with
    none, and extraction then read the person as someone else."""
    _init()
    p = root / "data" / "entity_map.json"
    p.write_text(json.dumps(dict(_saved(root), _user_names=["Sam", "Sam Lee"], alias={"x": "y"})),
                 encoding="utf-8")

    def no_terminal(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", no_terminal)
    _init(force=True, name=None, pronouns=None)
    got = _saved(root)
    assert got["_user_names"] == ["Sam", "Sam Lee"] and got["_user_pronouns"] == "she/her"
    assert got["alias"] == {"x": "y"}
    _init(force=True, name="Kit", pronouns="he/him")          # given: replaced
    assert (_saved(root)["_user_names"], _saved(root)["_user_pronouns"]) == (["Kit"], "he/him")
