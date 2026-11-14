"""
Backward-compatibility alias module.
Redirects 'import app' to the renamed 'maildata' package.
"""
import sys
import importlib

import maildata
from maildata import create_app

# Register maildata as app in sys.modules
sys.modules["app"] = maildata

for mod_name in [
    "config", "db", "embeddings", "parser", "imap_client", 
    "scam_detector", "threading_engine", "archiver", "dedup", 
    "migrator", "job_queue"
]:
    try:
        mod = importlib.import_module(f"maildata.{mod_name}")
        sys.modules[f"app.{mod_name}"] = mod
    except Exception:
        pass
