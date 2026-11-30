import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


DB_PATH = Path(os.getenv("GLOBALBRAIN_DB", Path(__file__).with_name("registry.db")))


@contextmanager
def connect():
    """Open the SQLite resource registry used by the importer and MCP server."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def dict_cursor(conn):
    """Compatibility helper; sqlite rows support mapping access."""
    return conn.cursor()
