import asyncio
from datetime import date, timedelta

from fastmcp import Client

import db
import server
import settings

URL = "linkedin.com/in/jane-example"
D0 = date(2026, 1, 1)


def add(url=URL):
    db.insert_contact(url)


def row(url=URL):
    handle = url.rsplit("/", 1)[1]
    return next(c for c in db.all_contacts() if c["linkedin_url"].endswith("/" + handle))


def handles(contacts):
    return [c["linkedin_url"].rsplit("/", 1)[1] for c in contacts]


# ---- the schedule: 5 days, 7 days, finished

def test_schedule_5_then_7_then_finished():
    add()
    out, c = db.mark_sent(URL, 1, today=D0)
    assert (out, c["status"], c["messages_sent"], c["next_follow_up"]) == ("updated", "contacted", 1, "2026-01-06")
    _, c = db.mark_sent(URL, 2, today=D0 + timedelta(days=5))
    assert (c["status"], c["messages_sent"], c["next_follow_up"]) == ("contacted", 2, "2026-01-13")
    _, c = db.mark_sent(URL, 3, today=D0 + timedelta(days=12))
    assert (c["status"], c["messages_sent"], c["next_follow_up"]) == ("finished", 3, None)


def test_schedule_numbers_come_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "FOLLOW_UP_DAYS", {1: 2, 2: 3})
    add()
    assert db.mark_sent(URL, 1, today=D0)[1]["next_follow_up"] == "2026-01-03"
    assert db.mark_sent(URL, 2, today=D0)[1]["next_follow_up"] == "2026-01-04"


# ---- mark_sent twice, and skipping

def test_calling_mark_sent_twice_counts_the_message_once():
    add()
    db.mark_sent(URL, 1, today=D0)
    before = row()
    out, c = db.mark_sent(URL, 1, today=D0 + timedelta(days=3))  # retry, even on a later day
    assert out == "already_recorded"
    assert c == before and row() == before  # count AND follow-up date unchanged
    assert row()["messages_sent"] == 1


def test_skipping_a_message_number_changes_nothing():
    add()
    db.mark_sent(URL, 1, today=D0)
    before = row()
    assert db.mark_sent(URL, 3, today=D0)[0] == "out_of_order"
    assert row() == before


def test_cannot_start_at_message_2():
    add()
    assert db.mark_sent(URL, 2, today=D0)[0] == "out_of_order"
    assert row()["messages_sent"] == 0


def test_check_order_not_found_already_recorded_closed_out_of_order():
    assert db.mark_sent("linkedin.com/in/nobody", 1) == ("not_found", None)
    add()
    for n in (1, 2, 3):
        db.mark_sent(URL, n, today=D0)
    assert db.mark_sent(URL, 3, today=D0)[0] == "already_recorded"  # retry of the last message, not "closed"
    assert db.mark_sent(URL, 4, today=D0)[0] == "closed"
    assert row()["messages_sent"] == 3
    add("linkedin.com/in/x")
    db.mark_replied("linkedin.com/in/x")
    assert db.mark_sent("linkedin.com/in/x", 1, today=D0)[0] == "closed"  # replied before any message: closed
    add("linkedin.com/in/y")
    db.mark_sent("linkedin.com/in/y", 1, today=D0)
    db.mark_replied("linkedin.com/in/y")
    assert db.mark_sent("linkedin.com/in/y", 3, today=D0)[0] == "closed"  # closed is checked before out_of_order


# ---- replies

def test_contacted_contact_becomes_replied_with_no_follow_up_date():
    add()
    db.mark_sent(URL, 1, today=D0)
    assert row()["next_follow_up"] == "2026-01-06"
    out, c = db.mark_replied(URL)
    assert (out, c["status"], c["next_follow_up"], c["messages_sent"]) == ("updated", "replied", None, 1)


def test_late_reply_after_follow_up_was_overdue_removes_it_from_due():
    add()
    db.mark_sent(URL, 1, today=D0)  # due Jan 6
    assert handles(db.due_contacts(today=date(2026, 1, 20))) == ["jane-example"]  # 2 weeks overdue
    db.mark_replied(URL)  # they replied late
    assert db.due_contacts(today=date(2026, 1, 20)) == []
    assert row()["next_follow_up"] is None


def test_late_reply_after_sequence_finished():
    add()
    for n in (1, 2, 3):
        db.mark_sent(URL, n, today=D0)
    assert row()["status"] == "finished"
    out, c = db.mark_replied(URL)
    assert (out, c["status"], c["messages_sent"]) == ("updated", "replied", 3)


def test_marking_replied_twice_returns_already_replied():
    add()
    db.mark_replied(URL)
    before = row()
    out, c = db.mark_replied(URL)
    assert out == "already_replied" and c == before and row() == before


def test_mark_replied_unknown_url_returns_not_found():
    add()
    before = db.all_contacts()
    assert db.mark_replied("linkedin.com/in/nobody") == ("not_found", None)
    assert db.all_contacts() == before


# ---- due today and overdue

def test_due_includes_today_and_overdue_but_not_future():
    for h in ("overdue", "today", "future"):
        add(f"linkedin.com/in/{h}")
    db.mark_sent("linkedin.com/in/overdue", 1, today=D0)                       # due Jan 6
    db.mark_sent("linkedin.com/in/today", 1, today=D0 + timedelta(days=2))     # due Jan 8
    db.mark_sent("linkedin.com/in/future", 1, today=D0 + timedelta(days=5))    # due Jan 11
    assert handles(db.due_contacts(today=date(2026, 1, 8))) == ["overdue", "today"]  # most overdue first


def test_due_skips_replied_finished_and_never_contacted():
    for h in ("replied", "fresh", "jane-example"):
        add(f"linkedin.com/in/{h}")
    db.mark_sent("linkedin.com/in/replied", 1, today=D0)
    db.mark_replied("linkedin.com/in/replied")
    for n in (1, 2, 3):
        db.mark_sent(URL, n, today=D0)
    assert db.due_contacts(today=date(2027, 1, 1)) == []  # fresh has no date; others excluded


# ---- through the real MCP client

def test_tools_end_to_end():
    async def go():
        async with Client(server.mcp) as c:
            call = lambda name, args: c.call_tool(name, args)
            await call("add_contact", {"linkedin_url": URL, "name": "Jane"})
            first = (await call("mark_sent", {"linkedin_url": URL, "message_number": 1})).data
            retry = (await call("mark_sent", {"linkedin_url": URL, "message_number": 1})).data
            skip = (await call("mark_sent", {"linkedin_url": URL, "message_number": 3})).data
            bad_url = (await call("mark_sent", {"linkedin_url": "https://example.com/x", "message_number": 1})).data
            bad_num = (await call("mark_sent", {"linkedin_url": URL, "message_number": 9})).data
            due = (await call("contacts_due_today", {})).data
            replied = (await call("mark_replied", {"linkedin_url": URL})).data
            replied_bad = (await call("mark_replied", {"linkedin_url": "https://example.com/x"})).data
            return first, retry, skip, bad_url, bad_num, due, replied, replied_bad

    first, retry, skip, bad_url, bad_num, due, replied, replied_bad = asyncio.run(go())
    assert first["status"] == "updated" and first["contact"]["messages_sent"] == 1
    assert retry["status"] == "already_recorded" and retry["contact"]["messages_sent"] == 1
    assert skip["status"] == "out_of_order"
    assert bad_url["status"] == "error" and bad_num["status"] == "error" and replied_bad["status"] == "error"
    assert due == []  # just sent: next follow-up is 5 days out
    assert replied["status"] == "updated" and replied["contact"]["status"] == "replied"
