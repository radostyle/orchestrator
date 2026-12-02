import os
import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "design" / "orchestrator.sql"
POSTGRES_SCHEMA = Path(__file__).resolve().parents[1] / "design" / "postgres.sql"
DEFAULT_POSTGRES = "postgresql://orch:orch@127.0.0.1:5432/orch"


class IntegrityError(Exception):
    pass


class Row(dict):
    def __iter__(self):
        return iter(self.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def _row(item):
    return item if isinstance(item, Row) else Row(item)


class _Result:
    def __init__(self, rows, lastrowid=None, rowcount=-1):
        self._rows = [_row(row) for row in rows]
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Sqlite:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def execute(self, sql, params=()):
        try:
            cur = self._conn.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            raise IntegrityError(str(exc)) from exc
        rows = [dict(row) for row in cur.fetchall()] if cur.description else []
        return _Result(rows, cur.lastrowid, cur.rowcount)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


class _Postgres:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        import psycopg

        try:
            cur = self._conn.execute(sql.replace("?", "%s"), params)
        except psycopg.Error as exc:
            if _integrity(exc):
                raise IntegrityError(str(exc)) from exc
            raise
        rows = [dict(row) for row in cur.fetchall()] if cur.description else []
        return _Result(rows, None, cur.rowcount)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def connect(target=":memory:"):
    if os.environ.get("ORCH_TEST_POSTGRES") == "1":
        target = os.environ.get("ORCH_TEST_DATABASE_URL", DEFAULT_POSTGRES)
    if _is_postgres(target):
        return _connect_postgres(str(target))
    return _connect_sqlite(target)


def _is_postgres(target) -> bool:
    return str(target).startswith(("postgres://", "postgresql://"))


def _integrity(exc) -> bool:
    sqlstate = getattr(exc, "sqlstate", "") or ""
    return sqlstate.startswith("23") or sqlstate == "P0001"


def _connect_sqlite(path) -> _Sqlite:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'runs'"
    ).fetchone()
    if exists is None:
        conn.executescript(SCHEMA_PATH.read_text())
        conn.execute("PRAGMA foreign_keys = ON")
        conn.commit()
    else:
        _widen_attempts(conn)
        _refresh_metrics(conn)
    return _Sqlite(conn)


def _connect_postgres(url: str) -> _Postgres:
    import psycopg
    from psycopg.rows import dict_row

    conn = psycopg.connect(url, connect_timeout=3, row_factory=dict_row)
    exists = conn.execute("SELECT to_regclass('public.runs') AS name").fetchone()
    if exists is None or exists["name"] is None:
        for statement in _statements(POSTGRES_SCHEMA.read_text()):
            conn.execute(statement)
        conn.commit()
    return _Postgres(conn)


def _statements(script: str) -> list[str]:
    parts = []
    buf = []
    dollar = False
    i = 0
    while i < len(script):
        if script.startswith("$$", i):
            dollar = not dollar
            buf.append("$$")
            i += 2
            continue
        if script[i] == ";" and not dollar:
            statement = "".join(buf).strip()
            if statement:
                parts.append(statement)
            buf = []
            i += 1
            continue
        buf.append(script[i])
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _refresh_metrics(conn: sqlite3.Connection) -> None:
    sql = SCHEMA_PATH.read_text()
    start = sql.index("CREATE VIEW run_metrics AS")
    end = sql.index("CREATE VIEW node_recovery AS")
    conn.execute("DROP VIEW IF EXISTS run_metrics")
    conn.executescript(sql[start:end])
    conn.commit()


def _widen_attempts(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'nodes'").fetchone()
    if row is None or "BETWEEN 1 AND 30" in row["sql"]:
        return
    widened = row["sql"].replace("BETWEEN 1 AND 3", "BETWEEN 1 AND 30").replace(
        "BETWEEN 1 AND 6", "BETWEEN 1 AND 30"
    )
    if widened == row["sql"]:
        return
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("ALTER TABLE nodes RENAME TO nodes_old")
    conn.execute(widened)
    conn.execute("INSERT INTO nodes SELECT * FROM nodes_old")
    conn.execute("DROP TABLE nodes_old")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.commit()
