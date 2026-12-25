"""me.md: the user's own notes that shape drafts. It sits next to the database, never in the repo."""
import re
from pathlib import Path

import db

SECTIONS = ("Who I am", "My goal", "My tone", "Never do", "Message rules")
# What must have text before drafts can rely on the file. Message rules is filled per message.
REQUIRED = ("Who I am", "My goal", "My tone", "Never do", "Message 1", "Message 2", "Message 3")

TEMPLATE = """# About me

<!-- Fill in every section, then save. Notes inside these arrow marks are ignored. -->

## Who I am
<!-- Your name, what you do, and one or two things that are true about you. -->

## My goal
<!-- What you want from these messages: a job, advice, clients, a chat. -->

## My tone
<!-- How you write: for example short, warm, plain words, no emojis. -->

## Never do
<!-- Things no message may contain. Write "Nothing extra" if you have none. -->

## Message rules

### Message 1
<!-- The first note: how long, what to open with, what to ask. -->

### Message 2
<!-- The first follow-up. -->

### Message 3
<!-- The last follow-up. -->
"""


def path() -> Path:
    return db.db_path().with_name("me.md")


def unfilled_sections(text: str) -> list[str]:
    """The required sections that are missing or have no text outside <!-- notes -->."""
    wanted = {name.casefold() for name in REQUIRED + SECTIONS}
    bodies: dict[str, str] = {}
    current = None
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).splitlines():
        heading = re.match(r"\s*(#{1,6})\s+(.*?)[\s:]*$", line)
        if heading:
            name = heading[2].casefold()
            if name in wanted:
                current = name
            elif len(heading[1]) <= 2:
                current = None
            continue  # a smaller heading of the user's own stays part of its section
        if current:
            bodies[current] = bodies.get(current, "") + line.strip()
    return [name for name in REQUIRED if not bodies.get(name.casefold())]


def load() -> tuple[bool, str]:
    """Read me.md, creating it from the template first if it isn't there.
    Returns (created, text). An existing file is never overwritten."""
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(target, "x", encoding="utf-8") as f:
            f.write(TEMPLATE)
        created = True
    except FileExistsError:
        created = False
    return created, target.read_text(encoding="utf-8-sig")  # -sig: Notepad may add a BOM
