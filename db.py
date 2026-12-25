import json
import os
import re
import sqlite3
import time
import unicodedata
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote_to_bytes

import settings

DEFAULT_DB = Path.home() / ".outreach-brain" / "outreach.db"
STATUSES = ("new", "contacted", "replied", "finished")
DRAFT_STATUSES = ("draft", "approved", "sent")
FACT_KINDS = ("role", "company", "background", "post", "news", "shared", "other")


def db_path() -> Path:
    """Database location: $OUTREACH_DB if set, else ~/.outreach-brain/outreach.db."""
    override = os.environ.get("OUTREACH_DB", "").strip()
    return Path(override).expanduser() if override else DEFAULT_DB


# ---------------------------------------------------------------- URLs

PROFILE_RE = re.compile(r"https://www\.linkedin\.com/in/([^/]+)")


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


def _is_handle(handle: str) -> bool:
    """A profile handle: letters in any language (with their accent and vowel marks), digits,
    hyphens and underscores, written directly or percent-encoded as UTF-8."""
    if re.search(r"%(?![0-9a-fA-F]{2})", handle):
        return False
    try:
        decoded = unquote_to_bytes(handle).decode("utf-8")
    except UnicodeError:
        return False
    return bool(decoded) and all(
        ch in "-_" or unicodedata.category(ch)[0] in "LM" or unicodedata.category(ch) == "Nd"
        for ch in decoded
    )


def posts_url(profile_url: str) -> str:
    """The page listing a contact's posts, for the user to open. The app never fetches it."""
    return f"{normalize_url(profile_url)}/recent-activity/all/"


def is_profile_url(url: str) -> bool:
    match = PROFILE_RE.fullmatch(normalize_url(url))
    return bool(match) and _is_handle(match[1])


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
    # 4: research facts. NOCASE makes "the same fact" ignore letter case.
    [
        """
        CREATE TABLE facts (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
            kind       TEXT NOT NULL,
            text       TEXT NOT NULL COLLATE NOCASE,
            source_url TEXT NOT NULL,
            fact_date  TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (contact_id, text)
        )
        """,
    ],
    # 5: message drafts, one per contact per message number
    [
        """
        CREATE TABLE drafts (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id     INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
            message_number INTEGER NOT NULL,
            text           TEXT NOT NULL,
            fact_id        INTEGER REFERENCES facts(id) ON DELETE SET NULL,
            status         TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'sent')),
            created_at     TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (contact_id, message_number)
        )
        """,
    ],
]


def _backup_before_migrating(path: Path, version: int) -> None:
    """Copy a database that already has data to a new file before migrating it: <name>.bak-v<version>,
    with a timestamp added if that name is taken. An existing file is never overwritten."""
    with closing(sqlite3.connect(path)) as source:
        if not source.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone():
            return  # a brand-new database: nothing to lose
        base = f"{path.name}.bak-v{version}"
        target = path.with_name(base)
        stamped = f"{base}-{datetime.now():%Y%m%d-%H%M%S}"
        attempt = 1
        while target.exists():
            target = path.with_name(stamped if attempt == 1 else f"{stamped}-{attempt}")
            attempt += 1
        with closing(sqlite3.connect(target)) as bak:
            source.backup(bak)


def migrate(db: sqlite3.Connection) -> None:
    """Apply any MIGRATIONS not yet applied, tracked by PRAGMA user_version.
    Each migration runs in its own transaction: all its steps land, or none do.
    BEGIN IMMEDIATE takes the write lock first and the version is read inside it, so a second
    process waits and then skips what is already done. The backup is made under that lock,
    before this process changes anything; if it fails, nothing is migrated."""
    path = Path(db.execute("PRAGMA database_list").fetchone()[2])
    backed_up = False
    while True:
        try:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version >= len(MIGRATIONS):
                db.commit()
                return
            if not backed_up:
                _backup_before_migrating(path, version)
                backed_up = True
            if version == 0:
                db.execute(BASELINE_SCHEMA)
            for step in MIGRATIONS[version]:
                step(db) if callable(step) else db.execute(step)
            db.execute(f"PRAGMA user_version = {version + 1}")
            db.commit()
        except Exception:
            db.rollback()
            raise


def connect() -> sqlite3.Connection:
    """Open the database, creating and migrating it as needed. Migrations run once, not on every open."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)  # wait out another process's migration
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")  # per connection; SQLite leaves it off by default
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < len(MIGRATIONS):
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


MAX_INT = 2**63 - 1  # the largest integer SQLite can hold


def get_contact(linkedin_url: str, fact_limit: int, offset: int = 0) -> tuple[dict | None, list[dict], int]:
    """A contact, a page of their facts (most recently saved first, skipping `offset`) and how
    many facts they have in all. (None, [], 0) if not saved."""
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn:
        row = conn.execute("SELECT * FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if row is None:
            return None, [], 0
        facts = conn.execute(
            "SELECT * FROM facts WHERE contact_id = ? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (row["id"], fact_limit, min(offset, MAX_INT)),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM facts WHERE contact_id = ?", (row["id"],)).fetchone()[0]
    return dict(row), [dict(f) for f in facts], total


# ---------------------------------------------------------------- facts

def insert_fact(
    linkedin_url: str, kind: str, text: str, source_url: str, fact_date: str | None = None
) -> tuple[str, dict | None]:
    """Save a fact about a contact. The same text for the same contact is stored once.
    Returns (outcome, fact): "saved", "already_saved" (the stored fact) or "not_found" (no contact)."""
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        contact = conn.execute("SELECT id FROM contacts WHERE linkedin_url = ?", (key,)).fetchone()
        if contact is None:
            return "not_found", None
        cur = conn.execute(
            "INSERT INTO facts (contact_id, kind, text, source_url, fact_date) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (contact_id, text) DO NOTHING",
            (contact["id"], kind, text, source_url, fact_date),
        )
        row = conn.execute(
            "SELECT * FROM facts WHERE contact_id = ? AND text = ?", (contact["id"], text)
        ).fetchone()
    return ("saved" if cur.rowcount else "already_saved"), dict(row)


def delete_fact(linkedin_url: str, fact_id: int) -> dict | None:
    """Delete one fact, only if it belongs to this contact. Returns the deleted fact, or None."""
    if not 0 < fact_id <= MAX_INT:
        return None
    key = normalize_url(linkedin_url)
    with closing(connect()) as conn, conn:
        row = conn.execute(
            "DELETE FROM facts WHERE id = ? AND contact_id = (SELECT id FROM contacts WHERE linkedin_url = ?) "
            "RETURNING *",
            (fact_id, key),
        ).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- drafts

def _find_draft(conn: sqlite3.Connection, linkedin_url: str, message_number: int):
    """(contact row, draft row); either can be None."""
    contact = conn.execute(
        "SELECT * FROM contacts WHERE linkedin_url = ?", (normalize_url(linkedin_url),)
    ).fetchone()
    if contact is None:
        return None, None
    draft = conn.execute(
        "SELECT * FROM drafts WHERE contact_id = ? AND message_number = ?", (contact["id"], message_number)
    ).fetchone()
    return contact, draft


def _owns_fact(conn: sqlite3.Connection, contact_id: int, fact_id: int) -> bool:
    if not 0 < fact_id <= MAX_INT:
        return False
    return conn.execute(
        "SELECT 1 FROM facts WHERE id = ? AND contact_id = ?", (fact_id, contact_id)
    ).fetchone() is not None


def insert_draft(
    linkedin_url: str, message_number: int, text: str, fact_id: int | None = None
) -> tuple[str, dict | None]:
    """Save a new draft. An existing one is never overwritten. Returns (outcome, draft):
    "saved", "already_saved" (same text and fact), "already_exists" (something differs: use
    update_draft), "already_sent", "closed" (contact replied/finished), "not_found" (no contact)
    or "bad_fact" (fact_id is not one of this contact's facts)."""
    with closing(connect()) as conn, conn:
        contact, draft = _find_draft(conn, linkedin_url, message_number)
        if contact is None:
            return "not_found", None
        if fact_id is not None and not _owns_fact(conn, contact["id"], fact_id):
            return "bad_fact", None
        if draft is not None:
            if draft["status"] == "sent":
                return "already_sent", dict(draft)
            same = draft["text"] == text and fact_id in (None, draft["fact_id"])
            return ("already_saved" if same else "already_exists"), dict(draft)
        if message_number <= contact["messages_sent"]:
            return "already_sent", None
        if contact["status"] in ("replied", "finished"):
            return "closed", None
        row = conn.execute(
            "INSERT INTO drafts (contact_id, message_number, text, fact_id) VALUES (?, ?, ?, ?) RETURNING *",
            (contact["id"], message_number, text, fact_id),
        ).fetchone()
    return "saved", dict(row)


def update_draft(
    linkedin_url: str,
    message_number: int,
    text: str | None = None,
    status: str | None = None,
    fact_id: int | None = None,
) -> tuple[str, dict | None]:
    """Change a draft's text, status and/or linked fact (None keeps the link, 0 clears it). New text goes back to "draft" unless a status is
    given with it, so an approval never carries over to words the user hasn't seen.
    Returns (outcome, draft): "updated", "unchanged", "already_sent", "closed", "not_found"
    or "bad_fact"."""
    with closing(connect()) as conn, conn:
        contact, draft = _find_draft(conn, linkedin_url, message_number)
        if draft is None:
            return "not_found", None
        if draft["status"] == "sent":
            return "already_sent", dict(draft)
        if contact["status"] in ("replied", "finished"):
            return "closed", dict(draft)
        if fact_id and not _owns_fact(conn, contact["id"], fact_id):
            return "bad_fact", None
        new_fact = draft["fact_id"] if fact_id is None else (fact_id or None)
        new_text = draft["text"] if text is None else text
        new_status = status or (draft["status"] if new_text == draft["text"] else "draft")
        if (new_text, new_status, new_fact) == (draft["text"], draft["status"], draft["fact_id"]):
            return "unchanged", dict(draft)
        row = conn.execute(
            "UPDATE drafts SET text = ?, status = ?, fact_id = ?, updated_at = datetime('now') "
            "WHERE id = ? RETURNING *",
            (new_text, new_status, new_fact, draft["id"]),
        ).fetchone()
    return "updated", dict(row)


def list_drafts(status: str | None = None) -> list[dict]:
    """Drafts, oldest first, with whose they are. Optionally only one draft status."""
    where, args = ("WHERE d.status = ?", [status]) if status is not None else ("", [])
    with closing(connect()) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT d.*, c.linkedin_url, c.name, c.status AS contact_status, "
            "f.text AS fact_text, f.source_url AS fact_source_url "
            "FROM drafts d JOIN contacts c ON c.id = d.contact_id "
            f"LEFT JOIN facts f ON f.id = d.fact_id {where} ORDER BY d.id",
            args,
        )]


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
        conn.execute(
            "UPDATE drafts SET status = 'sent', updated_at = datetime('now') "
            "WHERE contact_id = ? AND message_number = ?",
            (row["id"], message_number),
        )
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


# ---------------------------------------------------------------- page cache (its own file)

# Numbered migrations of cache.db, tracked by its own user_version. No backup: it is only a cache.
CACHE_MIGRATIONS = [
    # 1: cached pages
    ["CREATE TABLE pages (url TEXT PRIMARY KEY, fetched_at REAL NOT NULL, data TEXT NOT NULL)"],
]


def cache_path() -> Path:
    return db_path().with_name("cache.db")


def connect_cache() -> sqlite3.Connection:
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    if conn.execute("PRAGMA user_version").fetchone()[0] < len(CACHE_MIGRATIONS):
        conn.execute("PRAGMA auto_vacuum = FULL")  # deleting shrinks the file; set before any table
        try:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for number, steps in enumerate(CACHE_MIGRATIONS[version:], start=version + 1):
                for step in steps:
                    conn.execute(step)
                conn.execute(f"PRAGMA user_version = {number}")
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            raise
    return conn


def cache_get(url: str, max_age: float) -> dict | None:
    """The cached page if it is younger than max_age seconds. A broken cache is just a miss."""
    try:
        with closing(connect_cache()) as conn:
            row = conn.execute(
                "SELECT data FROM pages WHERE url = ? AND fetched_at > ?", (url, time.time() - max_age)
            ).fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, ValueError, OSError):
        return None


def cache_put(url: str, data: dict, keep: float, max_bytes: int) -> None:
    """Store a page, drop entries older than `keep` seconds, then drop the oldest until the file
    is under max_bytes. Failing to cache never fails the read."""
    try:
        with closing(connect_cache()) as conn:
            with conn:
                conn.execute("DELETE FROM pages WHERE fetched_at <= ?", (time.time() - keep,))
                conn.execute(
                    "INSERT OR REPLACE INTO pages (url, fetched_at, data) VALUES (?, ?, ?)",
                    (url, time.time(), json.dumps(data)),
                )
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            while conn.execute("PRAGMA page_count").fetchone()[0] * page_size > max_bytes:
                with conn:
                    removed = conn.execute(
                        "DELETE FROM pages WHERE url IN (SELECT url FROM pages ORDER BY fetched_at LIMIT ?)", (5,)
                    ).rowcount
                if not removed:
                    break
    except (sqlite3.Error, OSError):
        pass
