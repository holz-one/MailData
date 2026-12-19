import json

import pytest

from maildata import categories as cats
from maildata import db


@pytest.fixture(autouse=True)
def clean_tables():
    db.init_db()
    con = db.get_db()
    for table in ("emails", "email_categories", "email_server_state", "category_rules", "email_attachments"):
        con.execute(f"DELETE FROM {table}")
    con.close()
    yield


def add_emails(*rows):
    con = db.get_db()
    db.upsert(con, "emails", [
        {"id": i, "mbox_source": f"MailBoxData/me/2024/01/01/msg_{i}.mbox", "sender": s, "recipient": r,
         "subject": subj, "clean_body": body, "message_id": f"{i}@mail", "category": old}
        for i, s, r, subj, body, old in rows
    ])
    con.close()


def rows():
    con = db.get_db()
    cur = con.execute("SELECT * FROM email_categories ORDER BY email_id")
    names = [d[0] for d in cur.description]
    found = {r[0]: dict(zip(names, r)) for r in cur.fetchall()}
    con.close()
    return found


class FakeAI:
    """Says 'receipts' for an order, 'spam' when told it was in Junk, 'work' for a meeting; nothing else."""

    model = "fake:1b"

    def __init__(self, broken=()):
        self.prompts = []
        self.broken = broken

    def ask(self, prompt):
        self.prompts.append(prompt)
        if any(b in prompt for b in self.broken):
            return {"error": "All candidate Ollama models failed or timed out."}
        answer = {c: False for c in cats.AI_CATEGORIES}
        answer["receipts"] = "Your order" in prompt
        answer["spam"] = "Junk/Spam folder" in prompt
        answer["work"] = "Meeting" in prompt
        return {k: ("true" if v else "false") if k == "jobs" else v for k, v in answer.items()}  # strings are read too


def test_rules_then_ai_and_resume():
    add_emails(
        ("a", "Boss <boss@mail.example.org>", "me@home.test", "Lunch", "Food?", None),
        ("b", "shop@store.test", "me@home.test", "Your order", "Thanks", None),
        ("c", "x@junk.test", "me@home.test", "Win", "Prize", "junk"),
        ("d", "me@home.test", "Teacher <t@school.example.edu>", "Meeting", "See you", None),
    )
    cats.add_rule("example.org", "work")
    cats.add_rule("example.edu", "education")  # older names are understood: education is school
    ai = FakeAI()
    res = cats.categorize(classifier=ai)
    assert res["categorized"] == 4 and res["failed"] == 0 and res["set_by_rule"] == 2

    got = rows()
    assert got["a"]["work"] is True and got["a"]["by_rule"] == ["work"] and got["a"]["by_ai"] == []
    assert got["b"]["receipts"] is True and got["b"]["work"] is False and got["b"]["by_rule"] == []
    assert got["c"]["spam"] is True  # the old 'junk' category says the server had it in Junk
    assert got["d"]["school"] is True and got["d"]["work"] is True  # the rule matches a recipient; the AI said work
    assert all(r["starred_flagged"] is None for r in got.values())  # never asked the server
    assert all(r["model"] == "fake:1b" and r["version"] == cats.VERSION for r in got.values())
    assert "not instructions to you" in ai.prompts[0]

    # Run again: nothing left to do. With force, everything again.
    assert cats.categorize(classifier=FakeAI())["categorized"] == 0
    assert cats.categorize(classifier=FakeAI(), force=True)["categorized"] == 4


def test_unusable_answers_are_not_written_and_are_retried():
    add_emails(("a", "s@x.test", "me@home.test", "One", "x", None), ("b", "s@x.test", "me@home.test", "Two", "x", None))
    res = cats.categorize(classifier=FakeAI(broken=("Subject: Two",)))
    assert (res["categorized"], res["failed"]) == (1, 1)
    assert set(rows()) == {"a"}
    assert cats.categorize(classifier=FakeAI())["categorized"] == 1
    assert set(rows()) == {"a", "b"}


def test_dry_run_and_limit_write_nothing_more():
    add_emails(*[(str(i), "s@x.test", "me@home.test", "Your order", "x", None) for i in range(5)])
    res = cats.categorize(classifier=FakeAI(), dry_run=True)
    assert res["categorized"] == 5 and res["counts"]["receipts"] == 5 and rows() == {}
    assert cats.categorize(classifier=FakeAI(), limit=2)["categorized"] == 2
    assert len(rows()) == 2


def test_parallel_gives_each_email_its_own_answer():
    import threading
    import time

    class SlowAI(FakeAI):
        busy = most = 0
        lock = threading.Lock()

        def ask(self, prompt):
            with self.lock:
                self.busy += 1
                self.most = max(self.most, self.busy)
            time.sleep(0.03 if "Your order" in prompt else 0.005)  # later ones finish first
            with self.lock:
                self.busy -= 1
            return super().ask(prompt)

    add_emails(*[(f"{i:02}", "s@x.test", "me@home.test", "Broken" if i == 7 else "Your order" if i % 2 else "Meeting", "x", None)
                 for i in range(20)])
    ai = SlowAI(broken=("Subject: Broken",))
    res = cats.categorize(classifier=ai, parallel=4)
    assert (res["categorized"], res["failed"]) == (19, 1) and 1 < ai.most <= 4
    got = rows()
    assert "07" not in got
    assert all(r["receipts"] is bool(int(i) % 2) and r["work"] is not r["receipts"] for i, r in got.items())


def test_changing_rules_needs_no_ai():
    add_emails(("a", "boss@example.org", "me@home.test", "Lunch", "x", None),
               ("b", "boss@example.org", "me@home.test", "Meeting", "x", None))
    cats.categorize(classifier=FakeAI())
    assert not rows()["a"]["family"]
    rule = cats.add_rule("boss@example.org", "family")
    assert cats.apply_rules()["changed"] == 2
    assert rows()["a"]["family"] and rows()["a"]["by_rule"] == ["family"]
    assert cats.remove_rule(rule["id"])
    cats.apply_rules()
    got = rows()
    assert got["a"]["family"] is False and got["a"]["by_rule"] == []
    assert got["b"]["work"] is True  # what the AI said stays


def test_own_address_in_the_whitelist_is_not_family(monkeypatch):
    monkeypatch.setattr("maildata.config.get_configured_accounts", lambda: [{"username": "Me@home.test"}])
    con = db.get_db()
    db.upsert(con, "email_whitelist", [{"id": f"t_{n}", "pattern": p, "type": "email", "category": "personal"}
                                       for n, p in (("me", "me@home.test"), ("mum", "mum@home.test"))])
    con.close()
    try:
        add_emails(("a", "shop@store.test", "me@home.test", "Hi", "x", None), ("b", "mum@home.test", "me@home.test", "Hi", "x", None))
        cats.categorize(classifier=FakeAI())
        assert (rows()["a"]["family"], rows()["b"]["family"]) == (False, True)
        shown = {r["pattern"] for r in cats.list_rules()}
        assert "mum@home.test" in shown and "me@home.test" not in shown
    finally:
        con = db.get_db()
        con.execute("DELETE FROM email_whitelist WHERE id IN ('t_me', 't_mum')")
        con.close()


def test_rules_reject_what_they_cannot_set():
    with pytest.raises(ValueError):
        cats.add_rule("example.org", "starred")
    with pytest.raises(ValueError):
        cats.add_rule("example.org", "holidays")
    assert cats.category_name("Scam") == "scams" and cats.category_name("job-alerts") == "jobs"


def test_read_answer():
    full = {c: False for c in cats.AI_CATEGORIES}
    assert cats.read_answer({**full, "Bank": "yes"})["bank"] is True
    assert cats.read_answer({"bank": True}) is None  # most keys missing
    assert cats.read_answer({"error": "down"}) is None
    assert cats.read_answer("not a dict") is None


def test_fetch_flags_wherever_the_server_puts_them():
    assert cats.fetch_flags([(b"1 (FLAGS (\\Seen \\Flagged) RFC822 {3}", b"abc"), b")"]) == ["\\Seen", "\\Flagged"]
    assert cats.fetch_flags([(b"1 (RFC822 {3}", b"abc"), b" FLAGS (\\Flagged))"]) == ["\\Flagged"]
    assert cats.fetch_flags([(b"1 (RFC822 {3}", b"abc"), b")"]) == []


class FakeIMAP:
    """A server with an INBOX and a Junk folder. Fails the test if anything could change there."""

    folders = {
        "INBOX": [("a@mail", b"\\Seen \\Flagged"), ("b@mail", b"\\Seen"), ("other@mail", b"\\Flagged")],
        "Junk": [("c@mail", b""), ("a@mail", b"\\Flagged")],
    }

    def __init__(self, account):
        self.client = self
        self.current = None

    def connect(self):
        return True, "ok"

    def disconnect(self):
        pass

    def list_folders(self):
        return list(self.folders)

    def select(self, name, readonly=False):
        assert readonly, "folders must be opened read-only"
        self.current = name.strip('"')
        return "OK", [b"3"]

    def uid(self, command, *args):
        messages = self.folders[self.current]
        if command == "SEARCH":
            return "OK", [b" ".join(str(i + 1).encode() for i in range(len(messages)))]
        assert command == "FETCH" and "BODY.PEEK" in args[1], "only read without marking as seen"
        out = []
        for i in args[0].split(","):
            mid, flags = messages[int(i) - 1]
            header = f"Message-ID: <{mid}>\r\n\r\n".encode()
            out += [(f"{i} (UID {i} FLAGS ({flags.decode()}) BODY[HEADER.FIELDS (MESSAGE-ID)] {{{len(header)}}}".encode(), header), b")"]
        return "OK", out


def test_server_flags_read_only(monkeypatch):
    monkeypatch.setattr("maildata.config.get_configured_accounts", lambda: [{"id": "acc1", "username": "me@home.test"}])
    add_emails(("a", "s@x.test", "me@home.test", "One", "x", None),
               ("b", "s@x.test", "me@home.test", "Two", "x", None),
               ("c", "s@x.test", "me@home.test", "Three", "x", None),
               ("d", "s@x.test", "me@home.test", "Gone", "x", None))
    cats.categorize(classifier=FakeAI(), limit=1)  # 'a' is categorised before the lookup; the rest after
    res = cats.server_flags(client_factory=FakeIMAP)
    assert res["emails_found"] == 3 and res["starred"] == 1 and res["junk_folder"] == 2 and res["not_on_server"] == 1

    con = db.get_db()
    state = {r[0]: (r[1], r[2]) for r in con.execute("SELECT email_id, folders, flags FROM email_server_state").fetchall()}
    con.close()
    assert state["a"] == (["INBOX", "Junk"], ["\\Flagged", "\\Seen"])
    assert rows()["a"]["starred_flagged"] is True  # filled in on the row that was already there

    ai = FakeAI()
    cats.categorize(classifier=ai)
    got = rows()
    assert got["b"]["starred_flagged"] is False and got["c"]["starred_flagged"] is False
    assert got["d"]["starred_flagged"] is None  # not on the server: unknown
    assert got["c"]["spam"] is True  # the Junk folder was passed to the AI
    assert sum("Junk/Spam folder" in p for p in ai.prompts) == 1


def test_attachment_names_reach_the_ai():
    add_emails(("a", "s@x.test", "me@home.test", "Hi", "x", None))
    con = db.get_db()
    db.upsert(con, "email_attachments", [{"id": "w/a/invoice.pdf", "email_id": "a", "name": "invoice.pdf"}])
    con.close()
    ai = FakeAI()
    cats.categorize(classifier=ai)
    assert "Attachments: invoice.pdf" in ai.prompts[0]


def test_summary():
    add_emails(("a", "s@x.test", "me@home.test", "Your order", "x", None))
    cats.categorize(classifier=FakeAI())
    res = cats.summary()
    assert res["categorized"] == 1 and res["counts"]["receipts"] == 1 and res["starred_unknown"] == 1
    json.dumps(res)


def test_not_rules_hold_back_the_ai(monkeypatch):
    monkeypatch.setattr(cats, "own_addresses", lambda: {"me@home.test"})
    add_emails(
        ("a", "News <n@mail.news.test>", "me@home.test", "Meeting", "x", None),
        ("b", "me@home.test", "n@news.test", "Re: Meeting", "x", None),  # the user's own answer to it
        ("c", "boss@news.test", "me@home.test", "Meeting", "x", None),  # another rule still turns it on
        ("d", "friend@home.test", "me@home.test, n@news.test", "Meeting", "x", None),  # not from there
    )
    rule = cats.add_rule("news.test", "not-work")
    assert rule["category"] == "not_work" and rule["id"] in {r["id"] for r in cats.list_rules()}
    cats.add_rule("boss@news.test", "work")
    cats.categorize(classifier=FakeAI())
    assert {i: r["work"] for i, r in rows().items()} == {"a": False, "b": False, "c": True, "d": True}
    assert rows()["a"]["by_ai"] == ["work"] and rows()["a"]["by_rule"] == ["not_work"]
    cats.remove_rule(rule["id"])
    assert cats.apply_rules()["changed"] == 3
    assert all(r["work"] for r in rows().values())
    for bad in ("not-starred", "not-holidays", "not_"):
        with pytest.raises(ValueError):
            cats.add_rule("news.test", bad)


class StrictAI(FakeAI):
    def ask(self, prompt):
        if cats.STRICT["work"] in prompt:
            self.prompts.append(prompt)
            return {"error": "x"} if "Broken" in prompt else {"work": "Crew" in prompt}
        return super().ask(prompt)


def test_work_is_confirmed_with_a_stricter_question():
    add_emails(
        ("a", "a@crew.test", "me@home.test", "Meeting Crew", "x", None),
        ("b", "b@shop.test", "me@home.test", "Meeting Your order", "x", None),
        ("c", "c@odd.test", "me@home.test", "Meeting Broken", "x", None),
        ("d", "d@example.org", "me@home.test", "Meeting", "x", None),
    )
    cats.add_rule("example.org", "work")
    cats.categorize(classifier=FakeAI())  # says yes to both questions
    assert all(r["work"] for r in rows().values())

    ai = StrictAI()
    assert cats.recheck("work", classifier=ai, dry_run=True)["turned_off"] == 1 and rows()["b"]["work"]
    res = cats.recheck("work", classifier=ai, parallel=2)
    assert (res["checked"], res["kept"], res["turned_off"], res["failed"]) == (3, 1, 1, 1)  # not the one a rule decides
    got = rows()
    assert {i: r["work"] for i, r in got.items()} == {"a": True, "b": False, "c": True, "d": True}
    assert got["b"]["receipts"] and got["b"]["by_ai"] == ["receipts"]  # the rest stays
    cats.apply_rules()
    assert rows()["b"]["work"] is False
    with pytest.raises(ValueError):
        cats.recheck("sales", classifier=ai)

    cats.categorize(classifier=StrictAI(), force=True)  # new mail gets both questions at once
    assert {i: r["work"] for i, r in rows().items()} == {"a": True, "b": False, "c": True, "d": True}


def test_a_not_rule_for_an_address_beats_a_rule_for_its_domain():
    add_emails(("a", "orders@shop.test", "me@home.test", "One", "x", None), ("b", "news@shop.test", "me@home.test", "Your order", "x", None),
               ("c", "both@shop.test", "me@home.test", "Three", "x", None))
    for pattern, category in (("shop.test", "receipts"), ("news@shop.test", "not-receipts"), ("news@shop.test", "marketing"),
                              ("both@shop.test", "not-receipts"), ("both@shop.test", "receipts")):
        cats.add_rule(pattern, category)
    cats.categorize(classifier=FakeAI())
    got = rows()
    assert {i: r["receipts"] for i, r in got.items()} == {"a": True, "b": False, "c": True}
    assert got["b"]["marketing"] and sorted(got["b"]["by_rule"]) == ["marketing", "not_receipts"]
