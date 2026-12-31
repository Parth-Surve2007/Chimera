"""Short-lived SQLite transactions for Chimera's durable stores."""
from contextlib import closing, contextmanager
import sqlite3


@contextmanager
def transaction(path, *, timeout=5.0, rows=False, foreign_keys=False):
    # Connection.__exit__ commits or rolls back but does not close the handle.
    # Close even on setup, commit and rollback errors, especially on Windows.
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        if rows:
            db.row_factory = sqlite3.Row
        if foreign_keys:
            db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
