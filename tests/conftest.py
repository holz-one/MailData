"""Shared test setup.

maildata.config reads DUCKDB_PATH at import time, so point it at a throwaway
database before any maildata module is imported. Tests never touch the real
databases/emails.duckdb.
"""

import os
import tempfile
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="maildata-tests-"))
os.environ["DUCKDB_PATH"] = str(_TMP_DIR / "test_emails.duckdb")
os.environ.setdefault("EMBEDDING_PROVIDER", "none")
os.environ.setdefault("FLASK_DEBUG", "false")
