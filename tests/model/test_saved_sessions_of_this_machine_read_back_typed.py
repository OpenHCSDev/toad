"""Every session saved in this machine's Toad database reads back as a typed session with its identity, agent definition and directory intact, and reading changes nothing."""

import json
import re
from pathlib import Path
import sqlite3

import pytest
from python_introspect.nominal.field_codec import FieldCodec

from toad.client.db import Session


def test_saved_sessions_keep_identity_agent_definition_and_directory(tmp_path):
    original = Path.home() / ".local/state/toad/toad.client.db"
    if not original.exists():
        pytest.skip("this machine has no saved Toad sessions")
    # Read only; the comparison runs on a SQLite backup owned by this test.
    with (
        sqlite3.connect(f"file:{original}?mode=ro", uri=True) as source,
        sqlite3.connect(tmp_path / "copy.db") as copied,
    ):
        source.backup(copied)
        raw = copied.execute("SELECT * FROM sessions ORDER BY id").fetchall()
        typed = Session.read(copied.execute("SELECT * FROM sessions ORDER BY id"))
        assert len(raw) == len(typed)
        columns = [column[1] for column in copied.execute("PRAGMA table_info(sessions)")]
        for before, after in zip(raw, typed, strict=True):
            # The typed row written back as the table writes it (a session with no ACP id is
            # the declared NoAcpSessionId, stored as NULL), compared column by column.
            statement, values = after.insertion()
            written = dict(zip(re.search(r"\(([^)]*)\)\s*VALUES", statement).group(1).replace('"', "").split(", "), values))
            stored = dict(zip(columns, before))
            assert stored["id"] == after.id
            assert {name: stored[name] for name in written} == written
            saved = json.loads(before[9])["agent_data"]
            encoded = FieldCodec.encode(after.meta_json.agent_data)
            assert {key: encoded[key] for key in saved} == saved
            assert json.loads(before[9])["cwd"] == str(after.meta_json.cwd)
        assert copied.execute("SELECT * FROM sessions ORDER BY id").fetchall() == raw
