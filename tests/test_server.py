"""Tests drive the server through the real fastmcp Client (no stubs)."""
import asyncio
import sys
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from fastmcp.exceptions import ToolError

import server

SERVER_PY = str(Path(__file__).resolve().parent.parent / "server.py")


def run(coro):
    return asyncio.run(coro)


async def call(tool, args=None):
    async with Client(server.mcp) as c:  # real client, in-process transport
        return (await c.call_tool(tool, args or {})).data


def listed(args=None):
    """The contacts of a list_contacts call (the new response is {"contacts": [...], "total": N})."""
    return run(call("list_contacts", args))["contacts"]


def handles(contacts):
    return [c["linkedin_url"].rsplit("/", 1)[1] for c in contacts]


def test_lists_all_tools():
    async def go():
        async with Client(server.mcp) as c:
            return {t.name for t in await c.list_tools()}

    assert run(go()) == {"add_contact", "update_contact", "list_contacts", "delete_contact", "mark_sent", "mark_replied", "contacts_due_today", "save_fact", "get_contact", "delete_fact",
        "get_my_profile", "save_draft", "update_draft", "list_drafts",
        "read_page", "map_site"}


def test_add_then_list():
    added = run(call("add_contact", {"linkedin_url": "linkedin.com/in/jane-example", "name": "Jane Example", "company": "Example Corp"}))
    assert added["status"] == "added"
    assert added["contact"]["linkedin_url"] == "https://www.linkedin.com/in/jane-example"
    contacts = listed()
    assert [(c["name"], c["company"]) for c in contacts] == [("Jane Example", "Example Corp")]
    assert contacts[0]["created_at"]


def test_duplicate_variants_are_one_contact():
    variants = [
        "linkedin.com/in/jane-example",
        "https://www.linkedin.com/in/jane-example/",
        "https://www.linkedin.com/in/jane-example/?utm_source=share",
    ]
    statuses = [run(call("add_contact", {"linkedin_url": v, "name": "Jane"}))["status"] for v in variants]
    assert statuses == ["added", "already_exists", "already_exists"]
    assert len(listed()) == 1


def test_rejects_non_profile_url():
    res = run(call("add_contact", {"linkedin_url": "https://example.com/nope", "name": "Nobody"}))
    assert res["status"] == "error"
    assert listed() == []


def test_delete_existing_contact():
    run(call("add_contact", {"linkedin_url": "linkedin.com/in/jane-example", "name": "Jane"}))
    # A differently-written URL for the same profile must still match.
    res = run(call("delete_contact", {"linkedin_url": "https://www.linkedin.com/in/jane-example/?utm_source=share"}))
    assert res["status"] == "deleted"
    assert listed() == []


def test_delete_missing_contact():
    run(call("add_contact", {"linkedin_url": "linkedin.com/in/keepme", "name": "Keep Me"}))
    res = run(call("delete_contact", {"linkedin_url": "linkedin.com/in/someone-else"}))
    assert res["status"] == "not_found"
    assert len(listed()) == 1  # nothing else was touched


def test_list_empty_database():
    assert listed() == []


def test_list_contacts_status_filter():
    for h in ("a", "b", "c"):
        run(call("add_contact", {"linkedin_url": f"linkedin.com/in/{h}", "name": h.upper()}))
    run(call("mark_sent", {"linkedin_url": "linkedin.com/in/b", "message_number": 1}))
    assert handles(listed({"status": "new"})) == ["a", "c"]
    assert handles(listed({"status": "contacted"})) == ["b"]
    assert listed({"status": "replied"}) == []
    assert handles(listed()) == ["a", "b", "c"]  # no filter: everyone


def test_list_contacts_total_counts_every_match_before_the_limit():
    for i in range(25):
        run(call("add_contact", {"linkedin_url": f"linkedin.com/in/p{i:02d}", "name": f"Person {i}"}))
    for i in range(5):  # p00..p04 get contacted, so 20 stay "new"
        run(call("mark_sent", {"linkedin_url": f"linkedin.com/in/p{i:02d}", "message_number": 1}))

    default = run(call("list_contacts"))
    assert set(default) == {"contacts", "total"}
    assert len(default["contacts"]) == 20 and default["total"] == 25  # default limit 20, total is all 25

    three = run(call("list_contacts", {"limit": 3}))
    assert handles(three["contacts"]) == ["p00", "p01", "p02"] and three["total"] == 25  # oldest first

    everyone = run(call("list_contacts", {"limit": 100}))
    assert len(everyone["contacts"]) == 25 and everyone["total"] == 25  # nothing cut off

    new = run(call("list_contacts", {"status": "new", "limit": 2}))  # filter and limit together
    assert handles(new["contacts"]) == ["p05", "p06"] and new["total"] == 20  # total respects the filter

    assert run(call("list_contacts", {"status": "replied"})) == {"contacts": [], "total": 0}


def test_list_contacts_rejects_bad_arguments():
    with pytest.raises(ToolError, match="status must be one of"):
        listed({"status": "nwe"})
    with pytest.raises(ToolError, match="limit must be at least 1"):
        listed({"limit": 0})


def test_stdio_server_honours_outreach_db(tmp_path):
    """Spawn server.py as a real subprocess (as an MCP host would) and check OUTREACH_DB."""
    db_file = tmp_path / "stdio.db"

    async def go():
        transport = StdioTransport(command=sys.executable, args=[SERVER_PY], env={"OUTREACH_DB": str(db_file)})
        async with Client(transport) as c:
            await c.call_tool("add_contact", {"linkedin_url": "linkedin.com/in/stdio-user", "name": "Stdio User"})
            return (await c.call_tool("list_contacts", {})).data["contacts"]

    contacts = run(go())
    assert [c["linkedin_url"] for c in contacts] == ["https://www.linkedin.com/in/stdio-user"]
    assert db_file.exists()


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_add_contact_refuses_blank_name(blank):
    res = run(call("add_contact", {"linkedin_url": "linkedin.com/in/john-sample", "name": blank}))
    assert res["status"] == "error"
    assert "name" in res["message"]
    assert listed() == []  # nothing saved


def test_add_contact_requires_a_name_argument():
    with pytest.raises(ToolError):
        run(call("add_contact", {"linkedin_url": "linkedin.com/in/john-sample"}))
    assert listed() == []
