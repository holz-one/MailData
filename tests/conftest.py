"""Tests never touch the real mail database or a DuckLakeHouse server, whatever .env says."""

import os
import tempfile

_tmp = tempfile.TemporaryDirectory(prefix="maildata-tests-")
os.environ["MAILDATA_DATABASE"] = "duckdb"
os.environ["DUCKDB_PATH"] = os.path.join(_tmp.name, "emails.duckdb")
os.environ["DUCKLAKE_BASE_URL"] = "http://127.0.0.1:9"
