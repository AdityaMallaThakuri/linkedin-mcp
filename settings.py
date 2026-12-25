"""Tunable numbers, in one place."""

# Days to wait after sending message N before following up.
# There is no entry for the last message: the contact is finished instead.
FOLLOW_UP_DAYS = {1: 5, 2: 7}

# The contact is finished after this many messages. Keep it in step with FOLLOW_UP_DAYS.
MAX_MESSAGES = len(FOLLOW_UP_DAYS) + 1

# How many contacts list_contacts returns unless asked for a different number.
DEFAULT_LIST_LIMIT = 20

# Research facts: the longest one accepted, how many get_contact shows,
# and how many the research_person prompt saves at most.
MAX_FACT_LENGTH = 400
CARD_FACT_LIMIT = 10
MAX_CARD_FACT_LIMIT = 50
RESEARCH_FACT_LIMIT = 5
RESEARCH_POST_LIMIT = 4  # the contact's own latest posts, taken from pasted text

# The longest draft accepted (LinkedIn's own message limit).
MAX_DRAFT_LENGTH = 8000
