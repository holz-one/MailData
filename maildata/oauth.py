"""
MailData OAuth 2.0 Authentication Engine
Supports Modern Authentication (OAuth 2.0 / SASL XOAUTH2) for Microsoft Hotmail/Outlook.
Uses Microsoft Device Code Flow (RFC 8628) with public client authorization.
"""

import time
import requests
from maildata.config import get_configured_accounts, save_account
from maildata.db import save_account_record

# Official Mozilla Thunderbird Microsoft Client ID (Authorized for personal and commercial IMAP)
MICROSOFT_CLIENT_ID = "9e5f94bc-e8a4-4e73-b8be-63364c29d753"

# Scopes required for IMAP SASL XOAUTH2 and offline refresh
MICROSOFT_SCOPES = [
    "https://outlook.office.com/IMAP.AccessAsUser.All",
    "offline_access"
]

DEVICE_CODE_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/devicecode"
TOKEN_URL = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"


def initiate_microsoft_device_code(client_id: str | None = None) -> dict:
    """
    Initiates the OAuth2 Device Authorization Grant flow for a personal Microsoft account.
    Returns user_code, verification_uri, device_code, interval, and expires_in.
    """
    cid = client_id or MICROSOFT_CLIENT_ID
    payload = {
        "client_id": cid,
        "scope": " ".join(MICROSOFT_SCOPES)
    }
    resp = requests.post(DEVICE_CODE_URL, data=payload, timeout=15)
    if resp.status_code != 200:
        raise RuntimeError(f"Microsoft OAuth initiation failed ({resp.status_code}): {resp.text}")
    
    data = resp.json()
    return {
        "user_code": data.get("user_code"),
        "device_code": data.get("device_code"),
        "verification_uri": data.get("verification_uri", "https://www.microsoft.com/link"),
        "expires_in": data.get("expires_in", 900),
        "interval": data.get("interval", 5),
        "message": data.get("message", f"Go to {data.get('verification_uri')} and enter {data.get('user_code')}")
    }


def poll_microsoft_device_token(device_code: str, client_id: str | None = None) -> dict:
    """
    Polls Microsoft's OAuth2 token endpoint to check if the user has authenticated in their browser.
    Returns status: 'pending', 'success', 'declined', 'expired', or 'error'.
    """
    cid = client_id or MICROSOFT_CLIENT_ID
    payload = {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "client_id": cid,
        "device_code": device_code
    }
    resp = requests.post(TOKEN_URL, data=payload, timeout=15)
    data = resp.json()

    if resp.status_code == 200:
        expires_in = int(data.get("expires_in", 3600))
        return {
            "status": "success",
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", ""),
            "expires_in": expires_in,
            "expires_at": time.time() + expires_in,
            "client_id": cid,
        }

    error = data.get("error", "unknown_error")
    if error == "authorization_pending":
        return {"status": "pending"}
    elif error == "authorization_declined":
        return {"status": "declined", "error": "Authorization was declined in browser."}
    elif error == "expired_token":
        return {"status": "expired", "error": "Device verification code expired. Please restart login."}
    else:
        return {"status": "error", "error": data.get("error_description", error)}


def refresh_microsoft_token(refresh_token: str, client_id: str | None = None) -> dict:
    """
    Uses an OAuth2 refresh token to acquire a fresh access token for IMAP.
    """
    cid = client_id or MICROSOFT_CLIENT_ID
    payload = {
        "grant_type": "refresh_token",
        "client_id": cid,
        "refresh_token": refresh_token,
        "scope": " ".join(MICROSOFT_SCOPES)
    }
    resp = requests.post(TOKEN_URL, data=payload, timeout=15)
    data = resp.json()

    if resp.status_code == 200:
        expires_in = int(data.get("expires_in", 3600))
        return {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", refresh_token),
            "expires_in": expires_in,
            "expires_at": time.time() + expires_in,
            "client_id": cid
        }
    raise RuntimeError(f"Failed to refresh OAuth token ({resp.status_code}): {data.get('error_description', resp.text)}")


def build_xoauth2_string(username: str, access_token: str) -> str:
    """
    Constructs the RFC SASL XOAUTH2 byte string format:
    user={email}\x01auth=Bearer {token}\x01\x01
    """
    return f"user={username}\x01auth=Bearer {access_token}\x01\x01"


def get_valid_access_token(account: dict) -> str:
    """
    Returns a valid access token for the given account.
    If the current access token is expired or close to expiry (within 120s),
    it is automatically refreshed and persisted back to accounts.json and DuckDB.
    """
    oauth_data = account.get("oauth2")
    if not oauth_data or not isinstance(oauth_data, dict):
        raise ValueError(f"Account '{account.get('id')}' is not configured with OAuth 2.0 tokens.")

    access_token = oauth_data.get("access_token")
    expires_at = float(oauth_data.get("expires_at", 0))
    refresh_tok = oauth_data.get("refresh_token")
    client_id = oauth_data.get("client_id") or MICROSOFT_CLIENT_ID

    # Check if access token is still valid (with 2-minute safety window)
    if access_token and time.time() < (expires_at - 120):
        return access_token

    # Token is expired or missing, try refresh
    if not refresh_tok:
        raise ValueError(f"OAuth token expired for '{account.get('id')}' and no refresh token is present.")

    new_tokens = refresh_microsoft_token(refresh_tok, client_id)
    oauth_data.update(new_tokens)
    account["oauth2"] = oauth_data

    # Persist updated token
    save_account(account)
    save_account_record(account)

    return new_tokens["access_token"]


def save_account_oauth_tokens(account_id: str, token_data: dict) -> dict:
    """
    Attaches OAuth2 tokens to a configured account, switches auth_type to 'oauth2',
    and persists updates to both accounts.json and DuckDB.
    """
    accounts = get_configured_accounts()
    acc = next((a for a in accounts if a.get("id") == account_id), None)
    if not acc:
        raise ValueError(f"Account '{account_id}' not found.")

    acc["auth_type"] = "oauth2"
    acc["oauth2"] = token_data
    acc["status"] = "oauth2_connected"

    save_account(acc)
    save_account_record(acc)
    return acc
