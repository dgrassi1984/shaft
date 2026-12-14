"""Waiting items and sidebar counts from isolated supervisor stores."""
import json
import time
from datetime import datetime, timedelta
from unittest import mock

from supervisor import app_api, calendar_proposals, contacts, contacts_messages, core, messages
from supervisor import questions, reminders, waiting, web_chat
from supervisor.tests.test_app_api import AppTest

NAME = "wisp"
AT = "2026-11-03T14:00:00"
ROUTE = "/app/v1/waiting"


class WaitingTest(AppTest):
    def question(self, file, text="Which date?", **fields):
        return self.message(AT, file, text, kind="question", **{"read": False, "talk": None, **fields})

    def test_questions_use_feed_keys_and_open_chat_placement(self):
        thread = self.chat([], cid="web-question", talks=["api-thread"])
        self.chat([], cid="web-ended", state="ended", talks=["api-ended"])
        self.chat([], cid="web-foreign", instance="foreign")
        main = web_chat.from_chat(NAME, create=True)
        free = self.question("q 1#.md", "\n \n" + "x" * 121 + "\nSecond line")
        self.question("direct.md", thread=thread["id"])
        self.question("talk.md", talk="api-thread")
        self.question("main.md", thread=main["id"])
        self.question("ended.md", talk="api-ended")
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
        })
        self.assertEqual({k: r["cid"] for k, r in rows.items()}, {
            key: "from", "sdirect.md": thread["id"], "stalk.md": thread["id"], "smain.md": "from",
            "sended.md": "from", "srerouted.md": "from", "sforeign.md": "from",
        })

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

    def test_pending_approval_and_due_reminders(self):
        with mock.patch.object(calendar_proposals, "_notify") as notify:
            proposal = calendar_proposals.create(
                NAME, "calendar_create", {"account": "example", "calendar": "example"}, None,
                {"body": {"summary": "Review", "start": {"date": "2027-01-11"}, "end": {"date": "2027-01-12"}}},
                "Review", [], {},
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
            self.assertEqual((approval["kind"], approval["id"], approval["title"], approval["until"]),
                             ("approval", proposal["id"], "Create event: Review", app_api.stamp(proposal["expires_at"])))
            self.assertEqual((unassigned["id"], unassigned["instance"]), (global_due["id"], None))
            self.assertEqual((reminder["id"], reminder["at"], reminder["detail"]),
                             (due["id"], app_api.stamp(due["fire_at"]), "Bring notes"))
            self.assertEqual(waiting.counts([NAME]), {"count": 3, "by_instance": {NAME: 2}})

    def test_contacts_use_local_waiting_counts(self):
        self.assertEqual(waiting.items([NAME]), [])
        self.assertFalse(contacts._dir().exists())
        at = int(time.time())
        contact = {"id": "contact-a", "name": "Example contact", "instance": NAME}
        with contacts_messages._db() as db:
            contacts_messages._insert(db, contact["id"], at, "2026-11-03", "them", "Hello", "waiting")
            contacts_messages._insert(db, contact["id"], at + 1, "2026-11-03", "them", "Again", "held")
        contacts._write(contacts._dir() / "operator.json", {"contacts": {contact["id"]: contact}})
        with mock.patch.object(contacts, "_link") as link, mock.patch.object(contacts, "tick") as tick:
            row, = waiting.items([NAME])
        link.assert_not_called()
        tick.assert_not_called()
        self.assertEqual((row["kind"], row["id"], row["title"], row["detail"], row["at"]),
                         ("contact", contact["id"], contact["name"], "2 messages waiting", app_api.stamp(at + 1)))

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
