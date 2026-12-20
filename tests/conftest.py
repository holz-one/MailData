"""
Tests never touch real mail, accounts or databases, nor a mail or DuckLakeHouse server.
Everything MailData reads and writes is in a temporary folder, chosen before maildata is imported.
"""

import os
import tempfile

_home = tempfile.TemporaryDirectory(prefix="maildata-tests-")
for _name in [n for n in os.environ if n.startswith(("DUCKLAKE_", "ICLOUD_", "GMAIL_", "HOTMAIL_", "DUCKDB_"))]:
    del os.environ[_name]
os.environ["MAILDATA_HOME"] = _home.name
os.environ["MAILDATA_DATABASE"] = "duckdb"
os.environ["DUCKLAKE_BASE_URL"] = "http://127.0.0.1:9"
os.environ["OLLAMA_HOST"] = "http://127.0.0.1:9"
os.environ["EMBEDDING_PROVIDER"] = "none"
os.environ["FLASK_DEBUG"] = "false"
