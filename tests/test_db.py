import sqlite3

import pytest

import db

CANON = "https://www.linkedin.com/in/jane-example"


@pytest.mark.parametrize(
    "raw",
    [
        "linkedin.com/in/jane-example",
        "https://www.linkedin.com/in/jane-example/",
        "https://www.linkedin.com/in/jane-example/?utm_source=share",
        "https://in.linkedin.com/in/Jane-Example/#x",
        "https://m.linkedin.com/in/jane-example",
        "  HTTP://LinkedIn.com/in/jane-example  ",
        "https://www.linkedin.com/in/jane-example/details/experience/",
    ],
)
def test_normalize_collapses_variants(raw):
    assert db.normalize_url(raw) == CANON
    assert db.is_profile_url(raw)


@pytest.mark.parametrize(
    "raw",
    ["https://example.com/nope", "notlinkedin.com/in/foo", "evil.com/in/foo",
     "https://www.linkedin.com/company/acme", "https://www.linkedin.com/in/", ""],
)
def test_non_profiles_rejected(raw):
    assert not db.is_profile_url(raw)


# ---- helpers that build databases exactly as older versions of the app left them

def make_v0(path, rows):
    """Original shape: table `leads` with `firm`, no follow-up columns, user_version 0."""
    conn = sqlite3.connect(path)
    conn.executescript(db.BASELINE_SCHEMA)
    conn.executemany("INSERT INTO leads (linkedin_url, name, firm) VALUES (?, ?, ?)", rows)
    conn.commit()
    conn.close()


def make_v1(path, rows):
    """After migration 1: `leads` + follow-up columns, user_version 1.
    rows: (url, name, firm, status, messages_sent, next_follow_up)"""
    conn = sqlite3.connect(path)
    conn.executescript(db.BASELINE_SCHEMA)
    for sql in db.MIGRATIONS[0]:
        conn.execute(sql)
    conn.execute("PRAGMA user_version = 1")
    conn.executemany(
        "INSERT INTO leads (linkedin_url, name, firm, status, messages_sent, next_follow_up) VALUES (?,?,?,?,?,?)",
        rows,
    )
    conn.commit()
    conn.close()


def tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")} - {"sqlite_sequence"}


DIRTY = [
    ("linkedin.com/in/jane-example", "", ""),
    ("https://www.linkedin.com/in/jane-example/?utm_source=share", "Jane Example", ""),
    ("https://in.linkedin.com/in/JANE-EXAMPLE/", "", "Example Corp"),
    ("https://www.linkedin.com/in/someoneelse/", "Other", "Acme"),
]


# ---- upgrading an old database that has data

def test_upgrade_v0_database_keeps_data_and_renames(temp_db):
    make_v0(temp_db, [("https://www.linkedin.com/in/ada", "Ada", "Analytical Engines"),
                      ("https://www.linkedin.com/in/bob", "Bob", "")])
    contacts = db.all_contacts()
    assert [(c["id"], c["linkedin_url"], c["name"], c["company"]) for c in contacts] == [
        (1, "https://www.linkedin.com/in/ada", "Ada", "Analytical Engines"),
        (2, "https://www.linkedin.com/in/bob", "Bob", ""),
    ]
    assert all((c["status"], c["messages_sent"], c["next_follow_up"]) == ("new", 0, None) for c in contacts)
    conn = sqlite3.connect(temp_db)
    assert tables(conn) == {"contacts", "facts", "drafts"}  # no leftover `leads`
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    # AUTOINCREMENT survives the rename: the next id continues, never reuses 1 or 2
    created, new = db.insert_contact("linkedin.com/in/carol")
    assert created and new["id"] == 3


def test_upgrade_v1_database_keeps_follow_up_progress(temp_db):
    make_v1(temp_db, [
        ("https://www.linkedin.com/in/ada", "Ada", "Engines", "contacted", 1, "2026-01-06"),
        ("https://www.linkedin.com/in/bob", "Bob", "Acme", "finished", 3, None),
        ("https://www.linkedin.com/in/cy", "Cy", "", "replied", 2, None),
    ])
    got = [(c["name"], c["company"], c["status"], c["messages_sent"], c["next_follow_up"]) for c in db.all_contacts()]
    assert got == [
        ("Ada", "Engines", "contacted", 1, "2026-01-06"),
        ("Bob", "Acme", "finished", 3, None),
        ("Cy", "", "replied", 2, None),
    ]


def test_upgrade_cleans_old_urls_once_and_merges_duplicates(temp_db):
    make_v0(temp_db, DIRTY)
    contacts = db.all_contacts()
    assert [c["linkedin_url"] for c in contacts] == [CANON, "https://www.linkedin.com/in/someoneelse"]
    merged = contacts[0]
    assert merged["id"] == 1  # oldest row kept
    assert merged["name"] == "Jane Example" and merged["company"] == "Example Corp"


def test_cleanup_is_one_time_not_every_open(temp_db):
    db.connect().close()  # fresh database: all migrations done
    raw = sqlite3.connect(temp_db)
    raw.execute("INSERT INTO contacts (linkedin_url) VALUES ('linkedin.com/in/Dirty/')")
    raw.commit()
    raw.close()
    assert [c["linkedin_url"] for c in db.all_contacts()] == ["linkedin.com/in/Dirty/"]  # reopen left it alone


# ---- backup before migrating

def test_backup_taken_before_migrating_existing_data(temp_db):
    make_v0(temp_db, [("https://www.linkedin.com/in/ada", "Ada", "Engines")])
    db.all_contacts()
    bak = temp_db.with_name(temp_db.name + ".bak-v0")
    assert bak.exists()
    old = sqlite3.connect(bak)
    assert tables(old) == {"leads"}  # the backup is the pre-migration shape
    assert old.execute("SELECT name, firm FROM leads").fetchall() == [("Ada", "Engines")]
    assert old.execute("PRAGMA user_version").fetchone()[0] == 0


def test_no_backup_for_new_database_and_existing_backup_not_overwritten(temp_db, monkeypatch):
    db.connect().close()
    assert not list(temp_db.parent.glob("*.bak-*"))  # nothing to protect yet
    make_v0(temp_db.with_name("other.db"), [("https://www.linkedin.com/in/ada", "Ada", "")])
    other = temp_db.with_name("other.db")
    bak = other.with_name("other.db.bak-v0")
    bak.write_text("earlier backup")
    monkeypatch.setenv("OUTREACH_DB", str(other))
    db.all_contacts()
    assert bak.read_text() == "earlier backup"


# ---- migration machinery

def test_migrations_run_once_and_reopening_is_harmless(temp_db):
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(contacts)")}
    assert {"company", "status", "messages_sent", "next_follow_up"} <= cols
    assert "firm" not in cols
    conn.close()
    db.connect().close()  # must not re-run ALTERs


def test_failed_migration_rolls_back_including_function_steps(temp_db, monkeypatch):
    def boom(conn):
        conn.execute("UPDATE leads SET name = 'changed'")
        raise RuntimeError("step failed")

    monkeypatch.setattr(db, "MIGRATIONS", [["ALTER TABLE leads ADD COLUMN a TEXT", boom]])
    make_v0(temp_db, [("https://www.linkedin.com/in/ada", "Ada", "")])
    conn = sqlite3.connect(temp_db)
    with pytest.raises(RuntimeError):
        db.migrate(conn)
    assert "a" not in {r[1] for r in conn.execute("PRAGMA table_info(leads)")}
    assert conn.execute("SELECT name FROM leads").fetchone()[0] == "Ada"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
