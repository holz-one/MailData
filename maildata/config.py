import os
import json
from pathlib import Path
from dotenv import load_dotenv

# Load .env file if present
# MAILDATA_HOME: another folder for .env, accounts.json, databases and mail. The tests use it.
BASE_DIR = Path(os.getenv("MAILDATA_HOME") or Path(__file__).resolve().parent.parent)
load_dotenv(BASE_DIR / ".env")

DATABASES_DIR = BASE_DIR / "databases"
DATABASES_DIR.mkdir(parents=True, exist_ok=True)

raw_duckdb_path = os.getenv("DUCKDB_PATH", "databases/emails.duckdb").strip()
if os.path.isabs(raw_duckdb_path):
    DB_FILE = raw_duckdb_path
else:
    DB_FILE = str((BASE_DIR / raw_duckdb_path).resolve())

# Which database MailData works in:
#   duckdb   - the local file above, for one user
#   ducklake - shared tables in DuckLakeHouse, for any number of users
DATABASE_KINDS = ("duckdb", "ducklake")
DATABASE = os.getenv("MAILDATA_DATABASE", "duckdb").strip().lower()
if DATABASE not in DATABASE_KINDS:
    raise ValueError(f"MAILDATA_DATABASE must be one of {', '.join(DATABASE_KINDS)}, not '{DATABASE}'")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Embedding configuration
# Provider options: "ollama" (local embeddinggemma-2), "gemini" (cloud API), "auto" (prefer local ollama, fallback to gemini)
EMBEDDING_PROVIDER = os.getenv("EMBEDDING_PROVIDER", "auto").lower()
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
LOCAL_EMBEDDING_MODEL = os.getenv("LOCAL_EMBEDDING_MODEL", "embeddinggemma-2")

# Flask configuration
FLASK_HOST = os.getenv("FLASK_HOST", "127.0.0.1")
FLASK_PORT = int(os.getenv("FLASK_PORT", 5000))
FLASK_DEBUG = os.getenv("FLASK_DEBUG", "True").lower() in ("true", "1", "yes")
SECRET_KEY = os.getenv("SECRET_KEY", "maildata-local-secret-key-change-in-prod")

# DuckLake Analytical Lakehouse & Warehouse Configuration
DUCKLAKE_BASE_URL = os.getenv("DUCKLAKE_BASE_URL", "https://ducklake.lab.holz.one").rstrip("/")
DUCKLAKE_PROJECT = os.getenv("DUCKLAKE_PROJECT", "mailboxdata")
# Project for the live tables: the same one, so that all of MailData is in one place
DUCKLAKE_DATABASE_PROJECT = os.getenv("DUCKLAKE_DATABASE_PROJECT", DUCKLAKE_PROJECT)
# Created in DuckLakeHouse under Settings > Application API keys
DUCKLAKE_API_KEY = os.getenv("DUCKLAKE_API_KEY", "").strip()


def get_ducklake_client(timeout: int = 45):
    """Returns a configured DuckLakeClient pointing to the DuckLake analytical service."""
    try:
        from ducklake_client import DuckLakeClient
    except ImportError:
        import sys
        if str(BASE_DIR) not in sys.path:
            sys.path.insert(0, str(BASE_DIR))
        from ducklake_client import DuckLakeClient
    return DuckLakeClient(base_url=DUCKLAKE_BASE_URL, project=DUCKLAKE_PROJECT, timeout=timeout, api_key=DUCKLAKE_API_KEY or None)


# Predefined IMAP providers
PROVIDER_PRESETS = {
    "icloud": {
        "name": "iCloud / .Mac / .Me",
        "host": "imap.mail.me.com",
        "port": 993,
        "ssl": True,
        "default_folders": ["INBOX", "Junk", "Archive"],
    },
    "gmail": {
        "name": "Gmail",
        "host": "imap.gmail.com",
        "port": 993,
        "ssl": True,
        "default_folders": ["INBOX", "[Gmail]/Spam", "[Gmail]/All Mail"],
    },
    "hotmail": {
        "name": "Hotmail / Outlook",
        "host": "outlook.office365.com",
        "port": 993,
        "ssl": True,
        "auth_type": "oauth2",
        "default_folders": ["Inbox", "Junk", "Archive"],
    },
    "custom": {
        "name": "Custom IMAP",
        "host": "",
        "port": 993,
        "ssl": True,
        "default_folders": ["INBOX"],
    }
}

ACCOUNTS_CONFIG_PATH = BASE_DIR / "accounts.json"


def is_valid_credential(user: str, pwd: str = "", oauth2: dict = None, auth_type: str = "password") -> bool:
    """Verifies that an account has genuine credentials (password or OAuth2 token)."""
    if not user:
        return False
    u = user.strip().lower()
    
    # Reject dummy placeholders from template configs
    dummy_markers = ["your_username", "your_email", "example.com", "user@domain"]
    if any(dm in u for dm in dummy_markers):
        return False
    if "@" not in u:
        return False

    # OAuth2 accounts do not require a password
    if auth_type == "oauth2" or (oauth2 and isinstance(oauth2, dict) and (oauth2.get("access_token") or oauth2.get("refresh_token"))):
        return True

    if not pwd:
        return False
    p = pwd.strip().lower()
    if any(dm in p for dm in ["xxxx-xxxx", "your_password", "password_or_app_password"]):
        return False
    return len(p) >= 4


def get_configured_accounts() -> list[dict]:
    """
    Returns list of genuine configured accounts with real credentials.
    Filters out unconfigured template placeholders and eliminates duplicates.
    """
    accounts = []
    seen_usernames = set()
    
    # 1. Load from accounts.json if present
    if ACCOUNTS_CONFIG_PATH.is_file():
        try:
            with open(ACCOUNTS_CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    for a in data:
                        u = (a.get("username") or "").strip().lower()
                        p = (a.get("password") or "").strip()
                        oauth2 = a.get("oauth2")
                        auth_type = a.get("auth_type", "password")
                        if is_valid_credential(u, p, oauth2=oauth2, auth_type=auth_type) and u not in seen_usernames:
                            accounts.append(a)
                            seen_usernames.add(u)
        except Exception:
            pass

    # 2. Check environment variables for standard presets
    env_presets = [
        ("icloud", "ICLOUD_USER", "ICLOUD_PASS", "iCloud (.Mac)", "imap.mail.me.com"),
        ("gmail", "GMAIL_USER", "GMAIL_PASS", "Gmail", "imap.gmail.com"),
        ("hotmail", "HOTMAIL_USER", "HOTMAIL_PASS", "Hotmail / Outlook", "outlook.office365.com"),
    ]

    for provider, user_var, pass_var, display_name, default_host in env_presets:
        user = os.getenv(user_var, "").strip()
        pwd = os.getenv(pass_var, "").strip()
        u_norm = user.lower()

        if is_valid_credential(user, pwd) and u_norm not in seen_usernames:
            acc_id = f"{provider}_{u_norm.replace('@', '_').replace('.', '_')}"
            accounts.append({
                "id": acc_id,
                "name": display_name,
                "provider": provider,
                "host": default_host,
                "port": 993,
                "ssl": True,
                "username": user,
                "password": pwd,
                "folders": PROVIDER_PRESETS.get(provider, {}).get("default_folders", ["INBOX"]),
            })
            seen_usernames.add(u_norm)

    return accounts


def save_account(account_data: dict) -> None:
    """Save or update an account definition in accounts.json."""
    accounts = []
    if ACCOUNTS_CONFIG_PATH.is_file():
        try:
            with open(ACCOUNTS_CONFIG_PATH, "r", encoding="utf-8") as f:
                accounts = json.load(f)
        except Exception:
            accounts = []

    # Update if exists, or append
    acc_id = account_data.get("id") or account_data.get("username")
    account_data["id"] = acc_id
    idx = next((i for i, a in enumerate(accounts) if a.get("id") == acc_id), None)
    if idx is not None:
        accounts[idx] = account_data
    else:
        accounts.append(account_data)

    with open(ACCOUNTS_CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(accounts, f, indent=2)
