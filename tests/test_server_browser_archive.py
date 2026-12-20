import time
from unittest.mock import MagicMock, patch
import pytest
from maildata import create_app
from maildata import config
from maildata.job_queue import job_queue


@pytest.fixture
def account(monkeypatch):
    acc = {"id": "test_acc", "name": "Test", "username": "me@domain.com", "password": "secret", "host": "imap.invalid"}
    monkeypatch.setattr("maildata.routes.server_browser.get_configured_accounts", lambda: [acc])
    return acc


def test_only_the_temporary_folder_is_used():
    assert "maildata-tests-" in str(config.BASE_DIR) and "maildata-tests-" in config.DB_FILE
    assert config.get_configured_accounts() == []


def test_server_browser_page_renders():
    app = create_app()
    with app.test_client() as client:
        # Test per_page options: 25, 50, 100, all
        for pp in ["25", "50", "100", "all"]:
            resp = client.get(f"/server-browser?per_page={pp}")
            assert resp.status_code == 200
            html = resp.get_data(as_text=True)
            assert "job-progress-card" in html
            assert "job-progress-bar-fill" in html
            assert "Save &amp; Move to Trash" in html


def test_archive_server_messages_enqueues_job(account):
    app = create_app()
    acc_id = account["id"]

    with app.test_client() as client:
        # Missing payload
        bad_resp = client.post("/api/server/archive", json={})
        assert bad_resp.status_code == 400

        # Mock IMAP and enqueue real job
        with patch("maildata.routes.server_browser.IMAPSyncClient") as MockClient:
            instance = MagicMock()
            instance.connect.return_value = (True, "OK")
            instance.client.select.return_value = ("OK", [b"1"])
            raw_email = (
                b"From: test@domain.com\r\n"
                b"To: me@domain.com\r\n"
                b"Date: Wed, 25 Nov 2026 12:00:00 +0000\r\n"
                b"Subject: Test Subject\r\n"
                b"Message-ID: <msg999@domain.com>\r\n\r\n"
                b"Test body text content."
            )
            instance.client.uid.return_value = ("OK", [(b"1 (RFC822)", raw_email)])
            instance.trash_folder.return_value = "Trash"
            instance.move_to_trash.side_effect = len
            MockClient.return_value = instance

            resp = client.post(
                "/api/server/archive",
                json={
                    "account_id": acc_id,
                    "folder": "INBOX",
                    "uids": ["9001", "9002"],
                    "delete_from_server": True,
                },
            )
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["success"] is True
            assert "job_id" in data
            assert data["total"] == 2

            job_id = data["job_id"]

            # Poll job until completion
            completed = False
            for _ in range(25):
                time.sleep(0.15)
                j_resp = client.get(f"/api/jobs/{job_id}")
                assert j_resp.status_code == 200
                job_data = j_resp.get_json().get("job", {})
                if job_data.get("status") in ("completed", "failed"):
                    completed = True
                    assert job_data.get("status") == "completed"
                    assert job_data.get("progress") == 100
                    assert job_data.get("processed") == 2
                    assert "Saved 1 new email(s); 1 were already stored. Moved 2" in job_data.get("current_step")
                    break

            assert completed, "Background archival job did not complete within timeout"
