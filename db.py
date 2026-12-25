import os
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

import settings

DEFAULT_DB = Path.home() / ".outreach-brain" / "outreach.db"
STATUSES = ("new", "contacted", "replied", "finished")


def db_path() -> Path:
    """Database location: $OUTREACH_DB if set, else ~/.outreach-brain/outreach.db."""
    override = os.environ.get("OUTREACH_DB", "").strip()
    return Path(override).expanduser() if override else DEFAULT_DB


# ---------------------------------------------------------------- URLs

PROFILE_RE = re.compile(r"https://www\.linkedin\.com/in/[^/]+")


def normalize_url(url: str) -> str:
    """Canonical LinkedIn profile URL used as the contact's unique key:
    https://www.linkedin.com/in/<handle>  (lowercase, no query, fragment,
    trailing slash, sub-page, or country/mobile subdomain)."""
    u = url.strip().lower()
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", u)  # scheme
    u = u.split("?")[0].split("#")[0]
    u = re.sub(r"^([a-z0-9-]+\.)?linkedin\.com(?=/|$)", "www.linkedin.com", u)  # www./in./m./uk.
    parts = u.rstrip("/").split("/")
    if len(parts) >= 3 and parts[1] == "in":
        parts = parts[:3]  # drop /details/experience etc.
    return "https://" + "/".join(parts)


def is_profile_url(url: str) -> bool:
    return bool(PROFILE_RE.fullmatch(normalize_url(url)))


# ---------------------------------------------------------------- schema + migrations

# The shape of a brand-new database before any migration (user_version 0). It is frozen:
# every later change to tables is a numbered migration below. Only used when user_version is 0.
BASELINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    linkedin_url TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL DEFAULT '',
    firm         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _clean_urls(conn: sqlite3.Connection) -> None:
    """Migration 3: rewrite stored URLs to canonical form and merge rows that turn out to be
    the same profile (oldest row kept, blank name/company filled from the others).
    Runs inside migrate()'s transaction, so it must not commit."""
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute("SELECT id, linkedin_url, name, company FROM contacts ORDER BY id"):
        groups.setdefault(normalize_url(row[1]), []).append(row)
    for key, rows in groups.items():
        keeper = {"id": rows[0][0], "url": rows[0][1], "name": rows[0][2], "company": rows[0][3]}
        for d in rows[1:]:  # delete first so the UNIQUE url is free for the keeper
            conn.execute("DELETE FROM contacts WHERE id = ?", (d[0],))
            for col, val in (("name", d[2]), ("company", d[3])):
                if val and not keeper[col]:
                    conn.execute(f"UPDATE contacts SET {col} = ? WHERE id = ?", (val, keeper["id"]))
                    keeper[col] = val
        if keeper["url"] != key:
            conn.execute("UPDATE contacts SET linkedin_url = ? WHERE id = ?", (key, keeper["id"]))


# Numbered migrations. Never edit one that has shipped; add a new one at the end.
# A step is either an SQL string or a function taking the connection.
MIGRATIONS = [
    # 1: follow-up tracking
    [
        "ALTER TABLE leads ADD COLUMN status TEXT NOT NULL DEFAULT 'new'",
        "ALTER TABLE leads ADD COLUMN messages_sent INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE leads ADD COLUMN next_follow_up TEXT",
    ],
    # 2: lead -> contact, firm -> company (rows, ids and the unique URL are kept)
    [
        "ALTER TABLE leads RENAME TO contacts",
        "ALTER TABLE contacts RENAME COLUMN firm TO company",
    ],
    # 3: one-time cleanup of URLs saved before normalization existed
    [_clean_urls],
]


def migrate(db: sqlite3.Connection) -> None:
    """Apply any MIGRATIONS not yet applied, tracked by PRAGMA user_version.
    Each migration runs in its own transaction: all its steps land, or none do."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    for number, steps in enumerate(MIGRATIONS[version:], start=version + 1):
        try:
            db.execute("BEGIN")
            for step in steps:
                step(db) if callable(step) else db.execute(step)
            db.execute(f"PRAGMA user_version = {number}")
            db.commit()
        except Exception:
            db.rollback()
            raise


def _backup_before_migrating(conn: sqlite3.Connection, path: Path, version: int) -> None:
    """Copy a database that already has data to <name>.bak-v<version> before migrating it.
    An existing backup is never overwritten."""
    has_data = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone()
    target = path.with_name(f"{path.name}.bak-v{version}")
    if has_data and not target.exists():
        with closing(sqlite3.connect(target)) as bak:
            conn.backup(bak)


def connect() -> sqlite3.Connection:
    """Open the database, creating and migrating it as needed. Migrations run once, not on every open."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < len(MIGRATIONS):
        _backup_before_migrating(conn, path, version)
        if version == 0:
            conn.executescript(BASELINE_SCHEMA)
        migrate(conn)
    return conn


# ---------------------------------------------------------------- contacts

def insert_contact(linkedin_url: str, name: str = "", company: str = "") -> tuple[bool, dict]:
    """Insert a contact unless its normalized URL already exists.
    Returns (created, contact_row)."""
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        existing = conn.execute("SELECT * FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if existing:
            return False, dict(existing)
        cur = conn.execute(
            "INSERT INTO contacts (linkedin_url, name, company) VALUES (?, ?, ?)", (key, name, company)
        )
        row = conn.execute("SELECT * FROM contacts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return True, dict(row)


def update_contact(
    linkedin_url: str, name: str | None = None, company: str | None = None
) -> tuple[str, dict | None]:
    """Change a contact's name and/or company. None means leave that field alone; "" is a real value.
    Touches only those two columns, never status, messages_sent or next_follow_up.
    Returns (outcome, contact): "updated", "unchanged" (values already matched) or "not_found"."""
    key = normalize_url(linkedin_url)
    wanted = {col: val for col, val in (("name", name), ("company", company)) if val is not None}
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT * FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if row is None:
            return "not_found", None
        changes = {col: val for col, val in wanted.items() if row[col] != val}
        if not changes:
            return "unchanged", dict(row)
        sets = ", ".join(f"{col} = ?" for col in changes)  # column names come from the two-name list above
        row = conn.execute(
            f"UPDATE contacts SET {sets} WHERE id = ? RETURNING *", (*changes.values(), row["id"])
        ).fetchone()
    return "updated", dict(row)


def delete_contact(linkedin_url: str) -> bool:
    """Delete a contact by LinkedIn profile URL. Returns True if deleted, False if not found.
    The URL is normalized first because stored URLs are canonical: without it,
    'linkedin.com/in/x/' would never match 'https://www.linkedin.com/in/x'."""
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        cur = conn.execute("DELETE FROM contacts WHERE linkedin_url = ?", (key,))
        return cur.rowcount > 0


def mark_sent(linkedin_url: str, message_number: int, today: date | None = None) -> tuple[str, dict | None]:
    """Record that message `message_number` was sent. Idempotent: repeating a call is harmless.
    Returns (outcome, contact). Outcome, checked in this order:
      not_found        no such contact
      already_recorded message_number <= messages_sent (retry; nothing changed)
      closed           contact replied/finished (nothing changed)
      out_of_order     message_number skips ahead (nothing changed)
      updated          it was the next message; count, status and follow-up date saved
    already_recorded comes before closed so a retry of the final message
    (which finishes the contact) still reports already_recorded, not closed."""
    today = today or date.today()
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT * FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if row is None:
            return "not_found", None
        if message_number <= row["messages_sent"]:
            return "already_recorded", dict(row)
        if row["status"] in ("replied", "finished"):
            return "closed", dict(row)
        if message_number != row["messages_sent"] + 1:
            return "out_of_order", dict(row)
        if message_number >= settings.MAX_MESSAGES:
            status, due = "finished", None
        else:
            days = settings.FOLLOW_UP_DAYS[message_number]
            status, due = "contacted", (today + timedelta(days=days)).isoformat()
        row = conn.execute(
            "UPDATE contacts SET messages_sent = ?, status = ?, next_follow_up = ? WHERE id = ? RETURNING *",
            (message_number, status, due, row["id"]),
        ).fetchone()
    return "updated", dict(row)


def mark_replied(linkedin_url: str) -> tuple[str, dict | None]:
    """Mark a contact as replied and clear its follow-up date. Idempotent.
    Returns (outcome, contact): "updated", "already_replied" (no change) or "not_found".
    Works from any other status: a contact can reply even after it was finished."""
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        row = conn.execute("SELECT * FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if row is None:
            return "not_found", None
        if row["status"] == "replied":
            return "already_replied", dict(row)
        row = conn.execute(
            "UPDATE contacts SET status = 'replied', next_follow_up = NULL WHERE id = ? RETURNING *",
            (row["id"],),
        ).fetchone()
    return "updated", dict(row)


def due_contacts(today: date | None = None) -> list[dict]:
    """Contacts whose follow-up is today or overdue (<=, so a missed day isn't lost),
    excluding replied/finished. Most overdue first."""
    today = (today or date.today()).isoformat()
    with closing(connect()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM contacts WHERE next_follow_up IS NOT NULL AND next_follow_up <= ? "
            "AND status NOT IN ('replied', 'finished') ORDER BY next_follow_up, id",
            (today,),
        )]


def contacts_page(status: str | None = None, limit: int | None = None) -> tuple[list[dict], int]:
    """Contacts in id order, optionally one status, at most `limit` rows. Also returns the total
    number of matches before the limit. Both come from one connection, so they agree."""
    where, args = ("WHERE status = ?", [status]) if status is not None else ("", [])
    sql = f"SELECT * FROM contacts {where} ORDER BY id"
    if limit is not None:
        sql, page_args = sql + " LIMIT ?", args + [limit]
    else:
        page_args = args
    with closing(connect()) as conn:
        rows = [dict(r) for r in conn.execute(sql, page_args)]
        total = conn.execute(f"SELECT COUNT(*) FROM contacts {where}", args).fetchone()[0]
    return rows, total


def all_contacts(status: str | None = None, limit: int | None = None) -> list[dict]:
    """Just the rows of contacts_page()."""
    return contacts_page(status, limit)[0]
