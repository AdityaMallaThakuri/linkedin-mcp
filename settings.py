"""Tunable numbers, in one place."""

# Days to wait after sending message N before following up.
# There is no entry for the last message: the contact is finished instead.
FOLLOW_UP_DAYS = {1: 5, 2: 7}

# The contact is finished after this many messages. Keep it in step with FOLLOW_UP_DAYS.
MAX_MESSAGES = len(FOLLOW_UP_DAYS) + 1

# How many contacts list_contacts returns unless asked for a different number.
DEFAULT_LIST_LIMIT = 20
