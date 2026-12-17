"""Forking a message through the native chat API."""
import json
from unittest import mock

from supervisor import messages, web_chat
from supervisor.tests import test_app_api as app


class ForkThreadTest(app.AppTest):
    def fork(self, cid, key, **extra):
        return self.api("/app/v1/chat/wisp/new", "POST", {"fork": {"cid": cid, "key": key}, **extra})

    def test_user_turn_in_a_thread_keeps_its_context_and_the_next_message(self):
        source = self.chat([
            app.turn("user", "2026-11-03T14:00:00", "Start with March."),
            app.turn("assistant", "2026-11-03T14:01:00", "March matches."),
            app.turn("user", "2026-11-03T14:02:00", "Expanded text", shown="\n> 1. Check April\nKeep the receipts."),
            app.turn("assistant", "2026-11-03T14:03:00", "Later reply."),
        ], title="Ledger")
        key = self.get(f"/app/v1/chat/wisp/{app.CID}")["items"][2]["key"]
        response = self.fork(app.CID, key)
        self.assertEqual(response.status, 200, response.body)
        made = json.loads(response.body)
        cid = made["chat"]["id"]
        self.assertEqual(made, {"said": "thread created", "chat": {"id": cid, "title": "Check April"}})
        view = self.get(f"/app/v1/chat/wisp/{cid}")
        quote = {"cid": app.CID, "title": "Ledger", "key": key, "by": "operator",
                 "text": "\n> 1. Check April\nKeep the receipts."}
        self.assertEqual(view["chat"]["forked"], quote)
        self.assertEqual(view["items"], [])

        source["title"] = "April ledger"
        source["turns"][2]["shown"] = "Edited later."
        web_chat.save(source)
        with mock.patch.object(web_chat, "_end_at_api", return_value=(202, {})):
            self.get("/app/v1/chat/wisp/clear", method="POST", data={"cid": app.CID})
        self.assertEqual(self.get(f"/app/v1/chat/wisp/{cid}")["chat"]["forked"], {**quote, "title": "April ledger"})
        response = self.send(text="Use the same report.", cid=cid)
        self.assertEqual(response.status, 200, response.body)
        chat = web_chat.load(cid)
        prompt = web_chat._api_messages(chat)
        [note] = [m for m in prompt if m["content"].startswith("The operator started this thread")]
        self.assertEqual(note["role"], "system")
        self.assertIn(f"«Ledger» (read_thread(id='{app.CID}')", note["content"])
        self.assertIn("Just before it:\noperator: Start with March.\ninstance: March matches.\n"
                      "The message he started it from, written by him at 2026-11-03 14:02:\n"
                      + quote["text"] + "\nPick up from that message here.", note["content"])
        self.assertEqual(prompt[-1], {"role": "user", "content": chat["turns"][0]["content"]})
        self.assertTrue(prompt[-1]["content"].startswith("Use the same report."))

    def test_sent_in_main_can_be_forked_before_main_has_turns(self):
        self.message("2026-11-03T14:00:00", "note.md", "Look at the fees.", frm="operator", to="wisp",
                     talk=None, via=messages.BACKGROUND)
        self.message("2026-11-03T14:01:00", "cycle.md", "The fees match.", talk=None)
        main = self.get("/app/v1/from/wisp")
        self.assertIsNone(main["chat"])
        item = main["items"][-1]
        self.assertEqual(item["type"], "sent")
        made = self.get("/app/v1/chat/wisp/new", method="POST",
                        data={"fork": {"cid": "from", "key": item["key"]}, "title": "Fee review"})
        cid = made["chat"]["id"]
        self.assertEqual(made["chat"]["title"], "Fee review")
        chat = web_chat.load(cid)
        self.assertEqual(chat["forked_from"]["cid"], web_chat.from_chat("wisp")["id"])
        self.assertEqual(chat["forked_from"]["context"], [{"by": "operator", "text": "Look at the fees."}])
        self.assertEqual(self.get(f"/app/v1/chat/wisp/{cid}")["chat"]["forked"],
                         {"cid": "from", "title": "wisp", "key": item["key"], "by": "instance", "text": "The fees match."})
        [note] = web_chat._api_messages(chat)
        self.assertIn("written by you at 2026-11-03 14:01:\nThe fees match.", note["content"])

    def test_whole_feed_and_snapshot_limits(self):
        line = "A repeated phrase " * 4
        text = f"### {line.strip()}\n" + "x" * 4000
        self.chat([app.turn("user", "2026-11-03T14:00:00", str(i) * 650) for i in range(8)]
                  + [app.turn("assistant", "2026-11-03T14:01:00", text)]
                  + [app.turn("user", "2026-11-03T14:02:00", "After") for _ in range(web_chat.CHAT_WINDOW)])
        self.assertNotIn("a8", {item["key"] for item in self.get(f"/app/v1/chat/wisp/{app.CID}")["items"]})
        made = self.get("/app/v1/chat/wisp/new", method="POST", data={"fork": {"cid": app.CID, "key": "a8"}})
        self.assertEqual(made["chat"]["title"], "A repeated phrase A repeated phrase A repeated phrase A…")
        fork = web_chat.load(made["chat"]["id"])["forked_from"]
        self.assertEqual(fork["text"], text[:4000])
        self.assertEqual(fork["context"], [{"by": "operator", "text": str(i) * 600} for i in range(2, 8)])

    def test_unknown_key_non_message_and_blank_text_are_refused(self):
        self.chat([app.turn("user", "2026-11-03T14:00:00", " ")], state="ended", ended="2026-11-03T14:30:00")
        for key in ("missing", "ended", "u0"):
            with self.subTest(key=key):
                self.error(self.fork(app.CID, key), 409, "refused")
        self.assertEqual(web_chat.chats("wisp")[0]["id"], app.CID)
        self.assertEqual(web_chat.threads("wisp"), [])

    def test_foreign_source_is_not_found(self):
        self.chat([app.turn("user", "2026-11-03T14:00:00", "Private")], instance="other")
        self.error(self.fork(app.CID, "u0"), 404, "not_found")
        self.assertEqual(web_chat.chats("wisp"), [])

    def test_plain_new_keeps_its_response_and_has_no_quote(self):
        made = self.get("/app/v1/chat/wisp/new", method="POST", data={})
        cid = made["chat"]["id"]
        self.assertEqual(made, {"said": "thread created", "chat": {"id": cid, "title": "New thread"}})
        self.assertNotIn("forked_from", web_chat.load(cid))
        self.assertIsNone(self.get(f"/app/v1/chat/wisp/{cid}")["chat"]["forked"])
