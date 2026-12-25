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


# Shown when a section is missing: two made-up lines the user can copy the shape of.
EXAMPLES = {
    "Who I am": "## Who I am\nI'm Sam Example, a support lead at a small software company.",
    "My goal": "## My goal\nLearn how two or three teams handle customer onboarding.",
    "My tone": "## My tone\nShort, friendly and plain. No emojis.",
    "Never do": "## Never do\nNo flattery and no invented facts.",
    "Message 1": "### Message 1\nUnder 50 words. One real detail, then one easy question.",
    "Message 2": "### Message 2\nUnder 50 words. Add something new, such as a short example.",
    "Message 3": "### Message 3\nUnder 30 words. Thank them and leave the door open.",
}

# "Message 1" written as a heading, "Message 1:", "**Message 1**" or "- Message 1:". Without a
# heading mark it needs a colon, bold or the end of the line, so ordinary sentences don't count.
MESSAGE_LABEL = re.compile(
    r"""\s*(?:(?P<hash>\#{1,6})|[-*+](?=\s))?\s*(?P<bold>\*\*|__)?\s*
        message\s*(?P<number>[123])(?!\w)
        (?P<end>\s*:?\s*(?(bold)(?:\*\*|__))\s*:?)
        (?P<rest>.*)""",
    re.IGNORECASE | re.VERBOSE,
)


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


# The wording of the template's notes: still there without its arrow marks, it is not an answer.
TEMPLATE_NOTES = [_plain(note) for note in re.findall(r"<!--(.*?)-->", TEMPLATE, flags=re.DOTALL)]


def path() -> Path:
    return db.db_path().with_name("me.md")


def unfilled_sections(text: str) -> list[str]:
    """The required sections that are missing, have no real text outside <!-- notes -->, or
    only still have the template's wording."""
    wanted = {name.casefold() for name in REQUIRED + SECTIONS}
    bodies: dict[str, list[str]] = {}
    current = None
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL).splitlines():
        label = MESSAGE_LABEL.fullmatch(line)
        if label and (label["hash"] or label["bold"] or ":" in label["end"] or not label["rest"].strip()):
            current = f"message {label['number']}"
            if not label["hash"]:  # text after a heading is only a title; elsewhere it is the rule
                bodies.setdefault(current, []).append(label["rest"])
            continue
        heading = re.match(r"\s*(#{1,6})\s+(.*?)[\s:]*$", line)
        if heading:
            name = heading[2].casefold()
            if name in wanted:
                current = name
            elif len(heading[1]) <= 2:
                current = None
            continue  # a smaller heading of the user's own stays part of its section
        if current:
            bodies.setdefault(current, []).append(line)

    def is_empty(name: str) -> bool:
        body = _plain(" ".join(bodies.get(name.casefold(), [])))
        for note in TEMPLATE_NOTES:
            body = body.replace(note, "")
        return not any(ch.isalnum() for ch in body)

    return [name for name in REQUIRED if is_empty(name)]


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
