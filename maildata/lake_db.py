"""
MailData's database inside DuckLakeHouse, for setups with more than one user.

LakeConnection offers the part of DuckDB's Python connection that MailData uses, so the same SQL runs
against the local file or the shared DuckLake. Every statement is its own transaction on the server:
temporary tables, BEGIN and COMMIT don't carry over from one call to the next.
"""

import hashlib
import os
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import duckdb

from maildata import config

MAX_ROWS = 100_000

_CONVERT = {"TIMESTAMP": datetime.fromisoformat, "TIMESTAMP WITH TIME ZONE": datetime.fromisoformat, "DATE": date.fromisoformat}
_ready_lock = threading.Lock()
_ready = False


class LakeError(RuntimeError):
    """The shared database refused a statement or could not be reached."""


class LakeConnection:
    def __init__(self, client=None):
        self.client = client or config.get_ducklake_client(timeout=300)
        self.description: Optional[List[tuple]] = None
        self._rows: List[tuple] = []

    def execute(self, sql: str, params: Optional[Sequence[Any]] = None) -> "LakeConnection":
        values = [v.isoformat() if isinstance(v, (date, datetime)) else v for v in params or []]
        result = self.client.query(
            sql, params=values or None, project_id=config.DUCKLAKE_DATABASE_PROJECT, max_rows=MAX_ROWS
        )
        if result.status != "success":
            raise LakeError(f"DuckLake at {config.DUCKLAKE_BASE_URL}: {result.error or 'no valid answer'}")
        if "truncated" not in result.raw:
            raise LakeError(f"The DuckLakeHouse server at {config.DUCKLAKE_BASE_URL} must be updated first")
        if result.truncated:
            raise LakeError(f"The result has more rows than the server returns at once ({result.row_count:,})")
        self.description = [(name, kind) for name, kind in zip(result.columns, result.types)]
        convert = [(i, _CONVERT[kind]) for i, kind in enumerate(result.types) if kind in _CONVERT]
        for row in result.rows if convert else []:
            for i, func in convert:
                row[i] = func(row[i]) if row[i] is not None else None
        self._rows = [tuple(row) for row in result.rows]
        return self

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> "LakeConnection":
        """One request per row. Use maildata.db.upsert or update_rows for anything but a handful."""
        for row in rows:
            self.execute(sql, row)
        return self

    def fetchone(self) -> Optional[tuple]:
        return self._rows.pop(0) if self._rows else None

    def fetchall(self) -> List[tuple]:
        rows, self._rows = self._rows, []
        return rows

    def close(self) -> None:
        self._rows = []

    def __enter__(self) -> "LakeConnection":
        return self

    def __exit__(self, *_) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Setting up
# ---------------------------------------------------------------------------
def _existing_tables(con: LakeConnection) -> Dict[str, int]:
    """Row count of each of MailData's tables that is already in the shared database."""
    from maildata.db import TABLES

    # Asked without the project, which may not exist yet
    result = con.client.query(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = 'silver' AND schema_name = ?",
        params=[config.DUCKLAKE_DATABASE_PROJECT],
    )
    if result.status != "success":
        raise LakeError(f"DuckLake at {config.DUCKLAKE_BASE_URL}: {result.error or 'no valid answer'}")
    found = [r[0] for r in result.rows if r[0] in TABLES]
    return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in found}


def create_tables(con: Optional[LakeConnection] = None) -> Dict[str, int]:
    """Creates the project and whichever tables are missing. Returns the rows in those that existed."""
    from maildata.db import TABLES, create_table_sql

    con = con or LakeConnection()
    found = _existing_tables(con)
    if len(found) < len(TABLES):
        created = con.client.create_project(
            config.DUCKLAKE_DATABASE_PROJECT, "MailBoxData", "Mail files and tables of the MailData app"
        )
        if created.get("status") != "success":
            raise LakeError(f"Could not create project {config.DUCKLAKE_DATABASE_PROJECT}: {created.get('error')}")
        for table in TABLES:
            if table not in found:
                con.execute(create_table_sql(table, lake=True))
    return found


def ensure_ready(setup: Callable[[LakeConnection], None]) -> None:
    """Creates the tables and runs setup, the first time this process needs the shared database."""
    global _ready
    with _ready_lock:
        if not _ready:
            con = LakeConnection()
            create_tables(con)
            setup(con)
            _ready = True


# ---------------------------------------------------------------------------
# Copying the local database
# ---------------------------------------------------------------------------
def _fingerprint_sql(table: str) -> str:
    """Row count and an order-independent checksum over every column."""
    from maildata.db import TABLES

    parts = []
    for name, (kind, _) in TABLES[table].items():
        value = f'"{name}"::{"FLOAT[]" if kind.startswith("FLOAT[") else kind}::VARCHAR'
        parts.append(f"coalesce(md5({value}), '-')")
    return f"SELECT count(*), coalesce(bit_xor(md5_number(concat({', '.join(parts)}))), 0)::VARCHAR FROM {table}"


def copy_local_database(replace: bool = False, progress: Optional[Callable[[str], None]] = None) -> Dict[str, int]:
    """
    Copies every table of the local database to DuckLake, then compares each one by checksum.

    The local file is only read. It is kept open for writing meanwhile, so that another
    MailData process can't add mail to it that would then be missing from the copy.
    Returns the number of rows per table.
    """
    from maildata.db import TABLES

    say = progress or (lambda _: None)
    try:
        local = duckdb.connect(config.DB_FILE)
    except duckdb.Error as exc:
        raise LakeError(f"The local database is in use. Stop MailData first. ({exc})") from exc
    with local:
        local.execute("SET enable_progress_bar = false")
        con = LakeConnection()
        found = create_tables(con)
        filled = {t: n for t, n in found.items() if n}
        if filled and not replace:
            raise LakeError(
                "The shared database already has data (" + ", ".join(f"{t}: {n:,}" for t, n in filled.items())
                + "). Use --replace to overwrite it with the local one."
            )
        present = {r[0] for r in local.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
        copied = {}
        with tempfile.TemporaryDirectory(prefix="maildata-") as tmp:
            for table in TABLES:
                if filled.get(table):
                    con.execute(f"DELETE FROM {table}")
                if table not in present:
                    copied[table] = 0
                    continue
                want = local.execute(_fingerprint_sql(table)).fetchone()
                say(f"Copying {table}: {want[0]:,} rows")
                if want[0]:
                    file = Path(tmp) / f"{table}.parquet"
                    columns = ", ".join(
                        f'"{c}"::FLOAT[] AS "{c}"' if kind.startswith("FLOAT[") else f'"{c}"'
                        for c, (kind, _) in TABLES[table].items()
                    )
                    local.execute(f"COPY (SELECT {columns} FROM {table}) TO '{file}' (FORMAT parquet, COMPRESSION zstd)")
                    sent = con.client.upload_table_file(
                        table, str(file), mode="append", project_id=config.DUCKLAKE_DATABASE_PROJECT
                    )
                    file.unlink()
                    if sent.get("status") != "success":
                        raise LakeError(f"Copying {table} failed: {sent.get('error')}")
                got = con.execute(_fingerprint_sql(table)).fetchone()
                if got != want:
                    raise LakeError(f"{table} differs after copying (rows: {want[0]:,} here, {got[0]:,} there)")
                copied[table] = want[0]
        say("Every table matches the local one")
    return copied


def use_database(kind: str, env_file: Optional[Path] = None) -> None:
    """Sets MAILDATA_DATABASE in .env, leaving every other line as it is."""
    if kind not in config.DATABASE_KINDS:
        raise ValueError(f"Unknown database '{kind}'")
    env_file = env_file or config.BASE_DIR / ".env"
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    setting = f"MAILDATA_DATABASE={kind}"
    matches = [i for i, line in enumerate(lines) if line.replace("export ", "", 1).split("=")[0].strip() == "MAILDATA_DATABASE"]
    if matches:
        lines[matches[-1]] = setting
    else:
        lines.append(setting)
    tmp = env_file.with_name(f".env.{hashlib.sha256(os.urandom(8)).hexdigest()[:8]}.tmp")
    mode = env_file.stat().st_mode & 0o777 if env_file.exists() else 0o600
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n")
    os.replace(tmp, env_file)
