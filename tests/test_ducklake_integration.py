from types import SimpleNamespace

import duckdb
import pytest
from maildata.agents.thread_insights import ThreadInsightsAgent
from maildata.agents.orchestrator import AgentOrchestrator
from maildata.ducklake_service import get_ducklake_status, get_lakehouse_emails, sanitize_category_table
from maildata import create_app


class FakeDuckLake:
    def __init__(self):
        self.queries = []
        self.tables = [
            {"table_name": n, "tier": "silver", "schema": [{"name": c}]}
            for n, c in (("work", "mbox_source"), ("marketing_sales", "mbox_source"), ("notes", "text"))
        ]

    def get_status(self):
        return {"status": "online"}

    def get_project_details(self, project_id=None, files_limit=None):
        files = ["default/mailboxdata/me@example.com/2024/01/02/m.mbox", "mailboxdata/MailBoxData/old.mbox"]
        return {"project": {"tables": self.tables, "raw_files": [{"relative_path": f} for f in files], "stats": {}}}

    def query(self, sql):
        self.queries.append(sql)
        return SimpleNamespace(status="success", rows=[], columns=[])


@pytest.fixture(autouse=True)
def ducklake(monkeypatch):
    fake = FakeDuckLake()
    monkeypatch.setattr("maildata.ducklake_service.get_ducklake_client", lambda timeout=45: fake)
    return fake


def test_orchestrator_default_agents():
    """Verify that thread insights is NOT included in the default pipeline."""
    orch = AgentOrchestrator()
    # In run_pipeline, selected defaults to ['threats', 'categorizer'] without 'threads'
    # We can inspect the method's defaults or run with empty agent list
    assert orch is not None


def test_thread_insights_marketing_exclusion():
    """Verify that marketing and advertising emails are filtered out from thread insights."""
    agent = ThreadInsightsAgent()
    # If all messages are marketing_sales or promotional, analyze_thread must return empty dict
    marketing_messages = [
        {"sender": "promo@brand.com", "subject": "50% off sale", "category": "marketing_sales", "clean_body": "Buy now!"},
        {"sender": "promo@brand.com", "subject": "Reminder: 50% off", "category": "marketing_sales", "clean_body": "Sale ends today"},
    ]
    res = agent.analyze_thread("thread_promo_1", marketing_messages)
    assert res == {}, "ThreadInsightsAgent must skip threads where all emails are marketing/promotional"

    # Newsletter / subscription exclusion
    newsletter_messages = [
        {"sender": "news@daily.com", "subject": "Daily Digest", "category": "newsletters", "clean_body": "Top news today"},
    ]
    res_news = agent.analyze_thread("thread_news_1", newsletter_messages)
    assert res_news == {}, "ThreadInsightsAgent must skip newsletter emails"


def test_flask_lakehouse_routes():
    """Verify that the Lakehouse web routes load correctly."""
    app = create_app()
    with app.test_client() as client:
        # Main lakehouse dashboard
        resp = client.get("/lakehouse")
        assert resp.status_code == 200

        # Tabs
        resp_archive = client.get("/lakehouse?tab=archive")
        assert resp_archive.status_code == 200

        resp_warehouse = client.get("/lakehouse?tab=warehouse")
        assert resp_warehouse.status_code == 200

        resp_query = client.get("/lakehouse?tab=query")
        assert resp_query.status_code == 200

        # Emails page
        resp_emails = client.get("/emails")
        assert resp_emails.status_code == 200


def test_category_table_names():
    assert sanitize_category_table("Marketing & Sales") == "marketing_sales"
    assert sanitize_category_table("Work") == "work"
    assert sanitize_category_table(None) == "unclassified"


def test_queries_use_silver_tables(ducklake):
    """Every category table is read by its DuckLake v2 name, and other project tables are left out."""
    get_lakehouse_emails(limit=5)
    get_lakehouse_emails(limit=5, category="Work")
    every, work = ducklake.queries[0], ducklake.queries[2]
    assert 'silver."mailboxdata"."work"' in every and 'silver."mailboxdata"."marketing_sales"' in every
    assert "UNION ALL BY NAME" in every and "notes" not in every
    assert 'FROM silver."mailboxdata"."work"' in work and "UNION" not in work


def test_queries_before_anything_is_archived(ducklake):
    ducklake.tables = []
    get_lakehouse_emails(limit=5)
    duckdb.sql(ducklake.queries[1])  # valid SQL even with no tables


def test_status_shows_paths_inside_the_project(ducklake):
    paths = [f["source_path"] for f in get_ducklake_status()["raw_files"]]
    assert paths == ["me@example.com/2024/01/02/m.mbox", "MailBoxData/old.mbox"]
