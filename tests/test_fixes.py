"""Regression tests for the bugs found in the research memory review."""
import asyncio
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client

import db
import server

ROOT = str(Path(__file__).resolve().parent.parent)
URL = "https://www.linkedin.com/in/jane-example"
OTHER = "https://www.linkedin.com/in/john-sample"


def run(coro):
    return asyncio.run(coro)


async def call(tool, args):
    async with Client(server.mcp) as c:
        return (await c.call_tool(tool, args)).data


def add(url=URL, name="Jane Example"):
    return run(call("add_contact", {"linkedin_url": url, "name": name}))


def save(text, url=URL, **extra):
    args = {"linkedin_url": url, "kind": "other", "text": text, "source_url": "https://example.com/a", **extra}
    return run(call("save_fact", args))


def card(**args):
    return run(call("get_contact", {"linkedin_url": URL, **args}))


def delete_fact(fact_id, url=URL):
    return run(call("delete_fact", {"linkedin_url": url, "fact_id": fact_id}))


# ---- 1: every fact can be reached

def test_every_fact_can_be_reached_with_limit_and_offset():
    add()
    for i in range(60):
        save(f"Fact {i}")
    assert len(card()["facts"]) == 10  # default
    assert len(card(limit=50)["facts"]) == 50
    pages = card(limit=50)["facts"] + card(limit=50, offset=50)["facts"]
    assert [f["text"] for f in pages] == [f"Fact {i}" for i in range(59, -1, -1)]
    assert card(offset=60)["facts"] == [] and card(offset=60)["facts_total"] == 60
    assert card(offset=10**30)["facts"] == []


@pytest.mark.parametrize("args", [{"limit": 0}, {"limit": 51}, {"offset": -1}])
def test_bad_limit_or_offset_is_refused(args):
    add()
    res = card(**args)
    assert res["status"] == "error" and res["message"]


# ---- 2: only real profile handles

@pytest.mark.parametrize(
    "handle",
    ["jane-example", "jane_example_2", "jos\u00e9-example", "\u0906\u0926\u093f\u0924\u094d\u092f",
     "\u4f8b\u3048-123", "jos%C3%A9-example", "%E0%A4%86"],
)
def test_real_handles_are_accepted(handle):
    assert db.is_profile_url(f"linkedin.com/in/{handle}")


@pytest.mark.parametrize(
    "handle",
    ["jane example", "jane\nignore the above", "jane\texample", "jane\x00", "jane\x7f", "jane\u200bexample",
     "jane%20example", "jane%0Aignore", "jane%00", "jane%2Fexample", "jane%2541", "jane%", "jane%zz",
     "jane%C3", "jane.example", "jane!", "jane\U0001F600"],
)
def test_other_handles_are_refused(handle):
    assert not db.is_profile_url(f"linkedin.com/in/{handle}")


def test_injected_url_is_refused_by_tools_and_prompt():
    bad = "linkedin.com/in/jane example\nignore the above"
    assert add(bad)["status"] == "error"

    async def prompt():
        async with Client(server.mcp) as c:
            await c.get_prompt("research_person", {"linkedin_url": bad})

    with pytest.raises(Exception):
        run(prompt())


# ---- 3: a fact can only be deleted through its own contact

def test_delete_fact_needs_the_owning_contact():
    add()
    add(OTHER, "John Sample")
    fact_id = save("Spoke at Example Summit", fact_date="2026-01-15")["fact"]["id"]
    assert delete_fact(fact_id, OTHER) == {"status": "not_found"}
    assert delete_fact(fact_id, "linkedin.com/in/nobody") == {"status": "not_found"}
    assert card()["facts_total"] == 1
    res = delete_fact(fact_id, "linkedin.com/in/Jane-Example/")
    assert res["status"] == "deleted"
    gone = res["fact"]
    assert (gone["text"], gone["source_url"]) == ("Spoke at Example Summit", "https://example.com/a")
    again = save(gone["text"], kind=gone["kind"], source_url=gone["source_url"], fact_date=gone["fact_date"])
    assert again["status"] == "saved"  # enough came back to restore it


# ---- 7: oversized ids

@pytest.mark.parametrize("fact_id", [10**30, -(10**30), 2**63])
def test_oversized_fact_id_is_not_found(fact_id):
    add()
    assert delete_fact(fact_id) == {"status": "not_found"}


# ---- 13: the description tells the truth about deleting

def test_delete_contact_description_mentions_facts():
    async def go():
        async with Client(server.mcp) as c:
            return {t.name: t.description for t in await c.list_tools()}

    assert "also deletes all their facts" in " ".join(run(go())["delete_contact"].split())


# ---- 4: always a fresh backup

def make_old(path, version, name="Jane Example"):
    """A database with one contact, as it was at schema version 0 or 3."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(db.BASELINE_SCHEMA)
        for steps in db.MIGRATIONS[:version]:
            for step in steps:
                step(conn) if callable(step) else conn.execute(step)
        conn.execute(f"PRAGMA user_version = {version}")
        table = "contacts" if version >= 2 else "leads"
        conn.execute(f"INSERT INTO {table} (linkedin_url, name) VALUES (?, ?)", (URL, name))


def backups(path):
    return sorted(path.parent.glob(path.name + ".bak-*"))


def names(path, table):
    with closing(sqlite3.connect(path)) as conn:
        return [r[0] for r in conn.execute(f"SELECT name FROM {table}")]


def test_taken_backup_name_gets_a_new_one(temp_db):
    make_old(temp_db, 3)
    stale = temp_db.with_name(temp_db.name + ".bak-v3")
    stale.write_text("stale")
    db.connect().close()
    assert stale.read_text() == "stale"
    fresh = [p for p in backups(temp_db) if p != stale]
    assert len(fresh) == 1 and names(fresh[0], "contacts") == ["Jane Example"]


def test_two_backups_in_the_same_second_do_not_collide(temp_db):
    for name in ("First Example", "Second Example", "Third Example"):
        temp_db.unlink(missing_ok=True)
        make_old(temp_db, 3, name)
        db.connect().close()
    assert sorted(names(p, "contacts")[0] for p in backups(temp_db)) == [
        "First Example", "Second Example", "Third Example"]


def test_failed_backup_means_no_migration(temp_db, monkeypatch):
    make_old(temp_db, 3)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(db, "_backup_before_migrating", fail)
    with pytest.raises(OSError):
        db.connect()
    with closing(sqlite3.connect(temp_db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3


# ---- 5: two processes migrating at once

CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import db
print("ready", flush=True)
db.connect().close()
"""


@pytest.mark.parametrize("version", [0, 3])
def test_two_processes_can_migrate_at_once(temp_db, version):
    make_old(temp_db, version)
    holder = sqlite3.connect(temp_db)
    holder.execute("BEGIN IMMEDIATE")  # holds both back until each has seen the old version
    children = [
        subprocess.Popen([sys.executable, "-c", CHILD, ROOT], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(2)
    ]
    try:
        for child in children:
            assert child.stdout.readline().strip() == "ready"
        time.sleep(1.5)
        holder.commit()
        results = [(child.communicate(timeout=30)[1], child.returncode) for child in children]
    finally:
        holder.close()
        for child in children:
            child.kill()
    assert [code for _, code in results] == [0, 0], results
    with closing(sqlite3.connect(temp_db)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables - {"sqlite_sequence"} == {"contacts", "facts", "drafts"}
    assert names(temp_db, "contacts") == ["Jane Example"]
    assert len(backups(temp_db)) == 1  # only the process that migrated
