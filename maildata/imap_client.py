import email
import imaplib
import ssl
from datetime import datetime
from maildata.db import get_db, save_account_record, upsert
from maildata.parser import parse_email_message, parse_date_iso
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
        """
        Fetches the latest messages from a folder and inserts them into DuckDB.
        """
        if not self.client:
            ok, msg = self.connect()
            if not ok:
                return 0, msg

        from maildata.warehouse_import import share_new_mail

        stored_files = []
        try:
            status, count = self.client.select(f'"{folder}"', readonly=True)
            if status != "OK":
                # Try without quotes
                status, count = self.client.select(folder, readonly=True)
                if status != "OK":
                    return 0, f"Could not select folder '{folder}'"

            # Search for messages
            status, msg_ids = self.client.search(None, "ALL")
            if status != "OK" or not msg_ids[0]:
                return 0, f"No messages found in '{folder}'"

            all_ids = msg_ids[0].split()
            # Fetch newest messages first
            target_ids = list(reversed(all_ids))[:max_emails]

            con = get_db(read_only=False)
            inserted_count = 0
            from maildata.archiver import (
                resolve_account_folder,
                resolve_date_path,
                write_single_email_mbox,
                MAILBOX_DATA_DIR,
            )
            from maildata.threading_engine import clean_email_body
            import hashlib

            for mid in target_ids:
                status, data = self.client.fetch(mid, "(FLAGS RFC822)")
                if status != "OK" or not data:
                    continue

                raw_bytes = None
                for response_part in data:
                    if isinstance(response_part, tuple):
                        raw_bytes = response_part[1]
                        break

                if not raw_bytes:
                    continue

                msg = email.message_from_bytes(raw_bytes)
                email_id = f"imap_{mid.decode()}"
                record = parse_email_message(msg, "imap", email_id)

                sender = record.get("sender", "")
                recipient = record.get("recipient", "")
                raw_date = record.get("date", "")
                date_iso = parse_date_iso(raw_date) or raw_date
                subject = record.get("subject", "(No Subject)")
                clean_body_res = clean_email_body(record.get("body", ""))
                clean_body = clean_body_res[0] if isinstance(clean_body_res, tuple) else (clean_body_res or "")

                # Auto-organize directly into single-mbox tree: MailBoxData/[account]/YYYY/MM/DD/
                acc_folder = resolve_account_folder(recipient, sender, self.username, msg)
                year, month, day, time_str = resolve_date_path(raw_date)
                raw_hash = hashlib.sha256(raw_bytes).hexdigest()[:10]
                mbox_filename = f"msg_{time_str}_{raw_hash}.mbox"
                dest_path = MAILBOX_DATA_DIR / acc_folder / year / month / day / mbox_filename
                write_single_email_mbox(dest_path, raw_bytes, sender, raw_date)
                rel_mbox_path = f"MailBoxData/{acc_folder}/{year}/{month}/{day}/{mbox_filename}"
                record_id = hashlib.sha256(f"{rel_mbox_path}:{email_id}".encode()).hexdigest()[:32]

                # Insert into DuckDB as archived single-mbox record
                try:
                    upsert(con, "emails", [{
                        "id": record_id,
                        "mbox_source": rel_mbox_path,
                        "date": date_iso,
                        "sender": sender,
                        "recipient": recipient,
                        "subject": subject,
                        "body": record["body"],
                        "clean_body": clean_body,
                        "btc_wallets": record["btc_wallets"],
                        "category": record["category"],
                        "ai_processed": True,
                        "is_archived": True,
                        "is_suspicious": False,
                        "scam_type": None,
                        "scam_confidence": 0.0,
                        "scam_analysis": "",
                        "message_id": record.get("message_id", ""),
                        "in_reply_to": record.get("in_reply_to", ""),
                        "thread_id": record_id,
                        "thread_depth": 0,
                    }])
                    from maildata.categories import fetch_flags, record_state, state_row

                    record_state(con, [state_row(record_id, self.account.get("id") or self.username, folder, fetch_flags(data))])
                    stored_files.append(rel_mbox_path)
                    inserted_count += 1
                except Exception as insert_err:
                    print(f"Error inserting email {record_id}: {insert_err}")

            con.close()
            shared = share_new_mail(stored_files)

            # Update account metadata
            self.account["last_synced_at"] = datetime.now()
            self.account["total_synced"] = self.account.get("total_synced", 0) + inserted_count
            self.account["status"] = "synced"
            save_account_record(self.account)

            return inserted_count, f"Successfully synced {inserted_count} messages from {folder}.{shared}"
        except Exception as e:
            return 0, f"Sync error: {str(e)}.{share_new_mail(stored_files)}"
        finally:
            self.disconnect()
