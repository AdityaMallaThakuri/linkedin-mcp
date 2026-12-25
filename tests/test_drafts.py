"""Personal writing: me.md, drafts and the draft_message prompt."""
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

import db
import me
import server

URL = "https://www.linkedin.com/in/jane-example"
OTHER = "https://www.linkedin.com/in/john-sample"
SOURCE = "https://example.com/about"
EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def run(coro):
    return asyncio.run(coro)


async def call(tool, args):
    async with Client(server.mcp) as c:
        return (await c.call_tool(tool, args)).data


def add(url=URL, name="Jane Example"):
    run(call("add_contact", {"linkedin_url": url, "name": name}))


def add_fact(text="Leads design", url=URL):
    args = {"linkedin_url": url, "kind": "role", "text": text, "source_url": SOURCE}
    return run(call("save_fact", args))["fact"]["id"]


def save(number=1, text="Hi Jane", url=URL, **extra):
    return run(call("save_draft", {"linkedin_url": url, "message_number": number, "text": text, **extra}))


def update(number=1, **changes):
    return run(call("update_draft", {"linkedin_url": URL, "message_number": number, **changes}))


def drafts(status=None):
    return run(call("list_drafts", {"status": status} if status else {}))["drafts"]


def sent(number):
    return run(call("mark_sent", {"linkedin_url": URL, "message_number": number}))


def profile():
    return run(call("get_my_profile", {}))


# ---- me.md

def test_profile_is_created_next_to_the_database_and_reported_unfilled(temp_db):
    first = profile()
    assert first["status"] == "unfilled"
    assert Path(first["path"]) == temp_db.with_name("me.md") and Path(first["path"]).exists()
    assert first["unfilled_sections"] == list(me.REQUIRED)
    assert "just created" in first["message"] and first["path"] in first["message"]
    again = profile()
    assert again["status"] == "unfilled" and "just created" not in again["message"]


def test_partly_filled_profile_names_what_is_left_and_is_not_overwritten(temp_db):
    profile()
    target = temp_db.with_name("me.md")
    text = target.read_text(encoding="utf-8").replace("## My goal\n", "## My goal\nFind clients.\n")
    target.write_text(text, encoding="utf-8")
    res = profile()
    assert res["status"] == "unfilled" and "My goal" not in res["unfilled_sections"]
    assert "Message 2" in res["unfilled_sections"]
    assert target.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("name", ["job-seeker", "student", "freelancer"])
def test_each_example_is_a_filled_profile(temp_db, name):
    text = (EXAMPLES / f"{name}.md").read_text(encoding="utf-8")
    temp_db.with_name("me.md").write_text(text, encoding="utf-8-sig")  # as Notepad might save it
    res = profile()
    assert res["status"] == "ready" and res["content"] == text


def test_own_subheadings_and_a_missing_section():
    text = (EXAMPLES / "student.md").read_text(encoding="utf-8")
    assert me.unfilled_sections(text.replace("## Who I am\n", "## Who I am\n### Details\n")) == []
    assert me.unfilled_sections(text.split("### Message 3")[0]) == ["Message 3"]


def test_unreadable_profile_is_an_error_not_a_crash(temp_db):
    temp_db.with_name("me.md").write_bytes(b"\xff\xfe\x00bad")
    assert profile()["status"] == "error"


# ---- the checker

def filled(*message_blocks):
    """A profile whose four sections are filled, followed by the given message rules."""
    top = "".join(f"## {name}\nSomething true.\n\n" for name in me.SECTIONS[:4])
    return top + "## Message rules\n" + "\n".join(message_blocks) + "\n"


@pytest.mark.parametrize(
    "label",
    ["### Message {n}", "Message {n}:", "**Message {n}**", "- Message {n}:", "**Message {n}:**",
     "- **Message {n}**:", "## message {n}", "MESSAGE {n}:", "* message {n}:", "Message {n}"],
)
@pytest.mark.parametrize("inline", [False, True])
def test_message_labels_in_many_styles(label, inline):
    blocks = []
    for n in (1, 2, 3):
        line = label.format(n=n)
        if inline and not line.startswith("#") and line != f"Message {n}":
            blocks.append(f"{line} Keep it short.")  # the rule on the same line
        else:
            blocks.append(f"{line}\nKeep it short.")
    assert me.unfilled_sections(filled(*blocks)) == []


@pytest.mark.parametrize("label", ["### Message {n}", "Message {n}:", "**Message {n}**", "- Message {n}:"])
def test_a_label_with_nothing_under_it_is_empty(label):
    blocks = [label.format(n=1) + "\nKeep it short.", label.format(n=2), label.format(n=3) + "\n-  ..."]
    assert me.unfilled_sections(filled(*blocks)) == ["Message 2", "Message 3"]


def test_a_sentence_about_a_message_is_not_a_label():
    text = filled("Message 1 should be short.", "Message 10: no", "Message 2: short", "Message 3: short")
    assert me.unfilled_sections(text) == ["Message 1"]


def test_template_wording_without_its_arrows_still_counts_as_empty():
    bare = me.TEMPLATE.replace("<!-- ", "").replace(" -->", "")
    assert me.unfilled_sections(bare) == list(me.REQUIRED)
    one_arrow = me.TEMPLATE.replace("<!-- Your name", "Your name")
    assert "Who I am" in me.unfilled_sections(one_arrow)


def test_template_wording_plus_real_text_is_filled():
    text = me.TEMPLATE.replace("<!-- ", "").replace(" -->", "")
    text = text.replace("## My goal\n", "## My goal\nFind clients.\n")
    assert "My goal" not in me.unfilled_sections(text)


def test_real_text_in_any_language_counts():
    text = filled("Message 1: छोटो", "Message 2: 短く", "Message 3: court")
    assert me.unfilled_sections(text) == []


def test_missing_sections_are_named_with_a_two_line_example(temp_db):
    text = (EXAMPLES / "student.md").read_text(encoding="utf-8")
    temp_db.with_name("me.md").write_text(text.split("### Message 2")[0], encoding="utf-8")
    res = profile()
    assert res["unfilled_sections"] == ["Message 2", "Message 3"]
    for name in ("Message 2", "Message 3"):
        assert len(me.EXAMPLES[name].splitlines()) == 2 and me.EXAMPLES[name] in res["message"]
    assert me.EXAMPLES["Message 1"] not in res["message"]


def test_the_examples_themselves_pass_the_checker():
    assert set(me.EXAMPLES) == set(me.REQUIRED)
    assert me.unfilled_sections("\n\n".join(me.EXAMPLES.values())) == []


# ---- drafts

def test_save_is_safe_to_repeat_and_never_overwrites():
    add()
    assert save()["status"] == "saved"
    assert save(text="  Hi Jane \n")["status"] == "already_saved"
    other = save(text="Something else")
    assert other["status"] == "already_exists" and other["draft"]["text"] == "Hi Jane"
    assert [(d["message_number"], d["status"], d["name"]) for d in drafts()] == [(1, "draft", "Jane Example")]


def test_one_draft_per_message_number():
    add()
    assert [save(n, f"Message {n}")["status"] for n in (1, 2, 3)] == ["saved"] * 3
    assert len(drafts()) == 3


def test_saved_and_updated_drafts_remind_about_the_source():
    add()
    assert "read the source" in save()["reminder"]
    assert "read the source" in update(text="Hello Jane")["reminder"]


def test_approval_does_not_survive_an_edit():
    add()
    save()
    assert update(status="approved")["draft"]["status"] == "approved"
    assert update(status="approved")["status"] == "unchanged"
    assert [d["text"] for d in drafts("approved")] == ["Hi Jane"] and drafts("draft") == []
    edited = update(text="Hello Jane")
    assert (edited["status"], edited["draft"]["status"]) == ("updated", "draft")


def test_mark_sent_marks_only_the_matching_draft():
    add()
    save(1, "One")
    save(2, "Two")
    assert sent(1)["status"] == "updated"
    assert [(d["message_number"], d["status"]) for d in drafts()] == [(1, "sent"), (2, "draft")]
    assert sent(1)["status"] == "already_recorded"
    assert update(1, text="Changed")["status"] == "already_sent"
    assert save(1, "One")["status"] == "already_sent"
    assert [d["text"] for d in drafts("sent")] == ["One"]


def test_refused_mark_sent_leaves_drafts_alone():
    add()
    save(2, "Two")
    assert sent(2)["status"] == "out_of_order"
    assert drafts()[0]["status"] == "draft"


def test_mark_sent_without_a_draft_still_works():
    add()
    assert sent(1)["status"] == "updated"
    assert save(1)["status"] == "already_sent" and drafts() == []


def test_no_new_writing_for_someone_who_replied():
    add()
    save()
    run(call("mark_replied", {"linkedin_url": URL}))
    assert save(2)["status"] == "closed"
    assert update(status="approved")["status"] == "closed"


def test_missing_contact_or_draft():
    assert save()["status"] == "not_found"
    add()
    assert update(text="x")["status"] == "not_found"


@pytest.mark.parametrize(
    "number,text", [(0, "Hi"), (4, "Hi"), (10**30, "Hi"), (1, "   "), (1, "x" * 8001)]
)
def test_bad_drafts_are_refused(number, text):
    add()
    assert save(number, text)["status"] == "error"
    assert drafts() == []


def test_bad_updates_are_refused():
    add()
    save()
    for changes in ({}, {"status": "sent"}, {"status": "ready"}, {"text": " "}):
        assert update(**changes)["status"] == "error", changes
    assert [(d["text"], d["status"]) for d in drafts()] == [("Hi Jane", "draft")]
    with pytest.raises(ToolError, match="status must be one of"):
        drafts("nwe")


def test_deleting_a_contact_deletes_their_drafts(temp_db):
    add()
    save()
    run(call("delete_contact", {"linkedin_url": URL}))
    with closing(sqlite3.connect(temp_db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 0


def test_upgrade_from_version_4_keeps_data_and_takes_a_backup(temp_db, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:4])
        db.insert_contact(URL, "Jane Example")
        db.insert_fact(URL, "role", "Leads design", SOURCE)
    assert save()["status"] == "saved"
    assert db.get_contact(URL, 10)[2] == 1  # the fact survived
    with closing(sqlite3.connect(temp_db.with_name(temp_db.name + ".bak-v4"))) as old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 4


# ---- the fact a draft uses

def test_list_drafts_shows_the_fact_and_its_source():
    add()
    fact_id = add_fact()
    res = save(fact_id=fact_id)
    assert res["status"] == "saved" and res["draft"]["fact_id"] == fact_id
    save(2, "No fact here")
    first, second = drafts()
    assert (first["fact_id"], first["fact_text"], first["fact_source_url"]) == (fact_id, "Leads design", SOURCE)
    assert (second["fact_id"], second["fact_text"], second["fact_source_url"]) == (None, None, None)


@pytest.mark.parametrize("which", ["someone else's", "missing", "zero", "oversized"])
def test_a_fact_from_elsewhere_is_a_clear_error(which):
    add()
    add(OTHER, "John Sample")
    bad = {"someone else's": add_fact(url=OTHER), "missing": 999, "zero": 0, "oversized": 10**30}[which]
    res = save(fact_id=bad)
    assert res["status"] == "error" and "not a saved fact of this contact" in res["message"]
    assert drafts() == []
    save()
    if which != "zero":  # for update_draft, 0 means "no fact"
        res = update(fact_id=bad, text="Changed")
        assert res["status"] == "error" and "not a saved fact of this contact" in res["message"]
        assert [(d["text"], d["fact_id"]) for d in drafts()] == [("Hi Jane", None)]


def test_update_links_keeps_and_clears_the_fact():
    add()
    first, second = add_fact(), add_fact("Spoke at Example Summit")
    save()
    assert update(fact_id=first)["draft"]["fact_id"] == first
    assert update(fact_id=first)["status"] == "unchanged"
    assert update(text="Hello Jane")["draft"]["fact_id"] == first  # left out: kept
    assert update(fact_id=second)["draft"]["fact_id"] == second
    assert update(fact_id=0)["draft"]["fact_id"] is None


def test_repeating_save_with_a_different_fact_does_not_claim_it_was_saved():
    add()
    first, other = add_fact(), add_fact("Spoke at Example Summit")
    assert save(fact_id=first)["status"] == "saved"
    assert save(fact_id=first)["status"] == "already_saved"
    assert save(fact_id=other)["status"] == "already_exists"


@pytest.mark.parametrize("already_sent", [False, True])
def test_deleting_the_fact_keeps_the_draft_and_clears_the_link(already_sent):
    add()
    fact_id = add_fact()
    save(fact_id=fact_id)
    if already_sent:
        sent(1)
    assert run(call("delete_fact", {"linkedin_url": URL, "fact_id": fact_id}))["status"] == "deleted"
    [draft] = drafts()
    assert (draft["text"], draft["status"]) == ("Hi Jane", "sent" if already_sent else "draft")
    assert (draft["fact_id"], draft["fact_text"], draft["fact_source_url"]) == (None, None, None)


def test_deleting_a_contact_with_linked_drafts_works():
    add()
    save(fact_id=add_fact())
    assert run(call("delete_contact", {"linkedin_url": URL}))["status"] == "deleted"
    assert drafts() == []


# ---- prompt

def test_draft_message_prompt():
    async def go():
        async with Client(server.mcp) as c:
            result = await c.get_prompt("draft_message", {"linkedin_url": "linkedin.com/in/jane-example/"})
            return result.messages[0].content.text

    text = " ".join(run(go()).split())
    for expected in (
        URL,
        "get_my_profile",
        "get_contact",
        "best connects to my offer in me.md, not simply the newest",
        "open the actual page, not a listing or search result",
        "author, date and main point",
        "Never open linkedin.com pages",
        "Invent nothing",
        "They do X, so our offer could help with Y.",
        "doesn't make sense, choose another fact",
        "If no fact connects, say so plainly",
        "a simple honest message that claims no link, or skipping this person",
        "wait for my choice before saving",
        "Never force a link",
        "strong",
        "medium",
        "weak",
        "one-line reason",
        "save_draft",
        "always pass that fact's id as fact_id",
        "the one fact you used and its source link",
        "remind me to read the source before I send it",
    ):
        assert expected in text


def test_save_draft_description_asks_for_a_fact_that_fits():
    async def go():
        async with Client(server.mcp) as c:
            return {t.name: t.description for t in await c.list_tools()}

    text = " ".join(run(go())["save_draft"].split())
    for expected in (
        "best connects to the user's offer in me.md, not the newest",
        "They do X, so our offer could help with Y.",
        "choose another fact",
        "simple honest message or skipping this person",
        "never force a link",
        "strong, medium or weak with a one-line reason",
    ):
        assert expected in text
