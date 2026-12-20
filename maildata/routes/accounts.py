from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash
from maildata.config import PROVIDER_PRESETS, get_configured_accounts, save_account
from maildata.db import get_all_accounts, save_account_record
from maildata import mail_store
from maildata.imap_client import IMAPSyncClient
from maildata.job_queue import job_queue

accounts_bp = Blueprint("accounts", __name__)


@accounts_bp.route("/accounts")
def accounts_page():
    configured = get_configured_accounts()
    db_accounts = get_all_accounts()

    # Merge status info from DB into configured
    account_list = []
    for acc in configured:
        acc_copy = dict(acc)
        # Find match in DB
        db_match = next((d for d in db_accounts if d["id"] == acc.get("id")), None)
        if db_match:
            acc_copy["last_synced_at"] = db_match.get("last_synced_at")
            acc_copy["total_synced"] = db_match.get("total_synced", 0)
            acc_copy["status"] = db_match.get("status", "configured")
        else:
            acc_copy["last_synced_at"] = None
            acc_copy["total_synced"] = 0
            acc_copy["status"] = "configured"

        # Check OAuth 2.0 status
        oauth_data = acc_copy.get("oauth2")
        acc_copy["has_oauth"] = bool(oauth_data and (oauth_data.get("access_token") or oauth_data.get("refresh_token")))
        acc_copy["supports_oauth"] = acc_copy.get("provider") in ("hotmail", "outlook") or acc_copy.get("auth_type") == "oauth2"

        # Mask password
        if acc_copy.get("password"):
            acc_copy["password_masked"] = "••••••••••••"
        account_list.append(acc_copy)

    return render_template(
        "accounts.html",
        accounts=account_list,
        presets=PROVIDER_PRESETS,
    )


@accounts_bp.route("/accounts/save", methods=["POST"])
def save_account_action():
    configured = get_configured_accounts()
    provider = request.form.get("provider", "custom")
    preset = PROVIDER_PRESETS.get(provider, {})

    acc_id = request.form.get("id") or f"{provider}_{request.form.get('username')}".replace("@", "_").replace(".", "_")
    existing = next((a for a in configured if a.get("id") == acc_id), None)

    name = request.form.get("name") or preset.get("name", "Mail Account")
    host = request.form.get("host") or preset.get("host", "")
    port = int(request.form.get("port") or preset.get("port", 993))
    ssl_val = request.form.get("ssl", "true").lower() in ("true", "1", "yes")
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "").strip()
    folders_str = request.form.get("folders", "")
    folders = [f.strip() for f in folders_str.split(",") if f.strip()] or preset.get("default_folders", ["INBOX"])

    # If password is blank but existing account had one or has oauth, keep it
    if not password and existing:
        password = existing.get("password", "")

    has_oauth = existing and bool(existing.get("oauth2"))
    if not username or (not password and not has_oauth and provider != "hotmail"):
        flash("Username and password are required.", "error")
        return redirect(url_for("accounts.accounts_page"))

    account_data = {
        "id": acc_id,
        "name": name,
        "provider": provider,
        "host": host,
        "port": port,
        "ssl": ssl_val,
        "username": username,
        "password": password,
        "folders": folders,
    }

    if existing and existing.get("oauth2"):
        account_data["oauth2"] = existing["oauth2"]
        account_data["auth_type"] = existing.get("auth_type", "oauth2")
        account_data["status"] = existing.get("status", "oauth2_connected")
        account_data["password"] = ""
    elif provider == "hotmail":
        account_data["auth_type"] = "oauth2"
        account_data["password"] = ""

    save_account(account_data)
    save_account_record(account_data)
    flash(f"Account '{name}' saved successfully.", "success")
    return redirect(url_for("accounts.accounts_page"))


@accounts_bp.route("/api/accounts/<acc_id>/test", methods=["POST"])
def api_test_connection(acc_id):
    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    client = IMAPSyncClient(acc)
    ok, message = client.connect()
    if ok:
        try:
            folder_stats = client.get_folder_stats()
            client.disconnect()
            return jsonify({
                "success": True, 
                "message": message, 
                "folders": [f["folder"] for f in folder_stats],
                "folder_stats": folder_stats
            })
        except Exception as e:
            return jsonify({"success": True, "message": f"{message}, but folder list failed: {e}", "folders": [], "folder_stats": []})
    return jsonify({"success": False, "message": message})


@accounts_bp.route("/api/accounts/<acc_id>/folders", methods=["GET"])
def api_get_folders(acc_id):
    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    client = IMAPSyncClient(acc)
    try:
        ok, msg = client.connect()
        if not ok:
            return jsonify({"success": False, "message": msg}), 400
        stats = client.get_folder_stats()
        client.disconnect()
        total_msgs = sum(f["messages"] for f in stats)
        total_unseen = sum(f["unseen"] for f in stats)
        return jsonify({
            "success": True,
            "folder_stats": stats,
            "total_messages": total_msgs,
            "total_unseen": total_unseen,
        })
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@accounts_bp.route("/api/accounts/<acc_id>/sync", methods=["POST"])
def api_sync_account(acc_id):
    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    data = request.get_json() or {}
    folder = data.get("folder", "INBOX")
    max_emails = int(data.get("max_emails", 50))

    client = IMAPSyncClient(acc)
    synced_count, message = client.sync_folder(folder, max_emails=max_emails)
    success = synced_count >= 0 and not message.startswith("Sync error")
    if client.new_ids:
        job_queue.enqueue(name="Sort new mail into categories", func=mail_store.sort_new, kwargs={"ids": client.new_ids}, job_type="categories")

    return jsonify({
        "success": success,
        "count": synced_count,
        "message": message,
        "folder": folder,
    })


@accounts_bp.route("/api/accounts/<acc_id>/smart-archive", methods=["POST"])
def api_smart_archive(acc_id):
    from maildata.archiver import run_smart_archival

    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    data = request.get_json(silent=True) or request.form or {}
    folders = data.get("folders") or None
    delete_from_server = bool(data.get("delete_from_server", True))
    dry_run = bool(data.get("dry_run", False))
    try:
        max_emails = int(data.get("max_emails", 50))
    except (ValueError, TypeError):
        max_emails = 50
    try:
        categories = mail_store.clean_categories(data.get("categories"))
    except ValueError as exc:
        return jsonify({"success": False, "message": str(exc)}), 400

    # Enqueue in thread-safe JobQueue with live SSE progress tracking
    job_id = job_queue.enqueue(
        name=f"{'Save & Move to Trash' if delete_from_server else 'Save'} ({acc.get('name')})",
        func=run_smart_archival,
        kwargs={
            "account": acc,
            "folders": folders,
            "delete_from_server": delete_from_server,
            "dry_run": dry_run,
            "max_emails_per_folder": max_emails,
            "categories": categories,
        },
        job_type="archive"
    )

    return jsonify({
        "success": True,
        "job_id": job_id,
        "message": f"Started for {acc.get('name')}: Junk first, then Deleted, Archive, Inbox and Sent, the oldest mail first."
    })


@accounts_bp.route("/api/accounts/<acc_id>/oauth/initiate", methods=["POST"])
def api_oauth_initiate(acc_id):
    """Initiates Microsoft OAuth 2.0 Device Flow for an account."""
    from maildata.oauth import initiate_microsoft_device_code
    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    try:
        flow_data = initiate_microsoft_device_code()
        return jsonify({
            "success": True,
            "account_id": acc_id,
            "user_code": flow_data["user_code"],
            "device_code": flow_data["device_code"],
            "verification_uri": flow_data["verification_uri"],
            "interval": flow_data["interval"],
            "expires_in": flow_data["expires_in"],
            "message": flow_data["message"]
        })
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@accounts_bp.route("/api/accounts/<acc_id>/oauth/poll", methods=["POST"])
def api_oauth_poll(acc_id):
    """Polls Microsoft token endpoint using device_code until user signs in."""
    from maildata.oauth import poll_microsoft_device_token, save_account_oauth_tokens
    req = request.get_json(silent=True) or {}
    device_code = req.get("device_code")
    if not device_code:
        return jsonify({"success": False, "message": "Missing device_code"}), 400

    try:
        res = poll_microsoft_device_token(device_code)
        status = res.get("status")

        if status == "success":
            # Save tokens to account
            save_account_oauth_tokens(acc_id, res)
            return jsonify({
                "success": True,
                "status": "success",
                "message": "OAuth 2.0 authorization successful! Account is now connected."
            })
        elif status == "pending":
            return jsonify({
                "success": True,
                "status": "pending",
                "message": "Waiting for browser sign-in..."
            })
        elif status in ("declined", "expired"):
            return jsonify({
                "success": False,
                "status": status,
                "message": res.get("error", "Authorization failed.")
            }), 400
        else:
            return jsonify({
                "success": False,
                "status": "error",
                "message": res.get("error", "Unknown error during token polling.")
            }), 500
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500


@accounts_bp.route("/api/accounts/<acc_id>/oauth/disconnect", methods=["POST"])
def api_oauth_disconnect(acc_id):
    """Disconnects OAuth 2.0 tokens from an account."""
    configured = get_configured_accounts()
    acc = next((a for a in configured if a.get("id") == acc_id), None)
    if not acc:
        return jsonify({"success": False, "message": "Account not found"}), 404

    acc.pop("oauth2", None)
    acc["auth_type"] = "password"
    acc["status"] = "configured"
    save_account(acc)
    save_account_record(acc)
    return jsonify({"success": True, "message": "OAuth 2.0 disconnected."})


@accounts_bp.route("/api/accounts/<acc_id>", methods=["DELETE"])
def api_delete_account(acc_id):
    from maildata.config import ACCOUNTS_CONFIG_PATH
    import json
    # Remove from accounts.json
    if ACCOUNTS_CONFIG_PATH.is_file():
        try:
            with open(ACCOUNTS_CONFIG_PATH, "r", encoding="utf-8") as f:
                accounts = json.load(f)
            accounts = [a for a in accounts if a.get("id") != acc_id and a.get("username") != acc_id]
            with open(ACCOUNTS_CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(accounts, f, indent=2)
        except Exception:
            pass

    # Remove from DuckDB accounts table
    from maildata.db import get_db
    con = get_db(read_only=False)
    try:
        con.execute("DELETE FROM accounts WHERE id = ? OR username = ?;", [acc_id, acc_id])
    finally:
        con.close()

    return jsonify({"success": True, "message": f"Account '{acc_id}' removed."})


@accounts_bp.route("/api/deduplicate", methods=["POST"])
def api_deduplicate():
    from maildata.dedup import deduplicate_database
    res = deduplicate_database()
    return jsonify(res)

