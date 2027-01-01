"""Waiting items and sidebar counts from isolated supervisor stores."""
import base64
import json
import time
from datetime import datetime, timedelta
from unittest import mock

from supervisor import apns, app_api, calendar_proposals, contacts, contacts_messages, core, logins, meetings, messages
from supervisor import outbox, questions, reminders, ssh, waiting, web_chat, work
from supervisor.tests.test_app_api import AppTest

NAME = "wisp"
AT = "2026-11-03T14:00:00"
NOW = datetime(2026, 11, 3, 15, 0)
ROUTE = "/app/v1/waiting"
IGNORE_ROUTE = "/app/v1/waiting/ignore"


class WaitingTest(AppTest):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(waiting, "_now", return_value=NOW)
        p.start()
        self.addCleanup(p.stop)

    def question(self, file, text="Which date?", *, at=AT, **fields):
        return self.message(at, file, text, kind="question", **{"read": False, "talk": None, **fields})

    def test_questions_use_feed_keys_and_open_chat_placement(self):
        thread = self.chat([], cid="web-question", talks=["api-thread"])
        ended = self.chat([], cid="web-ended", state="ended", talks=["api-ended"], ended="2026-11-03T14:30:00")
        deleted = self.chat([], cid="web-deleted", talks=["api-deleted"])
        (web_chat._dir() / f"{deleted['id']}.json").unlink()
        self.chat([], cid="web-foreign", instance="foreign")
        main = web_chat.from_chat(NAME, create=True)
        free = self.question("q 1#.md", "\n \n" + "x" * 121 + "\nSecond line")
        self.question("direct.md", thread=thread["id"])
        self.question("talk.md", talk="api-thread")
        self.question("main.md", thread=main["id"])
        self.question("ended-talk.md", talk="api-ended")
        self.question("ended-thread.md", thread=ended["id"])
        self.question("deleted-talk.md", talk="api-deleted")
        self.question("deleted-thread.md", thread=deleted["id"])
        self.question("rerouted.md", talk="api-thread", re="web-ended")
        self.question("foreign.md", thread="web-foreign")
        self.question("read.md", read=True)
        self.question("answered.md")
        self.question("other.md", frm="foreign")
        questions.save_answers({"answered.md": {"answer": {"picked": [0]}}})

        rows = {r["id"]: r for r in waiting.items([NAME])}
        key = "sq%201%23.md"
        self.assertEqual(key, web_chat.message_item(NAME, {**free, "read": False}, {})["key"])
        self.assertEqual(rows[key], {
            "kind": "question", "id": key, "instance": NAME, "title": "x" * 120 + "…", "detail": None,
            "at": app_api.stamp(AT), "until": None, "cid": "from", "key": key,
            "file": "q 1#.md", "choices": None, "text": "x" * 121 + "\nSecond line", "rev": None, "work": None, "voices": None,
        })
        self.assertEqual({k: r["cid"] for k, r in rows.items()}, {
            key: "from", "sdirect.md": thread["id"], "stalk.md": thread["id"], "smain.md": "from",
            "sended-talk.md": ended["id"], "sended-thread.md": ended["id"],
            "sdeleted-talk.md": "from", "sdeleted-thread.md": "from",
            "srerouted.md": "from", "sforeign.md": "from",
        })
        ended_files = {m["file"] for m in web_chat.sent_during(NAME, ended, archived=True)}
        main_files = {m["file"] for m in web_chat.from_rows(NAME)}
        self.assertEqual(ended_files, {"ended-talk.md", "ended-thread.md"})
        self.assertTrue(ended_files.isdisjoint(main_files))
        self.assertIn("rerouted.md", main_files)

    def test_ask_closes_on_later_turn_and_dismissal(self):
        thread = self.chat([], cid="web-ask")
        self.message(AT, "ask.md", "Which date?", thread=thread["id"], talk=None)
        self.message(AT, "other.md", "Which place?", thread=thread["id"], talk=None)
        with work.edit(NAME) as data:
            data["records"]["cycle:" + AT] = {"at": AT, "works": [], "internal": False, "change": "",
                "ask": {"file": "ask.md", "quote": "Which date?"}, "facts": [], "ended_badly": False}
            data["records"]["cycle:2026-11-03T14:01:00"] = {**data["records"]["cycle:" + AT],
                "ask": {"file": "other.md", "quote": "Which place?"}}
        self.assertEqual({r["id"] for r in self.get(ROUTE)["items"]}, {"ask.md", "other.md"})
        self.assertEqual(self.get(IGNORE_ROUTE, method="POST", data={"items": ["ask:other.md"]}),
                         {"ignored": 1, "skipped": []})
        self.assertEqual([r["id"] for r in self.get(ROUTE)["items"]], ["ask.md"])
        thread["turns"].append({"role": "user", "ts": "2026-11-03T14:01:00", "content": "Tomorrow"})
        web_chat.save(thread)
        self.assertEqual(self.get(ROUTE)["items"], [])

    def test_a_question_message_does_not_also_make_an_ask(self):
        self.question("question.md")
        with work.edit(NAME) as data:
            data["records"]["cycle:" + AT] = {"at": AT, "works": [], "internal": False, "change": "",
                "ask": {"file": "question.md", "quote": "Which date?"}, "facts": [], "ended_badly": False}
        self.assertEqual([r["kind"] for r in self.get(ROUTE)["items"]], ["question"])

    def test_mail_draft_is_counted_once_with_its_card_and_keeps_its_work_link(self):
        thread = self.chat([], cid="web-draft")
        self.question("draft.md", "Email draft", thread=thread["id"])
        registry = self.sup / "mail-drafts" / f"{NAME}.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"r-1": {"created": AT, "subject": "Report", "account": "example"}}))
        ident, title = "w-1234abcd", "Email the report"
        with work.edit(NAME) as data:
            data["drafts"]["r-1"] = {"open": True, "checked": AT}
            data["works"][ident] = {"id": ident, "title": title, "why": "", "created": AT, "seen_at": AT,
                                    "stopped": False, "merged_into": None, "finished": False}
            data["records"]["cycle:" + AT] = {"at": AT, "works": [ident], "internal": False, "change": "",
                "ask": None, "facts": [work._fact("draft", AT, "r-1", "Report")], "ended_badly": False}
        card = outbox.new(NAME, "gmail", conversation="", label="example", text="", account="example",
                          mail={"gmail_id": "r-1"}, now=NOW)
        outbox.update(NAME, card["id"], card="draft.md")
        with mock.patch.object(work, "_now", return_value=NOW), \
             mock.patch.object(work, "refresh_later"), mock.patch("supervisor.mail.draft_message_id") as gmail:
            response = self.get(ROUTE)
            row, = response["items"]
            self.assertEqual((row["kind"], row["file"], row["work"]),
                             ("question", "draft.md", {"id": ident, "title": title}))
            self.assertEqual((response["count"], response["by_instance"]), (1, {NAME: 1}))
            self.assertEqual(work._waiting_ids(NAME, work.load(NAME)), {ident})
            self.assertEqual(self.get(IGNORE_ROUTE, method="POST", data={"questions": [row["key"]]}),
                             {"ignored": 1, "skipped": []})
            row, = self.get(ROUTE)["items"]
            self.assertEqual((row["kind"], row["id"], row["cid"]), ("draft", "r-1", thread["id"]))
            self.assertEqual(row["work"], {"id": ident, "title": title})
            thread.update(state="ended", ended="2026-11-03T14:30:00")
            web_chat.save(thread)
            self.assertEqual(self.get(ROUTE)["items"][0]["cid"], thread["id"])
            for state in ("sent", "discarded", "replaced", "gone"):
                with self.subTest(state=state):
                    outbox.update(NAME, card["id"], state=state)
                    self.assertEqual(self.get(ROUTE)["items"], [])
            # A replacement card for the same Gmail ID represents the newer draft.
            newer = outbox.new(NAME, "gmail", conversation="", label="example", text="", account="example",
                               mail={"gmail_id": "r-1"}, now=NOW)
            outbox.update(NAME, newer["id"], card="draft.md")
            self.assertEqual(self.get(ROUTE)["items"][0]["id"], "r-1")
            gmail.assert_not_called()

    def test_waiting_returns_question_card_fields(self):
        choices = {"options": [{"label": "Now", "detail": None}, {"label": "Later", "detail": "Tomorrow"}],
                   "multiple": False}
        self.question("q 1#.md", "\n  When should I start?\n**Pick a time.**  \n", choices=choices)
        long_text = "Which date?\n" + "x" * 2000
        self.question("long.md", f"  {long_text}  ")

        rows = {row["id"]: row for row in self.get(ROUTE)["items"]}
        choice, plain = rows["sq%201%23.md"], rows["slong.md"]
        self.assertEqual((choice["file"], choice["choices"], choice["text"]),
                         ("q 1#.md", choices, "When should I start?\n**Pick a time.**"))
        self.assertIsNone(plain["choices"])
        self.assertEqual(plain["text"], long_text[:2000] + "…")
        self.assertEqual(plain["title"], "Which date?")
        with mock.patch.object(messages, "history", wraps=messages.history) as history:
            item = next(r for r in waiting.items([NAME]) if r["file"] == "q 1#.md")
            item["choices"]["options"][0]["label"] = "Changed"
            original = next(row for row in messages.shared() if row["file"] == "q 1#.md")
        history.assert_not_called()
        self.assertEqual(original["choices"], choices)

    def test_a_legacy_question_opens_the_thread_that_shows_it_and_reads_as_plain_text(self):
        # Regression (fixture drive, 2026-12-14): a row without `talk` is shown by time span in the open threads
        # (web_chat.sent_during), never in From; the list sent its tap to Main, which did not have it.
        self.chat([], cid="web-older", created="2026-11-03T13:00:00")
        self.chat([], cid="web-newer", created="2026-11-03T13:30:00")
        self.chat([], cid="web-later", created="2026-11-03T15:00:00")
        self.message(AT, "legacy.md", "Keep the **per-account** `lines`?", kind="question", read=False)
        rows = {r["id"]: r for r in waiting.items([NAME])}
        self.assertEqual(rows["slegacy.md"]["cid"], "web-newer")
        self.assertEqual(rows["slegacy.md"]["title"], "Keep the per-account lines?")

    def test_a_legacy_question_whose_threads_have_ended_opens_the_newest_that_shows_it(self):
        # Regression (2026-12-25): its tap in Work opened Main, which does not show it.
        self.chat([], cid="web-before", state="ended", created="2026-11-03T12:00:00", ended="2026-11-03T12:30:00")
        older = self.chat([], cid="web-older", state="ended", created="2026-11-03T13:00:00", ended="2026-11-03T18:00:00")
        newer = self.chat([], cid="web-newer", state="ended", created="2026-11-03T13:30:00", ended="2026-11-03T18:00:00")
        self.message(AT, "legacy.md", "Keep the lines?", kind="question", read=False)
        row, = waiting.items([NAME])
        self.assertEqual(row["cid"], "web-newer")
        self.assertTrue(all(web_chat.sent_during(NAME, c, archived=True) for c in (older, newer)))
        self.assertEqual(web_chat.from_rows(NAME), [])

    def test_pending_approval_and_due_reminders(self):
        with mock.patch.object(calendar_proposals, "_notify") as notify:
            proposal = calendar_proposals.create(
                NAME, "calendar_create", {"account": "example", "calendar": "example"}, None,
                {"body": {"summary": "Review", "start": {"date": "2027-01-11"}, "end": {"date": "2027-01-12"},
                          "location": "Room 2"}},
                "Review", ["guest@example.com"], {},
            )
            notify.assert_called_once()
        now = datetime.now().astimezone().replace(microsecond=0)
        with mock.patch.object(reminders, "_now", return_value=now):
            due = reminders.create(NAME, "Review agenda", (now + timedelta(hours=1)).isoformat(),
                                   by=NAME, body="Bring notes\nSecond line")
            reminders.create(NAME, "Later", (now + timedelta(hours=3)).isoformat(), by=NAME)
            global_due = reminders.create(None, "Call back", (now + timedelta(minutes=45)).isoformat(),
                                          by="operator")
        with mock.patch.object(reminders, "_now", return_value=now + timedelta(hours=2)):
            approval, unassigned, reminder = waiting.items([NAME])
            for row in (approval, unassigned, reminder):
                self.assertEqual((row["file"], row["choices"]), (None, None))
            self.assertEqual((unassigned["text"], reminder["text"]), (None, None))
            # Bug (2027-01-01): the desk app approved from this row, which said neither who is told nor what changes.
            self.assertEqual(approval["text"], "Create event\nReview\n2027-01-11 (all day)\nCalendar: example/example\n"
                                               "Who would be told: guest@example.com\nLocation: Room 2")
            self.assertEqual((approval["kind"], approval["id"], approval["title"], approval["until"]),
                             ("approval", proposal["id"], "Create event: Review", app_api.stamp(proposal["expires_at"])))
            self.assertEqual((unassigned["id"], unassigned["instance"]), (global_due["id"], None))
            self.assertEqual((approval["rev"], reminder["rev"]), (None, due["rev"]))
            self.assertEqual((reminder["id"], reminder["at"], reminder["detail"]),
                             (due["id"], app_api.stamp(due["fire_at"]), "Bring notes"))
            self.assertEqual(waiting.counts([NAME]), {"count": 1, "by_instance": {NAME: 1}})

    def test_work_badge_excludes_due_reminders_and_waiting_meetings(self):
        now = datetime.now().astimezone()
        fire_at = (now + timedelta(hours=1)).isoformat()
        with mock.patch.object(reminders, "_now", return_value=now):
            assigned = reminders.create(NAME, "Review agenda", fire_at, by=NAME)
            unassigned = reminders.create(None, "Call back", fire_at, by="operator")
        meeting = meetings.create({"mode": "inperson", "started": now.isoformat(), "device": "example", "ext": "caf"})
        with meetings._locked(meeting["id"]) as (folder, metadata):
            metadata.update(account=None, state="ready")
            meetings._save(folder, metadata)

        with mock.patch.object(reminders, "_now", return_value=now + timedelta(hours=2)):
            rows = waiting.items([NAME])
        self.assertCountEqual([(r["kind"], r["id"], r["instance"]) for r in rows], [
            ("reminder", assigned["id"], NAME), ("reminder", unassigned["id"], None),
            ("meeting", meeting["id"], None),
        ])
        self.assertEqual(waiting.count_items(rows), {"count": 0, "by_instance": {}})
        blocking = [{"kind": kind, "instance": NAME}
                    for kind in ("approval", "question", "ask", "draft", "contact", "new_kind")]
        self.assertEqual(waiting.count_items(rows + blocking), {"count": 6, "by_instance": {NAME: 6}})

    def test_sidebar_counts_due_reminder_only_on_reminders(self):
        now = datetime.now().astimezone()
        with mock.patch.object(reminders, "_now", return_value=now):
            reminder = reminders.create(NAME, "Review agenda", (now + timedelta(hours=1)).isoformat(), by=NAME)
        with mock.patch.object(reminders, "_now", return_value=now + timedelta(hours=2)):
            sidebar = self.get("/app/v1/instances")
            response = self.get(ROUTE)
        self.assertEqual(sidebar["waiting"], {"count": 0, "by_instance": {}})
        self.assertEqual(sidebar["reminders"]["due"], 1)
        self.assertEqual((response["count"], response["by_instance"]), (0, {}))
        self.assertEqual([(r["kind"], r["id"]) for r in response["items"]], [("reminder", reminder["id"])])

    def test_only_waiting_and_changed_logins_count_and_fill_clears_them(self):
        root = self.inst / NAME
        url = "https://new.example.test/private-path"
        original = logins.recipe("old.example.test", send={"headers": {"Authorization": "Basic {{basic}}"}})
        proposed = logins.recipe("new.example.test", login={"url": url, "form": {"auth": "{{basic}}"}},
                                 tokens={"session": "sid"}, send={"headers": {"Authorization": "{{session}}"}})
        username, password, token = "test-username", "test-password", "test-session-token"
        logins.propose(root, "waiting", proposed)
        for key in ("changed", "ready", "failed"):
            logins.propose(root, key, original)
            logins.fill(root, key, username, password, logins.digest(original))
        logins.propose(root, "changed", proposed)

        def mark_test_states(store):
            store["failed"]["problem"] = "Sign-in failed"
            store["changed"]["session"] = {"tokens": {"session": token}}
        store = core._change_secrets(root, mark_test_states)

        with mock.patch.object(core, "read_secrets", wraps=core.read_secrets) as read:
            response = self.get(ROUTE)
        read.assert_called_once_with(root)
        self.assertEqual([(r["kind"], r["id"], r["instance"], r["title"], r["detail"], r["at"])
                          for r in response["items"]], [
            ("login", f"{NAME}:waiting", NAME, "waiting", "Fill in the login for new.example.test",
             app_api.stamp(store["waiting"]["created"])),
            ("login", f"{NAME}:changed", NAME, "changed", "Approve the changed login for new.example.test", None),
        ])
        for value in (username, password, token, url, "old.example.test"):
            self.assertNotIn(value, json.dumps(response["items"]))
        self.assertEqual(self.get("/app/v1/instances")["waiting"], {"count": 2, "by_instance": {NAME: 2}})
        self.assertEqual((response["count"], response["by_instance"]), (2, {NAME: 2}))

        logins.fill(root, "waiting", username, password, logins.digest(proposed))
        self.assertEqual([r["id"] for r in self.get(ROUTE)["items"]], [f"{NAME}:changed"])
        logins.fill(root, "changed", "", "", logins.digest(proposed))
        self.assertEqual(self.get(ROUTE), {"count": 0, "by_instance": {}, "items": []})

    def test_a_login_that_needs_a_code_waits_for_the_operator(self):
        root = self.inst / NAME
        rec = logins.recipe("new.example.test", login={"url": "https://new.example.test/in", "form": {"c": "{{code}}"}},
                            tokens={"session": "sid"}, send={"headers": {"Authorization": "{{session}}"}})
        logins.propose(root, "coded", rec)
        logins.fill(root, "coded", "", "", logins.digest(rec))
        self.assertEqual([(r["id"], r["detail"], r["at"]) for r in self.get(ROUTE)["items"]],
                         [(f"{NAME}:coded", "Enter the sign-in code for new.example.test", None)])
        core._change_secrets(root, lambda s: s["coded"].update(session={"tokens": {"session": "t" * 9}, "at": 1.0}))
        self.assertEqual(self.get(ROUTE)["items"], [])

    def test_changed_ssh_host_counts_until_trusted(self):
        def key(byte):
            blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + byte * 32
            return "ssh-ed25519 " + base64.b64encode(blob).decode()

        ident = "h-1234abcd"
        core._modify_tool_settings(NAME, lambda data: data.update(ssh=[
            {"id": ident, "label": "Example host", "host": "ssh.example.test", "port": 22, "user": "example",
             "mode": "ask", "host_key": key(b"a"), "public": "", "changed": True},
        ]))
        with mock.patch.object(ssh, "hosts", wraps=ssh.hosts) as hosts:
            response = self.get(ROUTE)
        hosts.assert_called_once_with(NAME)
        row, = response["items"]
        self.assertEqual((row["kind"], row["id"], row["instance"], row["title"], row["detail"], row["at"]),
                         ("ssh", f"{NAME}:{ident}", NAME, "Example host",
                          "Its host key changed. Nothing connects until you review it", None))
        self.assertEqual((response["count"], response["by_instance"]), (1, {NAME: 1}))
        with mock.patch.object(core, "_tool_settings", wraps=core._tool_settings) as settings:
            sidebar = self.get("/app/v1/instances")
        settings.assert_called_once_with(NAME)
        self.assertEqual(sidebar["waiting"], {"count": 1, "by_instance": {NAME: 1}})
        with mock.patch.object(ssh, "_refuse_this_mac"):
            trusted = self.api(f"/app/v1/ssh/{NAME}/{ident}/trust", "POST", {"host_key": key(b"b")})
        self.assertEqual(trusted.status, 200, trusted.body)
        apns.refresh_widgets.assert_called_once()
        self.assertEqual(self.get(ROUTE), {"count": 0, "by_instance": {}, "items": []})

    def test_unreadable_login_store_leaves_other_instances_visible(self):
        bad = self.inst / "broken-example"
        bad.mkdir()
        core._write_secrets(bad, {})
        (bad / core.SECRETS_DIR / "secrets.json").write_text("{")
        logins.propose(self.inst / NAME, "example",
                       logins.recipe("example.test", send={"headers": {"Authorization": "{{password}}"}}))
        rows = waiting.items(["broken-example", NAME])
        self.assertEqual([(r["kind"], r["instance"]) for r in rows], [("login", NAME)])

    def test_held_unreadable_and_failed_contacts_only_count_in_contacts_summary(self):
        self.assertEqual(waiting.items([NAME]), [])
        self.assertFalse(contacts._dir().exists())
        at = int(time.time())
        contact = {"id": "contact-a", "name": "Example contact", "instance": NAME}
        ident = contact["id"]
        with contacts_messages._db() as db:
            for offset, (sender, state) in enumerate((("them", "held"), ("them", "unreadable"),
                                                       ("instance", "failed")), start=3):
                contacts_messages._insert(db, ident, at + offset, "2026-11-03", sender, "Hello", state)
        path = contacts._dir() / "operator.json"
        contacts._write(path, {"contacts": {ident: contact}})
        self.assertEqual(waiting.items([NAME]), [])
        self.assertEqual(waiting.counts([NAME]), {"count": 0, "by_instance": {}})
        self.assertEqual(contacts_messages.summaries()[ident], {"waiting": 3, "last_at": at + 5})

        with contacts_messages._db() as db:
            contacts_messages._insert(db, ident, at, "2026-11-03", "instance", "Hello", "waiting")
        with mock.patch.object(contacts, "_link") as link, mock.patch.object(contacts, "tick") as tick:
            row, = waiting.items([NAME])
        link.assert_not_called()
        tick.assert_not_called()
        self.assertEqual((row["kind"], row["id"], row["title"], row["detail"], row["at"]),
                         ("contact", ident, contact["name"], "1 message to approve", app_api.stamp(at)))
        self.assertEqual(waiting.count_items([row]), {"count": 1, "by_instance": {NAME: 1}})

        with contacts_messages._db() as db:
            contacts_messages._insert(db, ident, at + 1, "2026-11-03", "instance", "Again", "waiting")
        row, = waiting.items([NAME])
        self.assertEqual((row["detail"], row["at"]), ("2 messages to approve", app_api.stamp(at + 1)))
        contacts._write(path, {"contacts": {ident: {**contact, "removing": True}}})
        self.assertEqual(waiting.items([NAME]), [])

    def test_waiting_meetings_age_fallback_details_and_ignore(self):
        now = datetime.now().astimezone()
        recent = (now - timedelta(days=1)).isoformat()
        older = (now - timedelta(days=2)).isoformat()
        stale = (now - timedelta(days=core.WAITING_QUESTION_DAYS + 1)).isoformat()

        def ready(account, title, *, at=None, ended=None, created=stale, voices=3):
            row = meetings.create({"mode": "inperson", "started": created, "device": "example", "ext": "caf"})
            with meetings._locked(row["id"]) as (folder, metadata):
                metadata.update(account=account, title=title, state="ready", created=created, ended=ended)
                if at is not None:
                    metadata["ready_at"] = at
                meetings._save(folder, metadata)
                meetings._write_transcript(folder, {"speakers": {str(i): {} for i in range(voices)}}, "")
            return row["id"]

        filed = ready("example", "Filed", at=stale)
        unfiled = ready(None, "", at=stale)
        both = ready(None, "Both **literal**", at=recent)
        legacy = ready("example", "Legacy", ended=older, voices=1)
        created = (now - timedelta(hours=12)).isoformat()
        created_only = ready("example", "Created", created=created, voices=1)
        broken = ready(None, "Broken", at=recent)
        (self.sup / "meetings" / broken / "meeting.json").write_text("{")
        self.question("open.md")
        result = self.get(ROUTE)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["by_instance"], {NAME: 1})
        question, *rows = result["items"]
        self.assertEqual(question["kind"], "question")
        self.assertIsNone(question["voices"])
        self.assertEqual([(r["id"], r["title"], r["detail"], r["voices"], r["at"]) for r in rows], [
            (unfiled, "Untitled meeting", "Needs an account", 0, app_api.stamp(stale)),
            (legacy, "Legacy", "1 voice to name", 1, app_api.stamp(older)),
            (both, "Both **literal**", "Needs an account · 3 voices to name", 3, app_api.stamp(recent)),
            (created_only, "Created", "1 voice to name", 1, app_api.stamp(created)),
        ])
        self.assertTrue(all(r["kind"] == "meeting" and r["instance"] is None for r in rows))
        self.assertEqual(meetings.counts(), {"processing": 0, "unfiled": 2, "waiting": 4})
        sidebar = self.get("/app/v1/instances")
        self.assertEqual(sidebar["meetings"], meetings.counts())
        self.assertEqual(sidebar["waiting"], {"count": 1, "by_instance": {NAME: 1}})

        # An already cached meeting ages out without a metadata or transcript rewrite.
        with mock.patch.object(meetings, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now + timedelta(days=core.WAITING_QUESTION_DAYS - 1, seconds=1)
            self.assertEqual(meetings.counts(), {"processing": 0, "unfiled": 2, "waiting": 3})
            self.assertEqual([r["id"] for r in waiting.items([NAME]) if r["kind"] == "meeting"],
                             [unfiled, both, created_only])
        apns.refresh_widgets.reset_mock()
        skipped = [f"meeting:{unfiled}", f"meeting:{filed}", f"meeting:{broken}", "meeting:missing"]
        ids = [*skipped, f"meeting:{both}", f"meeting:{legacy}"]
        self.assertEqual(self.get(IGNORE_ROUTE, method="POST", data={"items": ids}),
                         {"ignored": 2, "skipped": skipped})
        apns.refresh_widgets.assert_called_once_with()
        self.assertIs(meetings.get(both)["names_left"], True)
        self.assertNotIn("names_left", meetings.get(unfiled))
        rows = [r for r in self.get(ROUTE)["items"] if r["kind"] == "meeting"]
        self.assertEqual([(r["id"], r["voices"]) for r in rows], [(unfiled, 0), (both, 0), (created_only, 1)])
        self.assertEqual(meetings.counts()["waiting"], len(rows))

    def test_source_error_is_logged_and_other_items_are_returned(self):
        self.question("open.md")
        with mock.patch.object(calendar_proposals, "pending_rows", side_effect=OSError("approval read failed")), \
             mock.patch.object(core, "log") as log:
            result = self.get(ROUTE)
        self.assertEqual([row["kind"] for row in result["items"]], ["question"])
        log.assert_called_once_with("waiting: approval: OSError: approval read failed")

    def test_app_routes_include_paused_instances_and_support_etags(self):
        self.question("open.md")
        (self.sup / f"paused-{NAME}").touch()
        self.error(self.api(ROUTE, bearer=False), 401, "unpaired")
        response = self.api(ROUTE)
        self.assertEqual(response.status, 200)
        result = json.loads(response.body)
        rows = result.pop("items")
        self.assertEqual([row["id"] for row in rows], ["sopen.md"])
        self.assertEqual(result, {"count": 1, "by_instance": {NAME: 1}})
        self.assertEqual(self.api(ROUTE, headers={"if-none-match": response.headers["ETag"]}).status, 304)
        with mock.patch.object(messages, "history", wraps=messages.history) as history:
            sidebar = self.get("/app/v1/instances")
            history.assert_called_once()
        self.assertEqual(sidebar["instances"], [])
        self.assertEqual(sidebar["waiting"], result)

    def test_old_question_is_hidden_but_archived_by_ignore_zero(self):
        self.question("fresh.md", at=AT)
        self.question("stale.md", at="2026-10-26T14:00:00")
        self.assertEqual([r["id"] for r in waiting.items([NAME])], ["sfresh.md"])
        self.assertTrue((self.sup / "operator-inbox" / "stale.md").is_file())
        self.assertFalse((self.sup / "dismissals.jsonl").exists())

        with mock.patch.object(core, "WAITING_QUESTION_DAYS", 2):
            self.question("three-days.md", at="2026-10-31T14:00:00")
            self.assertEqual([r["id"] for r in waiting.items([NAME])], ["sfresh.md"])

        response = self.api(IGNORE_ROUTE, "POST", {"older_than_days": 0})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"ignored": 3, "skipped": []})
        for file in ("fresh.md", "stale.md", "three-days.md"):
            self.assertFalse((self.sup / "operator-inbox" / file).exists())
            self.assertTrue((self.sup / "operator-inbox" / "read" / file).is_file())

    def test_superseded_question_in_thread_or_main_is_hidden(self):
        self.chat([{"role": "user", "ts": "2026-11-03T14:05:00", "content": "Go ahead."}], cid="web-later")
        self.chat([
            {"role": "user", "ts": "2026-11-03T13:55:00", "content": "Earlier."},
            {"role": "assistant", "ts": "2026-11-03T14:05:00", "content": "Reply."},
            {"role": "user", "ts": "not-a-timestamp", "content": "Bad stamp."},
        ], cid="web-earlier")
        self.question("thread-superseded.md", thread="web-later")
        self.question("thread-open.md", thread="web-earlier")

        main = web_chat.from_chat(NAME, create=True)
        main["turns"] = [
            {"role": "user", "ts": "2026-11-03T13:55:00", "content": "Earlier in main."},
            {"role": "assistant", "ts": "2026-11-03T14:05:00", "content": "Assistant later."},
        ]
        web_chat.save(main)
        self.question("main-q.md")

        self.assertEqual({r["id"] for r in waiting.items([NAME])}, {"sthread-open.md", "smain-q.md"})
        self.assertTrue((self.sup / "operator-inbox" / "thread-superseded.md").is_file())

        main["turns"].append({"role": "user", "ts": "2026-11-03T14:10:00", "content": "Later in main."})
        web_chat.save(main)
        self.assertEqual([r["id"] for r in waiting.items([NAME])], ["sthread-open.md"])
        self.assertTrue((self.sup / "operator-inbox" / "main-q.md").is_file())

    def test_ignore_by_key_archives_records_dismissal_and_clears_open(self):
        thread = self.chat([], cid="web-ask")
        self.question("ask.md", thread=thread["id"])
        self.question("q 1#.md")
        self.question("keep.md")

        before = next(m for m in messages.history() if m["file"] == "ask.md")
        self.assertTrue(web_chat.message_item(NAME, before, {})["open"])

        response = self.api(IGNORE_ROUTE, "POST", {"questions": ["sask.md", "sq%201%23.md"]})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"ignored": 2, "skipped": []})

        for file in ("ask.md", "q 1#.md"):
            self.assertFalse((self.sup / "operator-inbox" / file).exists())
            self.assertTrue((self.sup / "operator-inbox" / "read" / file).is_file())
        self.assertTrue((self.sup / "operator-inbox" / "keep.md").is_file())

        dismissals = [json.loads(line) for line in (self.sup / "dismissals.jsonl").read_text().splitlines()]
        self.assertEqual([(d["action"], d["ref"]) for d in dismissals], [("archive", "ask.md"), ("archive", "q 1#.md")])

        self.assertEqual([r["id"] for r in self.get(ROUTE)["items"]], ["skeep.md"])
        after = next(m for m in messages.history() if m["file"] == "ask.md")
        self.assertFalse(web_chat.message_item(NAME, after, {})["open"])
        feed_item = next(i for i in self.get(f"/app/v1/chat/{NAME}/{thread['id']}")["items"] if i.get("file") == "ask.md")
        self.assertFalse(feed_item["open"])

    def test_ignore_older_than_days_archives_only_older_questions(self):
        self.question("recent.md", at="2026-11-01T15:00:00")
        self.question("boundary.md", at="2026-10-31T15:00:00")
        self.question("old.md", at="2026-10-30T14:00:00")
        self.question("ancient.md", at="2026-10-20T14:00:00")
        self.question("foreign-old.md", at="2026-10-20T14:00:00", frm="foreign")
        self.message("2026-10-20T14:00:00", "old-note.md", "Just a note.", read=False, talk=None)

        response = self.api(IGNORE_ROUTE, "POST", {"older_than_days": 3})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"ignored": 2, "skipped": []})

        for file in ("old.md", "ancient.md"):
            self.assertFalse((self.sup / "operator-inbox" / file).exists())
            self.assertTrue((self.sup / "operator-inbox" / "read" / file).is_file())
        for file in ("recent.md", "boundary.md", "foreign-old.md", "old-note.md"):
            self.assertTrue((self.sup / "operator-inbox" / file).is_file())
        dismissals = [json.loads(line) for line in (self.sup / "dismissals.jsonl").read_text().splitlines()]
        self.assertEqual({(d["action"], d["ref"]) for d in dismissals}, {("archive", "old.md"), ("archive", "ancient.md")})

    def test_ignore_skips_bad_non_question_path_like_and_unlisted_keys(self):
        self.message(AT, "note.md", "A plain note.", read=False, talk=None)
        self.question("foreign.md", frm="foreign")
        self.question("archived.md", read=True)
        self.question("valid.md")
        escape = self.sup / "escape.md"
        escape.write_text("keep")

        bad_keys = [
            "not-a-key", "s", "smissing.md", "snote.md",
            "s../escape.md", "s..%2Fescape.md", "sa/b.md",
            "sforeign.md", "sarchived.md",
        ]
        response = self.api(IGNORE_ROUTE, "POST", {"questions": [*bad_keys, "svalid.md", "svalid.md"]})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"ignored": 1, "skipped": [*bad_keys, "svalid.md"]})

        self.assertTrue((self.sup / "operator-inbox" / "read" / "valid.md").is_file())
        self.assertTrue((self.sup / "operator-inbox" / "note.md").is_file())
        self.assertTrue((self.sup / "operator-inbox" / "foreign.md").is_file())
        self.assertTrue(escape.is_file())

    def test_ignore_rejects_bad_bodies_and_requires_auth(self):
        self.error(self.api(IGNORE_ROUTE, "POST", {"older_than_days": 0}, bearer=False), 401, "unpaired")
        self.error(self.api(IGNORE_ROUTE, "GET"), 405, "method")
        for payload in (
            {},
            {"questions": ["sopen.md"], "older_than_days": 1},
            {"questions": "sopen.md"},
            {"questions": [1]},
            {"older_than_days": -1},
            {"older_than_days": True},
            {"older_than_days": 1.5},
            {"older_than_days": "3"},
            {"unknown": 1},
            {"questions": [], "extra": 1},
        ):
            with self.subTest(payload=payload):
                self.error(self.api(IGNORE_ROUTE, "POST", payload), 400, "bad_request")
        self.error(self.api(IGNORE_ROUTE, "POST", body=b"not json"), 400, "bad_request")
        self.error(self.api(IGNORE_ROUTE, "POST", body=b"[]"), 400, "bad_request")
