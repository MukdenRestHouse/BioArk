import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path


DB_PATH = Path(os.getenv("GLOBALBRAIN_DB", Path(__file__).with_name("registry.db")))
MIGRATIONS_DIR = Path(__file__).with_name("migrations")
INITIAL_SCHEMA = MIGRATIONS_DIR / "0001_initial.sql"


@contextmanager
def connect():
    """Open the SQLite resource registry used by the importer and MCP server."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        # WAL + busy_timeout keep the UI, MCP child processes and the ontology
        # scheduler from colliding on the same SQLite file.
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_initial_schema(target=None):
    """Create the full registry schema when the database has no `resources` table.

    A fresh clone has no registry.db (it is git-ignored). Running the importer
    or this module against an empty path reconstructs the 41-table schema from
    resource_registry/migrations/0001_initial.sql before any other module adds
    its own tables.
    """
    path = Path(target or DB_PATH)
    conn = sqlite3.connect(path)
    try:
        has_resources = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='resources'"
        ).fetchone()[0]
        if not has_resources:
            conn.executescript(INITIAL_SCHEMA.read_text(encoding="utf-8"))
            conn.commit()
    finally:
        conn.close()
    return path


def dict_cursor(conn):
    """Compatibility helper; sqlite rows support mapping access."""
    return conn.cursor()


if __name__ == "__main__":
    if "--apply-schema" in sys.argv:
        done = ensure_initial_schema()
        print(f"Schema is present at {done}")
    else:
        print("Usage: python -m resource_registry.db --apply-schema")
