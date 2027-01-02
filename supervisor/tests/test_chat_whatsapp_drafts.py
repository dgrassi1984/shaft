"""Drafts for the operator's own conversations (outbox.py): a Google Chat draft is sent as the operator only on his
request (its card's Send, or his words in a later turn of a conversation), a WhatsApp draft never by SHAFT. No real
Google call, archive or saved account."""
import json
import tempfile
import shutil
import unittest
import urllib.error
import urllib.parse
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import core, google, outbox
from supervisor.tests.test_gchat import FakeChat, answer
from supervisor.tests.test_mail import MailCase

SEND_SCOPES = ' '.join((google.CHAT_SPACES, google.CHAT_MESSAGES, google.CHAT_MEMBERS, google.CHAT_SEND))
CARD_FILE = "20261215-090000-000000-from-wisp.md"
CHAT_APP_NOT_FOUND = ("Google Chat app not found. To create a Chat app, you must turn on the Chat API "
                      "and configure the app in the Google Cloud console.")


class SendingChat(FakeChat):
    """FakeChat that also takes the one write SHAFT makes: a new message in a conversation."""

    def __init__(self):
        super().__init__()
        self.posted = []
        self.post_error = None

    def __call__(self, req, timeout=30):
        url = urllib.parse.urlsplit(req.full_url)
        path = urllib.parse.unquote(url.path.removeprefix('/v1/'))
        if req.get_method() == 'POST' and path.endswith('/messages'):
            if self.post_error:
                status, detail = self.post_error
                raise urllib.error.HTTPError(req.full_url, status, 'missing', {},
                                             answer({'error': {'message': detail}}))
            self.posted.append((path, dict(urllib.parse.parse_qsl(url.query)), json.loads(req.data)))
            return answer({'name': f'{path}/sent1', 'text': json.loads(req.data)['text']})
        return super().__call__(req, timeout)


class WriteListTest(unittest.TestCase):
    def test_only_a_new_message_is_an_allowed_chat_write(self):
        google.check_drive_write("POST", "https://chat.googleapis.com/v1/spaces/AAAA/messages")
        for method, url in (("PATCH", "https://chat.googleapis.com/v1/spaces/AAAA/messages/m1"),
                            ("DELETE", "https://chat.googleapis.com/v1/spaces/AAAA/messages/m1"),
                            ("POST", "https://chat.googleapis.com/v1/spaces/AAAA/messages/m1/reactions"),
                            ("POST", "https://chat.googleapis.com/v1/spaces/AAAA/members"),
                            ("POST", "https://chat.googleapis.com/v1/spaces/../messages"),
                            ("POST", "https://chat.googleapis.com/v1/spaces")):
            with self.subTest(method=method, url=url), self.assertRaises(google.ForbiddenWrite):
                google.check_drive_write(method, url)

    def test_login_asks_the_send_scope(self):
        self.assertIn(google.CHAT_SEND, google.SCOPES)
        self.assertEqual(google.SCOPE_NAMES[google.CHAT_SEND], "chat.messages.create")
        self.assertIn(google.CHAT_SEND, google.LATER_SCOPES)   # older logins keep reading without it


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.sup = Path(tempfile.mkdtemp(prefix="shaft-outbox-")).resolve()
        self.addCleanup(shutil.rmtree, self.sup, True)
        p = mock.patch.object(core, "SUP_DIR", self.sup)
        p.start()
        self.addCleanup(p.stop)

    def draft(self, **kw):
        return outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="Ciao, a domani",
                          account="work", space="room", **kw)

    def test_sendable_only_in_a_later_turn_of_a_conversation(self):
        d = self.draft(talk="api-1", turn="t1")
        self.assertIn("same reply", outbox.sendable(d, "api-1", "t1"))
        self.assertIn("in a conversation with you", outbox.sendable(d, None, "t2"), "never from a cycle")
        self.assertEqual(outbox.sendable(d, "api-1", "t2"), "")
        self.assertIn("same reply", outbox.sendable(d, "api-1", "t2", began=d["created"]), "the message went on")
        self.assertEqual(outbox.sendable(d, "api-1", "t2", began="2999-01-01T00:00:00"), "")
        made_in_cycle = self.draft(talk=None, turn="c1")
        self.assertEqual(outbox.sendable(made_in_cycle, "api-9", "t9"), "")
        outbox.update("wisp", d["id"], state="discarded")
        self.assertIn("discarded", outbox.sendable(outbox.get("wisp", d["id"]), "api-1", "t3"))

    def test_whatsapp_draft_is_never_sendable(self):
        d = outbox.new("wisp", "whatsapp", conversation="whatsapp/0123456789abcdef", label="Anna", text="ciao")
        with self.assertRaises(outbox.Refused):
            outbox.sendable(d, "api-1", "t2")

    def test_limits_and_unknown_ids(self):
        with self.assertRaises(outbox.Refused):
            outbox.new("wisp", "gchat", conversation="work/room", label="r", text="x" * (outbox.TEXT_MAX + 1))
        with self.assertRaises(outbox.Refused):
            outbox.new("wisp", "gchat", conversation="work/room", label="r", text="   ")
        for bad in ("", "d-zz", "../x", "d-0123456789ab"):
            with self.subTest(bad=bad), self.assertRaises(outbox.Refused):
                outbox.get("wisp", bad)

    def test_signature_preserves_name_and_existing_tag(self):
        self.assertEqual(outbox.signed_text("wisp-2", "hi"), "[Sent by Wisp-2]\nhi")
        self.assertEqual(outbox.signed_text("wisp", "[Sent by Wisp]\nhi"), "[Sent by Wisp]\nhi")

    def test_whatsapp_link_writes_the_text_and_opens_the_person(self):
        self.assertEqual(outbox.whatsapp_link("393331234567", "Ciao & a domani?"),
                         "https://wa.me/393331234567?text=Ciao%20%26%20a%20domani%3F")
        self.assertEqual(outbox.whatsapp_link(None, "hi"), "https://wa.me/?text=hi")
        d = outbox.new("wisp", "whatsapp", conversation="whatsapp/0123456789abcdef", label="Anna", text="ciao\n\nci sei?")
        note = outbox.whatsapp_note(d, None)
        self.assertIn("WhatsApp asks which chat", note)
        self.assertIn("\n```literal\nciao\n\nci sei?\n```\n", note)


class DraftBrokerTest(MailCase):
    """gchat_draft, gchat_send and whatsapp_draft through the broker: wisp granted work with send, a fake Chat behind
    google.urlopen, the card's delivery captured."""

    def fake_gmail(self):
        self.fake = SendingChat()
        return self.fake

    def setUp(self):
        super().setUp()
        from supervisor import broker
        self.broker_module = broker
        core.set_gchat_grants('wisp', [{'account': 'work', 'send': True}])
        google._save_account('work', {'address': 'operator@work.example', 'client': 'work', 'refresh_token': 'rt',
                                      'scope': SEND_SCOPES})
        self.fake.page_size = 100
        self.fake.spaces = [{'name': 'spaces/room', 'spaceType': 'SPACE', 'displayName': 'Project room'}]
        self.cards = []
        for p in (mock.patch.object(core, 'INSTANCES', self.root.parent),
                  mock.patch.object(google.Account, 'token', return_value='token')):
            p.start()
            self.addCleanup(p.stop)

    def capture_cards(self):
        def card(b, to, text, kind="note", attachments=None, urgent=False, conversation="", choices=None, **kw):
            self.cards.append({"to": to, "text": text, "kind": kind, "choices": choices, "conversation": conversation,
                               **kw})
            return f"delivered to the operator ({kind}); message_file {CARD_FILE}"
        p = mock.patch.object(self.broker_module.Broker, '_send_message', card)
        p.start()
        self.addCleanup(p.stop)

    def names(self, b):
        return {s['function']['name'] for s in b.tool_specs()}

    def test_tools_need_the_send_grant(self):
        core.set_gchat_grants('wisp', [{'account': 'work'}])
        b = self.broker()
        self.assertFalse({'gchat_draft', 'gchat_send'} & self.names(b))
        self.assertIn('for drafts the operator sends',
                      self.refused(b, 'gchat_draft', {'conversation': 'work/room', 'text': 'hi'}))
        core.set_gchat_grants('wisp', [{'account': 'work', 'send': True}])
        self.assertTrue({'gchat_draft', 'gchat_send'} <= self.names(b))

    def test_draft_shows_a_card_and_sends_nothing(self):
        self.capture_cards()
        b = self.broker()
        out = self.ok(b, 'gchat_draft', {'conversation': 'work/room', 'text': 'SECRET-DRAFT ci vediamo alle 10'})
        self.assertEqual(self.fake.posted, [], "a draft is never sent by itself")
        [card] = self.cards
        self.assertEqual(card["kind"], "question")
        self.assertEqual([o["label"] for o in card["choices"]["options"]], [outbox.SEND, outbox.DISCARD])
        self.assertIn("Google Chat draft to Project room", card["text"])
        self.assertIn("\n```literal\nSECRET-DRAFT ci vediamo alle 10\n```\n", card["text"])
        [d] = json.loads((self.sup / "drafts" / "wisp.json").read_text())
        self.assertEqual((d["state"], d["card"], d["space"], d["account"]), ("pending", CARD_FILE, "room", "work"))
        self.assertIn(d["id"], out)
        self.assertNotIn("SECRET-DRAFT", (self.sup / "broker.log").read_text(), "the log keeps sizes, never the text")

    def assert_draft_card_without_prior_send_message(self, tool, conversation, state):
        b = self.broker()
        self.assertNotIn("send_message", b.counts)
        with mock.patch.multiple(
            b,
            _message_stamp=mock.Mock(return_value=datetime(2026, 12, 15, 9)),
            _operator_sent_today=mock.Mock(return_value=0),
            _conversation_target=mock.Mock(return_value=(None, None, "")),
            _check_orders=mock.Mock(return_value=(None, "")),
            _deliver=mock.Mock(return_value=None),
            _push_usage=mock.Mock(return_value=None),
            _waited_share=mock.Mock(return_value=None),
        ):
            self.ok(b, tool, {'conversation': conversation, 'text': 'A domani'})
            b._deliver.assert_called_once()
        [draft] = json.loads((self.sup / "drafts" / "wisp.json").read_text())
        self.assertEqual((draft["state"], draft["card"]), (state, CARD_FILE))

    def test_gchat_draft_card_without_prior_send_message_20261217(self):
        self.assert_draft_card_without_prior_send_message('gchat_draft', 'work/room', 'pending')

    def test_whatsapp_draft_card_without_prior_send_message_20261217(self):
        from supervisor import messengers
        convo = messengers.Conversation("0123456789abcdef", "393331234567@s.whatsapp.net", "Anna", "dm", None)
        store = mock.Mock(app="whatsapp")
        store.conversations.return_value = [convo]
        store.number.return_value = "393331234567"
        core.set_messenger_grants('wisp', [{'app': 'whatsapp', 'chat': messengers.ALL}])
        with mock.patch.object(messengers, 'store', return_value=store):
            self.assert_draft_card_without_prior_send_message('whatsapp_draft', f'whatsapp/{convo.id}', 'shown')

    def test_send_only_on_a_later_turn_of_a_conversation(self):
        self.capture_cards()
        b = self.broker()
        b.talk_id = "api-1"
        self.ok(b, 'gchat_draft', {'conversation': 'work/room', 'text': 'ok, confermo'})
        did = json.loads((self.sup / "drafts" / "wisp.json").read_text())[-1]["id"]
        self.assertIn("same reply", self.refused(b, 'gchat_send', {'id': did}))
        cycle = self.broker()
        self.assertIn("in a conversation with you", self.refused(cycle, 'gchat_send', {'id': did}))
        self.assertEqual(self.fake.posted, [])
        b.turn = "next-reply"                       # the operator wrote again: a warm session's next reply
        self.assertIn("sent to Project room", self.ok(b, 'gchat_send', {'id': did}))
        [(path, params, body)] = self.fake.posted
        self.assertEqual((path, params, body), ("spaces/room/messages", {"requestId": f"shaft-{did}"},
                                                {"text": "ok, confermo"}))
        self.assertEqual(outbox.get("wisp", did)["state"], "sent")
        self.assertIn("already", self.refused(b, 'gchat_send', {'id': did}))
        self.assertEqual(len(self.fake.posted), 1)

    def test_send_in_words_reports_earlier_edited_post_after_lost_answer(self):
        from supervisor import gchat
        b = self.broker()
        b.talk_id = "api-1"
        draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="Original",
                           account="work", space="room", talk=b.talk_id, turn="old")
        with mock.patch.object(gchat, "send", side_effect=[OSError("lost"), {"text": "SECRET-EDIT"}]):
            with self.assertRaises(OSError):
                outbox.send_gchat("wisp", draft, None, "card", text="SECRET-EDIT")
            result = self.ok(b, "gchat_send", {"id": draft["id"]})
        self.assertIn("The operator edited the draft and sent it to Project room in Google Chat", result)
        self.assertIn("> SECRET-EDIT", result)
        self.assertIn("> SECRET-EDIT", self.refused(b, "gchat_send", {"id": draft["id"]}))
        self.assertNotIn("SECRET-EDIT", (self.sup / "broker.log").read_text())

    def test_words_send_losing_to_an_edited_card_send_says_what_went_out(self):
        b = self.broker()
        b.talk_id = "api-1"
        draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="Original",
                           account="work", space="room", talk=b.talk_id, turn="old")

        def card_won(*a, **kw):
            outbox.update("wisp", draft["id"], state="sent", sent="2026-12-15T09:01:00", text="Edited",
                          original="Original")
            raise outbox.Refused("this draft was sent already")
        with mock.patch.object(outbox, "send_gchat", card_won):
            self.assertIn("> Edited", self.refused(b, "gchat_send", {"id": draft["id"]}))

    def test_signed_draft_preview_and_send_in_words(self):
        self.capture_cards()
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        b = self.broker()
        b.talk_id = "api-1"
        text = "x" * outbox.TEXT_MAX
        out = self.ok(b, "gchat_draft", {"conversation": "work/room", "text": text})
        self.assertIn("[Sent by Wisp]", out)
        self.assertIn("Do not write that tag yourself", out)
        self.assertIn("\n```literal\n[Sent by Wisp]\n" + text + "\n```\n", self.cards[-1]["text"])
        [draft] = json.loads((self.sup / "drafts" / "wisp.json").read_text())
        self.assertEqual(draft["text"], text)
        b.turn = "next-reply"
        self.ok(b, "gchat_send", {"id": draft["id"]})
        self.assertEqual(self.fake.posted[-1][2], {"text": "[Sent by Wisp]\n" + text})
        self.assertEqual(outbox.get("wisp", draft["id"])["text"], text)

    def test_already_signed_draft_is_sent_once_with_the_tag(self):
        self.capture_cards()
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        b = self.broker()
        b.talk_id = "api-1"
        text = "[Sent by Wisp]\nhi"
        self.ok(b, "gchat_draft", {"conversation": "work/room", "text": text})
        self.assertEqual(self.cards[-1]["text"].count("[Sent by Wisp]"), 1)
        [draft] = json.loads((self.sup / "drafts" / "wisp.json").read_text())
        b.turn = "next-reply"
        self.ok(b, "gchat_send", {"id": draft["id"]})
        self.assertEqual(self.fake.posted[-1][2], {"text": text})

    def test_signature_removed_before_send_in_words(self):
        self.capture_cards()
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        b = self.broker()
        b.talk_id = "api-1"
        self.ok(b, "gchat_draft", {"conversation": "work/room", "text": "hi"})
        self.assertIn("\n```literal\n[Sent by Wisp]\nhi\n```\n", self.cards[-1]["text"])
        [draft] = json.loads((self.sup / "drafts" / "wisp.json").read_text())
        core.set_gchat_grants("wisp", [{"account": "work", "send": True}])
        b.turn = "next-reply"
        self.ok(b, "gchat_send", {"id": draft["id"]})
        self.assertEqual(self.fake.posted[-1][2], {"text": "hi"})

    def test_instance_cannot_change_signature(self):
        b = self.broker()
        before = core.gchat_grants("wisp")
        self.assertNotIn("gchat_sign", self.names(b))
        self.refused(b, "gchat_sign", {"alias": "work"})
        self.ok(b, "set_config", {"key": "GCHAT_SIGNED", "value": "true"})
        self.assertEqual(core.gchat_grants("wisp"), before)

    def test_send_404_reaches_the_instance_20261217(self):
        b = self.broker()
        b.talk_id = "api-1"
        draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="A domani",
                           account="work", space="room", talk=b.talk_id, turn="old")
        self.fake.post_error = (404, CHAT_APP_NOT_FOUND)
        error = self.refused(b, 'gchat_send', {'id': draft["id"]})
        self.assertEqual(error, f"ApiError: Google answered HTTP 404: {CHAT_APP_NOT_FOUND}")

    def test_revoked_send_grant_or_missing_scope_sends_nothing(self):
        self.capture_cards()
        b = self.broker()
        b.talk_id = "api-1"
        did = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="x", account="work",
                         space="room", talk="api-1", turn="old")["id"]
        core.set_gchat_grants('wisp', [{'account': 'work'}])
        self.refused(b, 'gchat_send', {'id': did})
        core.set_gchat_grants('wisp', [{'account': 'work', 'send': True}])
        google._save_account('work', {'address': 'operator@work.example', 'client': 'work', 'refresh_token': 'rt',
                                      'scope': ' '.join((google.CHAT_SPACES, google.CHAT_MESSAGES, google.CHAT_MEMBERS))})
        self.assertIn("chat.messages.create", self.refused(b, 'gchat_send', {'id': did}))
        self.assertIn("chat.messages.create",
                      self.refused(b, 'gchat_draft', {'conversation': 'work/room', 'text': 'x'}))
        self.assertEqual((self.fake.posted, self.cards), ([], []), "no card the operator could not use")

    def test_whatsapp_draft_links_the_person_and_hides_the_number(self):
        self.capture_cards()
        from supervisor import messengers
        convo = messengers.Conversation("0123456789abcdef", "393331234567@s.whatsapp.net", "Anna", "dm", None)
        group = messengers.Conversation("fedcba9876543210", "120363000@g.us", "Famiglia", "group", None)

        class Store:
            app = "whatsapp"

            def conversations(self):
                return [convo, group]

            def number(self, cid):
                return "393331234567" if cid == convo.id else None
        core.set_messenger_grants('wisp', [{'app': 'whatsapp', 'chat': messengers.ALL}])
        with mock.patch.object(messengers, 'store', return_value=Store()):
            b = self.broker()
            self.assertIn('whatsapp_draft', self.names(b))
            out = self.ok(b, 'whatsapp_draft', {'conversation': f'whatsapp/{convo.id}', 'text': 'Ciao Anna, a domani?'})
            self.assertNotIn("393331234567", out)
            self.assertIn("https://wa.me/393331234567?text=Ciao%20Anna%2C%20a%20domani%3F", self.cards[-1]["text"])
            self.assertIsNone(self.cards[-1]["choices"], "a note, not a question: SHAFT has nothing to send")
            self.ok(b, 'whatsapp_draft', {'conversation': f'whatsapp/{group.id}', 'text': 'Ciao a tutti'})
            self.assertIn("https://wa.me/?text=Ciao%20a%20tutti", self.cards[-1]["text"])
            self.assertIn("only a Google Chat draft", self.refused(b, 'gchat_send', {
                'id': json.loads((self.sup / "drafts" / "wisp.json").read_text())[0]["id"]}))
        self.assertEqual(self.fake.posted, [])

    def test_a_replay_keeps_its_drafts_to_itself(self):
        self.capture_cards()
        import threading
        from datetime import datetime, timezone
        b = self.broker_module.ReplayBroker(
            'wisp', self.project, self.secrets, self.sup / 'broker.log',
            state_root=Path(tempfile.mkdtemp(dir=self.project)), start_commit='0',
            as_of=datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc), cache={}, cache_lock=threading.Lock(),
            billed='wisp@trial:t', tools_log=self.sup / 't.log', max_calls=200)
        self.ok(b, 'gchat_draft', {'conversation': 'work/room', 'text': 'replayed'})
        self.assertFalse((self.sup / "drafts" / "wisp.json").exists())
        self.assertEqual(self.fake.posted, [])


if __name__ == "__main__":
    unittest.main()


from supervisor.tests.test_app_api import AppTest, NEXT   # noqa: E402 — the card's answer goes through the app API


class DraftCardAnswerTest(AppTest):
    """The draft's card: Send posts it as the operator before the answer is kept; Don't send discards it; a send that
    fails keeps nothing, and the card stays."""

    def setUp(self):
        super().setUp()
        from supervisor import autonomy, gchat
        self.gchat = gchat
        core.set_gchat_grants("wisp", [{"account": "work", "send": True}])
        self.draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="A domani",
                                account="work", space="room", talk=None, turn="c1")
        outbox.update("wisp", self.draft["id"], card="card.md")
        choices = {"options": [{"label": outbox.SEND, "detail": None}, {"label": outbox.DISCARD, "detail": None}],
                   "multiple": False}
        text = outbox.card_text(self.draft)
        self.message("2026-12-15T09:00:00", "card.md", text, kind="question", read=False, choices=choices, talk=None)
        (self.sup / "operator-inbox" / "card.md").write_text(f"From: wisp\nTo: operator\nKind: question\n\n{text}\n")
        for p in (mock.patch.object(autonomy, "next_cycle", return_value=NEXT),
                  mock.patch.object(core, "secrets_env", return_value={}),
                  mock.patch.object(google.Account, "require", lambda acct, scope: acct)):
            p.start()
            self.addCleanup(p.stop)

    def press(self, picked, mid="answer-1", **fields):
        return self.api("/app/v1/chat/wisp/answer", "POST", {"cid": "from", "file": "card.md", "picked": picked,
                                                             "mid": mid, **fields})

    def delivered(self):
        return "\n".join(p.read_text() for p in (self.inst / "wisp/inbox").glob("*.md"))

    def test_send_posts_it_as_the_operator(self):
        with mock.patch.object(self.gchat, "send", return_value={"name": "spaces/room/messages/m9"}) as send:
            self.assertEqual(self.press([0]).status, 200)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1:], ("room", "A domani"))
        self.assertEqual(send.call_args.kwargs, {"request_id": f"shaft-{self.draft['id']}"})
        d = outbox.get("wisp", self.draft["id"])
        self.assertEqual((d["state"], d["how"], d["message"]), ("sent", "card", "spaces/room/messages/m9"))
        self.assertIn("(Sent to Project room in Google Chat", self.delivered())
        self.assertIn("> Google Chat draft to Project room:", self.delivered())
        self.assertNotIn("> A domani", self.delivered())

    def test_edited_text_is_posted_and_delivered(self):
        with mock.patch.object(self.gchat, "send", return_value={"text": "Tomorrow!\nAt ten."}) as send:
            response = self.press([0], text="  Tomorrow!\r\nAt ten.  ")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(send.call_args.args[2], "Tomorrow!\nAt ten.")
        self.assertEqual(json.loads(response.body)["answer"]["text"], "Tomorrow!\nAt ten.")
        draft = outbox.get("wisp", self.draft["id"])
        self.assertEqual((draft["original"], draft["text"]), ("A domani", "Tomorrow!\nAt ten."))
        self.assertIn("The operator edited the draft and sent it to Project room in Google Chat", self.delivered())
        self.assertIn("> Tomorrow!\n> At ten.", self.delivered())

    def test_signed_edited_text_is_delivered_with_signature(self):
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        with mock.patch.object(self.gchat, "send", return_value={"text": "[Sent by Wisp]\nLater"}) as send:
            response = self.press([0], text="Later")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(send.call_args.args[2], "[Sent by Wisp]\nLater")
        self.assertEqual(json.loads(response.body)["answer"]["text"], "Later")
        self.assertIn("> [Sent by Wisp]\n> Later", self.delivered())

    def test_unchanged_text_keeps_old_answer_and_wording(self):
        with mock.patch.object(self.gchat, "send", return_value={"text": "A domani"}) as send:
            response = self.press([0], text=" A domani ")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(send.call_args.args[2], "A domani")
        self.assertNotIn("text", json.loads(response.body)["answer"])
        self.assertIn("(Sent to Project room in Google Chat", self.delivered())
        self.assertNotIn("edited the draft", self.delivered())

    def test_invalid_text_keeps_draft_pending_and_posts_nothing(self):
        from supervisor import questions
        with mock.patch.object(self.gchat, "send") as send:
            for text in (" \r\n ", "x" * (outbox.TEXT_MAX + 1), 42, {}):
                with self.subTest(text=type(text)):
                    self.error(self.press([0], text=text), 400, "bad_answer")
                    self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "pending")
                    self.assertNotIn("card.md", questions.answers())
        send.assert_not_called()
        self.assertEqual(self.delivered(), "")

    def test_ordinary_choice_question_refuses_text(self):
        from supervisor.tests.test_app_api import ChoiceAnswerTest
        ChoiceAnswerTest.choice_question(self, talk=None)
        with mock.patch.object(self.gchat, "send") as send:
            self.error(self.press([0], file="choice.md", text="Edited"), 400, "bad_answer")
        send.assert_not_called()

    def test_lost_answer_then_different_text_records_first_post(self):
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        with mock.patch.object(self.gchat, "send", side_effect=[OSError("lost"),
                               {"text": "[Sent by Wisp]\nFirst — message!"}]) as send:
            self.error(self.press([0], text="First message"), 502, "not_sent")
            core.set_gchat_grants("wisp", [{"account": "work", "send": True}])
            response = self.press([0], mid="answer-2", text="Second message")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual([c.args[2] for c in send.call_args_list], ["[Sent by Wisp]\nFirst message", "Second message"])
        self.assertEqual(send.call_args_list[0].kwargs, send.call_args_list[1].kwargs)
        self.assertEqual(outbox.get("wisp", self.draft["id"])["text"], "First message")
        self.assertEqual(json.loads(response.body)["answer"]["text"], "First message")
        self.assertIn("> [Sent by Wisp]\n> First message", self.delivered())

    def test_lost_answer_tells_versions_apart_by_an_emoji_or_a_comma(self):
        for first, second in (("Ok \U0001f44d", "Ok \U0001f44e"), ("No, grazie", "No grazie")):
            with self.subTest(first=first):
                draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="Bozza",
                                   account="work", space="room")
                with mock.patch.object(self.gchat, "send", side_effect=[OSError("lost"), {"text": first}]):
                    with self.assertRaises(OSError):
                        outbox.send_gchat("wisp", draft, None, "card", text=first)
                    sent = outbox.send_gchat("wisp", draft, None, "card", text=second)
                self.assertEqual((sent["text"], sent["original"]), (first, "Bozza"))

    def retried(self, *attempts):
        """Sends of a new draft in turn, each (text, what Chat answers or raises): the draft after the last."""
        draft = outbox.new("wisp", "gchat", conversation="work/room", label="Project room", text="Bozza",
                           account="work", space="room")
        sent = None
        for text, answered in attempts:
            with mock.patch.object(self.gchat, "send", side_effect=[answered]):
                if isinstance(answered, Exception):
                    with self.assertRaises(type(answered)):
                        outbox.send_gchat("wisp", draft, None, "card", text=text)
                else:
                    sent = outbox.send_gchat("wisp", draft, None, "card", text=text)
        return sent

    def test_lost_answer_without_its_punctuation_is_the_first_attempt(self):
        """Review 2026-12-18: words-only matching preferred the retry, so "OK!" was recorded for a posted "OK."."""
        sent = self.retried(("OK.", OSError("lost")), ("OK!", {"text": "OK"}))
        self.assertEqual(sent["text"], "OK.")

    def test_a_refused_text_is_never_taken_for_the_one_posted(self):
        refused = google.ApiError(403, "PERMISSION_DENIED")
        sent = self.retried(("OK.", refused), ("OK!", {"text": "OK"}))
        self.assertEqual((sent["text"], sent["tried"]), ("OK!", ["OK!"]))
        sent = self.retried(("OK.", OSError("lost")), ("OK.", refused), ("No", {"text": "OK."}))
        self.assertEqual(sent["text"], "OK.", "the lost one may have arrived, whatever its retry was told")

    def test_an_unknown_version_is_recorded_as_chat_has_it(self):
        sent = self.retried(("Uno", OSError("lost")), ("Due", {"text": "Tre"}))
        self.assertEqual(sent["text"], "Tre")

    def test_dont_send_after_a_sent_edit_is_not_shown_as_edited(self):
        outbox.update("wisp", self.draft["id"], state="sent", sent="2026-12-15T09:01:00", text="Dopodomani",
                      original="A domani")
        answer = json.loads(self.press([1]).body)["answer"]
        self.assertNotIn("text", answer)
        self.assertIn("> Dopodomani", self.delivered())

    def test_tabs_shown_as_spaces_are_not_an_edit(self):
        outbox.update("wisp", self.draft["id"], text="a\tb")
        with mock.patch.object(self.gchat, "send", return_value={"name": "m"}) as send:
            response = self.press([0], text="a   b")
        self.assertEqual(send.call_args.args[2], "a\tb")
        self.assertNotIn("text", json.loads(response.body)["answer"])

    def test_already_sent_with_different_text_is_refused(self):
        outbox.update("wisp", self.draft["id"], state="sent", sent="2026-12-15T09:01:00")
        with mock.patch.object(self.gchat, "send") as send:
            error = self.error(self.press([0], text="Different"), 409, "not_sent")
        send.assert_not_called()
        self.assertIn("already sent and these changes were not", error["message"])

    def test_send_after_words_archived_card_acknowledges_actual_text(self):
        from supervisor import messages
        outbox.update("wisp", self.draft["id"], state="sent", sent="2026-12-15T09:01:00",
                      original="A domani", text="Later", how="words")
        messages._archive(messages.OPERATOR_INBOX / "card.md", "reply")
        with mock.patch.object(self.gchat, "send") as send:
            self.error(self.press([0], text="Different"), 409, "not_sent")
            response = self.press([0], text="Later")
        send.assert_not_called()
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body)["answer"]["text"], "Later")
        self.assertIn("Already sent to Project room", self.delivered())
        self.assertIn("> Later", self.delivered())

    def test_delivery_refused_then_same_edit_retried_tells_instance(self):
        from supervisor import web_chat, questions
        with mock.patch.object(self.gchat, "send", return_value={"text": "Later"}) as send:
            with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("Busy")):
                self.error(self.press([0], text="Later"), 409, "refused")
            self.assertNotIn("card.md", questions.answers())
            response = self.press([0], mid="answer-2", text="Later")
        send.assert_called_once()
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body)["answer"]["text"], "Later")
        self.assertIn("Already sent to Project room", self.delivered())
        self.assertIn("> Later", self.delivered())

    def test_feed_draft_pending_then_answered_and_signature_follows_grant(self):
        def item():
            return next(i for i in self.get("/app/v1/chat/wisp")["items"] if i.get("file") == "card.md")
        self.assertEqual(item()["draft"], {"app": "gchat", "label": "Project room", "text": "A domani",
                                           "signature": None, "max": outbox.TEXT_MAX})
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        self.assertEqual(item()["draft"]["signature"], "[Sent by Wisp]")
        with mock.patch.object(self.gchat, "send", return_value={"text": "[Sent by Wisp]\nLater"}):
            self.assertEqual(self.press([0], text="Later").status, 200)
        self.assertIsNone(item()["draft"])
        self.assertEqual(item()["answer"]["text"], "Later")

    def test_inputs_change_when_draft_card_or_grant_changes(self):
        from supervisor import web_chat
        before = web_chat.inputs("wisp", "from")
        outbox.update("wisp", self.draft["id"], card="another.md")
        after = web_chat.inputs("wisp", "from")
        self.assertNotEqual(before, after)
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        self.assertNotEqual(after, web_chat.inputs("wisp", "from"))

    def test_signing_enabled_after_card_was_written(self):
        core.set_gchat_grants("wisp", [{"account": "work", "send": True, "signed": True}])
        with mock.patch.object(self.gchat, "send", return_value={"name": "spaces/room/messages/m9"}) as send:
            self.assertEqual(self.press([0]).status, 200)
        self.assertEqual(send.call_args.args[1:], ("room", "[Sent by Wisp]\nA domani"))
        self.assertEqual(outbox.get("wisp", self.draft["id"])["text"], "A domani")

    def test_dont_send_ignores_text_and_discards(self):
        with mock.patch.object(self.gchat, "send") as send:
            response = self.press([1], text={"ignored": True})
            self.assertEqual(response.status, 200)
            self.assertNotIn("text", json.loads(response.body)["answer"])
        send.assert_not_called()
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "discarded")
        self.assertIn("Draft discarded: nothing was sent", self.delivered())

    def test_failed_send_keeps_pending_and_edited_retry_uses_same_request_id(self):
        from supervisor import questions
        with mock.patch.object(self.gchat, "send", side_effect=google.ApiError(403, "PERMISSION_DENIED")) as first:
            self.error(self.press([0]), 502, "not_sent")
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "pending")
        self.assertNotIn("card.md", questions.answers())
        self.assertTrue((self.sup / "operator-inbox" / "card.md").exists(), "he can press Send again")
        self.assertEqual(self.delivered(), "")
        with mock.patch.object(self.gchat, "send", return_value={"name": "spaces/room/messages/m9"}) as retry:
            self.assertEqual(self.press([0], mid="answer-2", text="Later").status, 200)
        self.assertEqual(first.call_args.kwargs, retry.call_args.kwargs)
        self.assertEqual(retry.call_args.args[2], "Later")
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "sent")

    def test_send_404_shows_google_detail_and_keeps_draft_pending_20261217(self):
        fake = SendingChat()
        fake.post_error = (404, CHAT_APP_NOT_FOUND)
        with mock.patch.object(google, "urlopen", fake), \
                mock.patch.object(google.Account, "token", return_value="token"), \
                mock.patch.object(core, "secrets_env", return_value={}):
            error = self.error(self.press([0]), 502, "not_sent")
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "pending")
        self.assertEqual(error["message"], f"Not sent: ApiError: Google answered HTTP 404: {CHAT_APP_NOT_FOUND}")

    def test_dont_send_after_a_words_send_says_sent_never_discarded_20261215(self):
        """Review 2026-12-15: Don't send read `pending`, then a words-send posted, then the discard overwrote `sent`:
        the operator was told nothing was sent though Chat had the message."""
        outbox.update("wisp", self.draft["id"], state="sent", sent="2026-12-15T09:01:00")   # the words-send won
        with mock.patch.object(outbox, "of_card", return_value=dict(self.draft)):         # read before it, pending
            self.assertEqual(self.press([1]).status, 200)
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "sent")
        self.assertIn("This draft was sent already", self.delivered())
        self.assertNotIn("nothing was sent", self.delivered())

    def test_send_after_a_words_send_is_done_not_refused(self):
        outbox.update("wisp", self.draft["id"], state="sent", sent="2026-12-15T09:01:00")
        with mock.patch.object(outbox, "of_card", return_value=dict(self.draft)), \
                mock.patch.object(self.gchat, "send") as send:
            self.assertEqual(self.press([0]).status, 200)
        send.assert_not_called()
        self.assertIn("Already sent to Project room", self.delivered())

    def test_a_revoke_after_the_check_still_stops_the_post_20261215(self):
        """Review 2026-12-15: the grant was read only before the outbox lock, so a revoke landing during the wait
        still posted. send_gchat reads it again under the lock, just before the post."""
        real = outbox._locked

        def revoke_then_lock(name):
            core.set_gchat_grants("wisp", [{"account": "work"}])
            return real(name)
        with mock.patch.object(outbox, "_locked", revoke_then_lock), mock.patch.object(self.gchat, "send") as send:
            self.error(self.press([0]), 409, "not_sent")
        send.assert_not_called()
        self.assertEqual(outbox.get("wisp", self.draft["id"])["state"], "pending")

    def test_send_needs_the_grant_still(self):
        core.set_gchat_grants("wisp", [{"account": "work"}])
        with mock.patch.object(self.gchat, "send") as send:
            self.error(self.press([0]), 409, "not_sent")
        send.assert_not_called()


from supervisor.tests import test_gchat   # noqa: E402


class DraftPromptTest(test_gchat.TemplatePromptTest):
    """The instance is told how drafts go out only when the broker offers the tools (the send grant, WhatsApp)."""

    def test_chat_draft_line_only_with_the_tool(self):
        with_drafts = self.prompt('work', 'supervisor: gchat_search, gchat_read, gchat_draft, gchat_send')
        self.assertIn("gchat_draft puts it on a card with Send as me: it goes out as the operator only when they press "
                      "it, or tell you to send it in a later message (then gchat_send)", with_drafts)
        self.assertIn("Never send on your own initiative", with_drafts)
        self.assertNotIn("gchat_draft", self.prompt('work'))

    def test_prompt_line_only_when_granted(self):   # the parent's, unchanged: inherited, not run twice
        pass

    def test_template_ignores_gchat(self):   # the parent's, unchanged: inherited, not run twice
        pass
