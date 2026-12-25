# TODO

- Limit the length of `source_url`; very long links are accepted.
- Refuse source links that contain a username and password, or point to `localhost`.
- Refuse a `fact_date` in the future.
- Catch more duplicate facts: a trailing full stop, and letter case in accented letters.
- When a fact is `already_saved`, keep the newer source or date instead of dropping it.
- Purge deleted contacts and facts from old database backups, or document that they remain.
- Move `_is_web_link` out of `server.py`, which should hold tools only.
- Known limit, explain in the README: "no guesses, nothing sensitive" and "up to 5 facts" are instructions to Claude that the code does not enforce.

## Fix before public release

- Treat encoded and typed handles as one contact: `jos%C3%A9` and `josé` are saved as two (needs a migration for stored URLs).
