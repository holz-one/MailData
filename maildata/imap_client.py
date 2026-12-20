import email
import imaplib
import re
import ssl
from datetime import datetime
from maildata.db import get_db, save_account_record
from maildata.config import PROVIDER_PRESETS


class IMAPSyncClient:
    def __init__(self, account: dict):
        self.account = account
        self.host = account.get("host")
        self.port = int(account.get("port", 993))
        self.ssl_enabled = bool(account.get("ssl", True))
        self.username = account.get("username", "")
        self.password = account.get("password", "")
        self.provider = account.get("provider", "custom")
        self.client: imaplib.IMAP4 | imaplib.IMAP4_SSL | None = None
        self._trash: str | None = None
        self.new_ids: list[str] = []  # what sync_folder() added

    def connect(self) -> tuple[bool, str]:
        """Establishes SSL IMAP connection and logs in via Password or OAuth 2.0 (XOAUTH2)."""
        try:
            if not self.host or not self.username:
                return False, "Missing host or username"

            oauth_data = self.account.get("oauth2")
            has_oauth = bool(
                self.account.get("auth_type") == "oauth2"
                or (oauth_data and isinstance(oauth_data, dict) and (oauth_data.get("access_token") or oauth_data.get("refresh_token")))
            )

            # Microsoft completely disallows Basic Auth on consumer mailboxes
            if self.provider in ("hotmail", "outlook"):
                if not (oauth_data and isinstance(oauth_data, dict) and (oauth_data.get("access_token") or oauth_data.get("refresh_token"))):
                    return False, "Microsoft has disabled Basic Auth. Please click 'Authorize with Microsoft (OAuth 2.0)' to connect."
                has_oauth = True

            if not has_oauth and not self.password:
                return False, "Missing password (or OAuth 2.0 authorization)"

            if self.ssl_enabled:
                context = ssl.create_default_context()
                self.client = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=context)
            else:
                self.client = imaplib.IMAP4(self.host, self.port)

            if has_oauth:
                from maildata.oauth import get_valid_access_token, build_xoauth2_string
                try:
                    token = get_valid_access_token(self.account)
                except Exception as ex:
                    return False, f"OAuth 2.0 token error: {ex}. Please re-authenticate."

                auth_string = build_xoauth2_string(self.username, token)
                sent = False

                def xoauth2_callback(response):
                    nonlocal sent
                    if not sent:
                        sent = True
                        return auth_string
                    return None

                self.client.authenticate("XOAUTH2", xoauth2_callback)
                return True, "Connected and authenticated successfully via OAuth 2.0 (XOAUTH2)"
            else:
                self.client.login(self.username, self.password)
                return True, "Connected and authenticated successfully"
        except imaplib.IMAP4.error as e:
            err_msg = str(e)
            hint = ""
            if self.provider == "icloud":
                hint = " (iCloud requires an App-Specific Password from appleid.apple.com)"
            elif self.provider == "gmail":
                hint = " (Gmail requires 2-Step Verification + an App Password from myaccount.google.com)"
            elif self.provider == "hotmail":
                if "basic authentication is disabled" in err_msg.lower():
                    hint = " (Microsoft has disabled Basic Auth & App Passwords. Please click 'Authorize with Microsoft (OAuth 2.0)' to connect.)"
                else:
                    hint = " (Outlook/Hotmail requires Modern Authentication / OAuth 2.0)"
            return False, f"Authentication failed: {err_msg}{hint}"
        except Exception as e:
            return False, f"Connection error: {str(e)}"

    def delete_uid(self, uid: str) -> bool:
        """
        Permanently deletes one message from the open folder, and nothing else.

        Uses the UID because message numbers shift after each deletion. Returns False if the server
        did not confirm it, or if it can only expunge the whole folder and that would also remove
        other messages marked as deleted; this message is then only marked as deleted.
        """
        status, _ = self.client.uid("STORE", uid, "+FLAGS.SILENT", "(\\Deleted)")
        if status != "OK":
            return False
        if "UIDPLUS" in self.client.capabilities:
            return self.client.uid("EXPUNGE", uid)[0] == "OK"
        status, found = self.client.uid("SEARCH", None, "DELETED")
        if status != "OK" or not found or (found[0] or b"").split() != [uid.encode()]:
            return False
        return self.client.expunge()[0] == "OK"

    def trash_folder(self) -> str:
        """The server's own Trash folder, or "" if it has none that can be recognised."""
        if self._trash is None:
            names, marked = [], ""
            status, lines = self.client.list()
            for line in lines if status == "OK" else []:
                line = line.decode(errors="ignore") if isinstance(line, bytes) else str(line)
                match = re.match(r'\((.*?)\)\s+(?:"[^"]*"|NIL)\s+"?(.*?)"?$', line)
                if match:
                    names.append(match[2])
                    marked = marked or (match[2] if "\\trash" in match[1].lower().split() else "")
            likely = [n for want in ("[gmail]/trash", "deleted messages", "deleted items", "deleted", "trash") for n in names if n.lower() == want]
            self._trash = marked or next(iter(likely), "")
        return self._trash

    def move_to_trash(self, uids: list[str]) -> int:
        """
        Moves messages of the open folder to Trash, and nothing else. Returns how many the server confirmed.
        Raises if there is no Trash folder: nothing is ever erased instead.
        """
        trash = self.trash_folder()
        if not trash:
            raise OSError("this mail server has no Trash folder")
        wanted = ",".join(uids)
        capabilities = {str(c).upper() for c in self.client.capabilities}
        if "MOVE" in capabilities:
            status, _ = self.client.uid("MOVE", wanted, f'"{trash}"')
            if status != "OK":
                raise OSError("the server refused to move the messages to Trash")
        else:
            if "UIDPLUS" not in capabilities:  # it can only erase everything marked as deleted, also what others marked
                status, found = self.client.uid("SEARCH", None, "DELETED")
                if status != "OK" or (found and found[0]):
                    return 0
            status, _ = self.client.uid("COPY", wanted, f'"{trash}"')
            if status != "OK":
                raise OSError("the server refused to copy the messages to Trash")
            for uid in uids:
                self.delete_uid(uid)
        status, found = self.client.uid("SEARCH", None, "ALL")
        if status != "OK":
            return 0
        left = set((found[0] or b"").decode().split()) if found else set()
        return sum(1 for uid in uids if uid not in left)

    def message_ids(self, uids: list[str]) -> dict[str, str]:
        """{uid: Message-ID} of messages in the open folder, without marking them as read."""
        from maildata.mail_store import clean_id

        found = {}
        for i in range(0, len(uids), 500):
            status, data = self.client.uid("FETCH", ",".join(uids[i:i + 500]), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            for item in data if status == "OK" else []:
                uid = re.search(rb"UID (\d+)", item[0]) if isinstance(item, tuple) else None
                if uid:
                    found[uid[1].decode()] = clean_id(email.message_from_bytes(item[1] or b"").get("Message-ID"))
        return found

    def disconnect(self) -> None:
        """Logs out. Not close(): that permanently removes every message marked as deleted in the open folder."""
        if self.client:
            try:
                self.client.logout()
            except Exception:
                pass
            self.client = None

    def list_folders(self) -> list[str]:
        """Lists available mail folders/mailboxes."""
        if not self.client:
            ok, msg = self.connect()
            if not ok:
                raise ConnectionError(msg)

        status, folder_data = self.client.list()
        if status != "OK":
            return []

        folders = []
        for f in folder_data:
            if isinstance(f, bytes):
                f = f.decode(errors="ignore")
            # Parse folder name from format: '(\\HasNoChildren) "/" "INBOX"'
            parts = f.split(' "/" ')
            if len(parts) == 2:
                folder_name = parts[1].strip('"').strip()
                folders.append(folder_name)
            else:
                folders.append(f)
        return folders

    def get_folder_stats(self) -> list[dict]:
        """
        Retrieves live message counts and unread counts for all mail folders via IMAP STATUS.
        """
        import re

        if not self.client:
            ok, msg = self.connect()
            if not ok:
                raise ConnectionError(msg)

        raw_folders = self.list_folders()
        results = []

        priority = {
            'inbox': 0, 'junk': 1, 'spam': 1, 'drafts': 2, 
            'sent': 3, 'sent messages': 3, 'archive': 4, 
            'trash': 5, 'deleted messages': 5
        }

        for f in raw_folders:
            messages = 0
            unseen = 0
            try:
                status, data = self.client.status(f'"{f}"', "(MESSAGES UNSEEN)")
                if status == "OK" and data:
                    resp = data[0].decode(errors="ignore") if isinstance(data[0], bytes) else str(data[0])
                    m_match = re.search(r"MESSAGES\s+(\d+)", resp)
                    u_match = re.search(r"UNSEEN\s+(\d+)", resp)
                    if m_match:
                        messages = int(m_match.group(1))
                    if u_match:
                        unseen = int(u_match.group(1))
                else:
                    s_stat, s_cnt = self.client.select(f'"{f}"', readonly=True)
                    if s_stat == "OK" and s_cnt and s_cnt[0]:
                        messages = int(s_cnt[0].decode())
            except Exception:
                pass

            results.append({
                "folder": f,
                "messages": messages,
                "unseen": unseen
            })

        def sort_key(item):
            name = item["folder"].lower()
            p = priority.get(name, 10)
            return (p, 0 if item["messages"] > 0 else 1, item["folder"])

        return sorted(results, key=sort_key)

    def sync_folder(self, folder: str, max_emails: int = 50) -> tuple[int, str]:
        """Saves the newest messages of a folder that are not stored yet. Nothing changes on the server."""
        from maildata import mail_store

        totals = mail_store.new_totals()
        try:
            if not self.client:
                ok, msg = self.connect()
                if not ok:
                    return 0, msg
            uids = self.open_uids(folder)
            if uids is None:
                return 0, f"Could not select folder '{folder}'"
            if not uids:
                return 0, f"No messages found in '{folder}'"
            newest = uids[::-1][:max_emails]
            mail_store.archive_uids(self, self.account, folder, mail_store.pick(self, folder, newest), totals=totals)
            shared = mail_store.finish(totals, sort=False)
            self.new_ids = totals["new_ids"]

            self.account["last_synced_at"] = datetime.now()
            self.account["total_synced"] = (self.account.get("total_synced") or 0) + totals["saved"]
            self.account["status"] = "synced"
            save_account_record(self.account)
            return totals["saved"], f"Synced {folder}: {mail_store.summary_text(totals, False)}{shared}"
        except Exception as e:
            return 0, f"Sync error: {e}."
        finally:
            self.disconnect()

    def open_uids(self, folder: str) -> list[str] | None:
        """The UIDs in a folder, oldest first, or None if it can't be opened. It is opened read-only."""
        for name in (f'"{folder}"', folder):
            if self.client.select(name, readonly=True)[0] == "OK":
                status, found = self.client.uid("SEARCH", None, "ALL")
                return (found[0] or b"").decode().split() if status == "OK" and found else []
        return None
