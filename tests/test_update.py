import asyncio
from datetime import date

import pytest
from fastmcp import Client

import db
import server

URL = "linkedin.com/in/john-sample"
D0 = date(2026, 1, 1)


def call(tool, args):
    async def go():
        async with Client(server.mcp) as c:
            return (await c.call_tool(tool, args)).data
    return asyncio.run(go())


def update(**kw):
    return call("update_contact", {"linkedin_url": URL, **kw})


def stored():
    return db.all_contacts()[0]


@pytest.fixture
def john():
    db.insert_contact(URL, "John S", "Acme")


def test_update_name_only_leaves_company(john):
    res = update(name="John Sample")
    assert res["status"] == "updated"
    assert (res["contact"]["name"], res["contact"]["company"]) == ("John Sample", "Acme")
    assert (stored()["name"], stored()["company"]) == ("John Sample", "Acme")


def test_update_company_only_leaves_name(john):
    res = update(company="Globex")
    assert res["status"] == "updated"
    assert (stored()["name"], stored()["company"]) == ("John S", "Globex")


def test_update_both_fields_and_trims_whitespace(john):
    update(name="  John Sample ", company=" Globex  ")
    assert (stored()["name"], stored()["company"]) == ("John Sample", "Globex")


def test_empty_company_clears_it(john):
    res = update(company="")
    assert res["status"] == "updated" and res["contact"]["company"] == ""
    assert (stored()["name"], stored()["company"]) == ("John S", "")


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_name_refused_with_the_same_message_as_add_contact(john, blank):
    res = update(name=blank, company="Changed")
    added = call("add_contact", {"linkedin_url": "linkedin.com/in/other", "name": blank})
    assert res["status"] == "error" and res == added  # identical status and message
    assert (stored()["name"], stored()["company"]) == ("John S", "Acme")  # nothing was changed, not even company


def test_neither_field_given_is_a_clear_error(john):
    res = update()
    assert res["status"] == "error" and "name or company" in res["message"]
    assert (stored()["name"], stored()["company"]) == ("John S", "Acme")


def test_same_values_return_unchanged(john):
    assert update(name="John S", company="Acme")["status"] == "unchanged"
    assert update(name="John S")["status"] == "unchanged"
    res = update(company="Acme")
    assert res["status"] == "unchanged" and res["contact"]["name"] == "John S"


def test_unknown_contact_is_not_found_and_nothing_changes(john):
    before = db.all_contacts()
    res = call("update_contact", {"linkedin_url": "linkedin.com/in/nobody", "name": "X"})
    assert res == {"status": "not_found"}
    assert db.all_contacts() == before


def test_non_profile_url_is_an_error(john):
    res = call("update_contact", {"linkedin_url": "https://example.com/x", "name": "X"})
    assert res["status"] == "error"


def test_url_variants_find_the_same_contact(john):
    res = call("update_contact", {"linkedin_url": "https://www.linkedin.com/in/JOHN-SAMPLE/?utm_source=share", "name": "John Sample"})
    assert res["status"] == "updated" and len(db.all_contacts()) == 1


def test_updating_a_contacted_person_keeps_follow_up_date_and_progress(john):
    db.mark_sent(URL, 1, today=D0)
    before = stored()
    assert (before["status"], before["messages_sent"], before["next_follow_up"]) == ("contacted", 1, "2026-01-06")
    res = update(name="John Sample", company="")
    assert res["status"] == "updated"
    after = stored()
    assert (after["name"], after["company"]) == ("John Sample", "")
    for field in ("status", "messages_sent", "next_follow_up", "id", "linkedin_url", "created_at"):
        assert after[field] == before[field], field
    assert [c["linkedin_url"] for c in db.due_contacts(today=date(2026, 1, 6))] == [after["linkedin_url"]]  # still due


def test_updating_replied_and_finished_contacts_keeps_their_status(john):
    db.mark_replied(URL)
    update(name="John Sample")
    assert (stored()["status"], stored()["next_follow_up"]) == ("replied", None)
    db.insert_contact("linkedin.com/in/done", "Done")
    for n in (1, 2, 3):
        db.mark_sent("linkedin.com/in/done", n, today=D0)
    call("update_contact", {"linkedin_url": "linkedin.com/in/done", "company": "Z"})
    done = db.all_contacts()[1]
    assert (done["status"], done["messages_sent"], done["company"]) == ("finished", 3, "Z")


def test_fixes_a_contact_saved_before_names_were_required():
    """The original bug: a contact saved with a blank name can now be corrected."""
    db.insert_contact(URL)  # db layer allows blank, as old data has
    assert stored()["name"] == ""
    assert call("add_contact", {"linkedin_url": URL, "name": "John"})["status"] == "already_exists"
    assert stored()["name"] == ""  # add_contact does not edit
    assert update(name="John")["status"] == "updated"
    assert stored()["name"] == "John"
