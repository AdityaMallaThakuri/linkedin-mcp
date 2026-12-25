from fastmcp import FastMCP

import db
import settings

mcp = FastMCP("outreach-brain")

BLANK_NAME = {
    "status": "error",
    "message": "name is required and must not be blank: ask the user for the contact's name",
}
BAD_URL = {"status": "error", "message": "linkedin_url must be a profile URL like linkedin.com/in/<handle>"}


@mcp.tool
def add_contact(linkedin_url: str, name: str, company: str = "") -> dict:
    """Save a new contact: their LinkedIn profile URL and their name (both required; the name
    must not be blank, so ask the user if they didn't give one). Company is optional.
    Use when the user gives you a person to track. If the URL is already saved nothing changes
    and the saved name and company are NOT updated: to correct them, use update_contact.
    Returns status "added", "already_exists" (no change; use update_contact to edit) or "error"."""
    if not db.is_profile_url(linkedin_url):
        return BAD_URL
    name = name.strip()
    if not name:
        return BLANK_NAME
    created, contact = db.insert_contact(linkedin_url, name, company.strip())
    return {"status": "added" if created else "already_exists", "contact": contact}


@mcp.tool
def update_contact(linkedin_url: str, name: str | None = None, company: str | None = None) -> dict:
    """Correct a saved contact's name and/or company, identified by LinkedIn profile URL. Leave a
    field out to keep it as it is. A name can never be blank. An empty company ("") clears it,
    since some people have no company. Give at least one of name or company. This never changes
    status, messages sent or the follow-up date: use mark_sent for a message the user sent and
    mark_replied for a reply. Use it after add_contact returns "already_exists" if the user wants
    the saved details fixed. Returns "updated", "unchanged" (already matched) or "not_found",
    with the contact; or "error" with a message."""
    if not db.is_profile_url(linkedin_url):
        return BAD_URL
    if name is None and company is None:
        return {"status": "error", "message": "give at least one of name or company to change"}
    if name is not None:
        name = name.strip()
        if not name:
            return BLANK_NAME
    if company is not None:
        company = company.strip()
    outcome, contact = db.update_contact(linkedin_url, name, company)
    return {"status": outcome, **({"contact": contact} if contact else {})}


@mcp.tool
def delete_contact(linkedin_url: str) -> dict:
    """Permanently delete a saved contact, identified by their LinkedIn profile URL.
    Use only when the user explicitly asks to remove a specific person. This cannot be
    undone, so never delete on a guess: if the user names a person without a URL, call
    list_contacts first and confirm which contact they mean. Returns status "deleted" or "not_found"."""
    if not db.is_profile_url(linkedin_url):
        return BAD_URL
    return {"status": "deleted" if db.delete_contact(linkedin_url) else "not_found"}


@mcp.tool
def mark_sent(linkedin_url: str, message_number: int) -> dict:
    """Record that the user sent message number `message_number` (1, 2 or 3) to this contact,
    identified by LinkedIn profile URL. Use only after the user says they sent it, and pass
    the number of the message they sent, not a guess. Safe to retry: repeating the same number
    changes nothing. Schedules the next follow-up (5 days after message 1, 7 after message 2);
    message 3 finishes the contact. Returns status "updated", "already_recorded" (retry, no change),
    "out_of_order" (skipped a message, no change), "closed" (replied/finished), or "not_found"."""
    if not db.is_profile_url(linkedin_url):
        return BAD_URL
    if not 1 <= message_number <= settings.MAX_MESSAGES:
        return {"status": "error", "message": f"message_number must be between 1 and {settings.MAX_MESSAGES}"}
    outcome, contact = db.mark_sent(linkedin_url, message_number)
    return {"status": outcome, **({"contact": contact} if contact else {})}


@mcp.tool
def mark_replied(linkedin_url: str) -> dict:
    """Record that a contact replied to the user's outreach. Use it whenever the user says someone
    replied, whether the reply was positive or negative ("not interested" still counts).
    The contact is identified by LinkedIn profile URL. If the user gives only a name, call list_contacts
    and confirm which person they mean before calling this. It stops all follow-ups for that contact:
    they drop out of contacts_due_today and mark_sent will refuse new messages. Safe to retry.
    Returns status "updated", "already_replied" (no change) or "not_found"."""
    if not db.is_profile_url(linkedin_url):
        return BAD_URL
    outcome, contact = db.mark_replied(linkedin_url)
    return {"status": outcome, **({"contact": contact} if contact else {})}


@mcp.tool
def contacts_due_today() -> list[dict]:
    """Contacts that need a follow-up message today, including overdue ones, most overdue first.
    Excludes contacts that replied or are finished. Use for "who should I follow up with?"."""
    return db.due_contacts()


@mcp.tool
def list_contacts(status: str | None = None, limit: int = settings.DEFAULT_LIST_LIMIT) -> dict:
    """List saved contacts, oldest first. Returns {"contacts": [...], "total": N}: `contacts` holds
    at most `limit` (default 20) and `total` counts every contact that matches, before the limit.
    If total is bigger than len(contacts), there are more: raise `limit` to see them.
    Optional `status` filter: "new" (never messaged, so who to message first), "contacted",
    "replied" or "finished". Omit status to match every contact."""
    if status is not None and status not in db.STATUSES:
        raise ValueError(f"status must be one of {', '.join(db.STATUSES)}")
    if limit < 1:
        raise ValueError("limit must be at least 1")
    contacts, total = db.contacts_page(status, limit)
    return {"contacts": contacts, "total": total}


if __name__ == "__main__":
    mcp.run()
