import pytest


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Every test gets its own empty database, never the user's real one."""
    path = tmp_path / "test.db"
    monkeypatch.setenv("OUTREACH_DB", str(path))
    return path
