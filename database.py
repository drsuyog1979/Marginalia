# =============================================================
# Marginalia — database.py
# SQLite connection management and database initialisation
# =============================================================

import sqlite3
import os
from flask import g, current_app


DATABASE = 'marginalia.db'
SCHEMA   = os.path.join(os.path.dirname(__file__), 'schema.sql')


# -------------------------------------------------------------
# Connection
# -------------------------------------------------------------

def get_db():
    """
    Return the SQLite connection for the current Flask application
    context. Creates a new connection if one does not yet exist on g.

    Settings applied to every new connection:
      - row_factory = sqlite3.Row  (column-name access on rows)
      - journal_mode = WAL         (safe concurrent reads)
      - foreign_keys = ON          (enforce referential integrity)
    """
    if 'db' not in g:
        db_path = current_app.config.get('DATABASE', DATABASE)
        g.db = sqlite3.connect(db_path)
        g.db.row_factory = sqlite3.Row

        # Enable WAL mode for safe concurrent access
        g.db.execute('PRAGMA journal_mode=WAL')
        # Enforce foreign key constraints
        g.db.execute('PRAGMA foreign_keys=ON')

    return g.db


# -------------------------------------------------------------
# Initialisation
# -------------------------------------------------------------

def init_db():
    """
    Read schema.sql and execute it against the database.
    Called once at startup when marginalia.db does not yet exist.
    Safe to call on an existing database (all CREATE statements
    use IF NOT EXISTS).
    """
    db = get_db()
    with current_app.open_resource('schema.sql', mode='r') as f:
        db.executescript(f.read())
    db.commit()


# -------------------------------------------------------------
# Teardown
# -------------------------------------------------------------

def close_db(error=None):
    """
    Close the database connection at the end of the request.
    Registered with app.teardown_appcontext so Flask calls this
    automatically after every request (and during app shutdown).
    The `error` parameter is provided by Flask; we do not use it
    but must accept it.
    """
    db = g.pop('db', None)
    if db is not None:
        db.close()


# -------------------------------------------------------------
# Convenience query helpers
# All helpers use parameterised statements only.
# String interpolation into SQL is never used.
# -------------------------------------------------------------

def query_db(query, args=(), one=False):
    """
    Execute a SELECT query and return rows as sqlite3.Row objects.

    Parameters
    ----------
    query : str
        Parameterised SQL query (use ? placeholders).
    args : tuple
        Values to bind to the query placeholders.
    one : bool
        If True, return a single row or None.
        If False (default), return a list of rows.

    Returns
    -------
    sqlite3.Row | list[sqlite3.Row] | None
    """
    cur = get_db().execute(query, args)
    rv  = cur.fetchall()
    cur.close()
    return (rv[0] if rv else None) if one else rv


def execute_db(query, args=()):
    """
    Execute an INSERT / UPDATE / DELETE statement.

    Parameters
    ----------
    query : str
        Parameterised SQL statement (use ? placeholders).
    args : tuple
        Values to bind to the statement placeholders.

    Returns
    -------
    int
        lastrowid of the executed statement (useful for INSERTs).
    """
    db  = get_db()
    cur = db.execute(query, args)
    db.commit()
    return cur.lastrowid


def executemany_db(query, args_list):
    """
    Execute a parameterised statement for each item in args_list.
    Used for bulk inserts (e.g. importing many highlights at once).

    Parameters
    ----------
    query : str
        Parameterised SQL statement (use ? placeholders).
    args_list : list[tuple]
        List of value tuples, one per execution.
    """
    db = get_db()
    db.executemany(query, args_list)
    db.commit()
