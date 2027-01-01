"""An email draft on its card (mail_card.py): the operator edits it and sends it from the chat. No real Google call."""
import base64
import json
import re
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from supervisor import broker, core, google, mail, mail_card, messages, outbox, questions, web_alerts, web_chat
from supervisor.tests.gmail_drafts import GmailDrafts
from supervisor.tests.test_chat_whatsapp_drafts import AppTest, NEXT

CARD = "20261222-090000-000000-from-wisp.md"
SCOPES = " ".join((google.GMAIL, google.GMAIL_COMPOSE, google.GMAIL_MODIFY))


def html_draft(body: str, **headers) -> bytes:
    """A draft as Gmail's page saves it: a wrapped text part and the HTML one, with a file beside them."""
    m = EmailMessage()
    for k, v in {"From": "Op <operator@work.example>", "To": "anna@example.com", "Subject": "Offer", **headers}.items():
        m[k] = v
    m.set_content("wrapped\ntext")
    m.add_alternative(f'<div dir="ltr">{body}</div>', subtype="html")
    m.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename="offer.pdf")
    return m.as_bytes()


class MailCardCase(AppTest):
    """wisp may leave drafts on `work`; its mail_draft runs through the real broker, a fake Gmail behind it."""

    def setUp(self):
        super().setUp()
        from supervisor import autonomy
        self.gmail = GmailDrafts(self.sup / "gmail.json")
        self.cards = []

        def send_message(b, to, text, kind="note", attachments=None, urgent=False, conversation="", choices=None, **kw):
            file = f"{len(self.cards)}-{CARD}"
            self.cards.append({"file": file, "text": text, **kw})
            choices = questions.validate_choices(choices)
            self.message("2026-12-22T09:00:00", file, text, kind=kind, read=False, choices=choices, talk=None,
                         topic=kw["topic"])
            (self.sup / "operator-inbox" / file).write_text(f"From: wisp\nTo: operator\nKind: question\n\n{text}\n")
            return f"delivered; message_file {file}"

        for p in (mock.patch.object(google, "urlopen", self.gmail),
                  mock.patch.object(autonomy, "next_cycle", return_value=NEXT),
                  mock.patch.object(core, "secrets_env", return_value={"GMAIL_WORK_CLIENT_ID": "c",
                                                                       "GMAIL_WORK_CLIENT_SECRET": "s"}),
                  mock.patch.object(broker.Broker, "_send_message", send_message),
                  mock.patch.object(broker.Broker, "_check_orders", return_value=(None, ""))):
            p.start()
            self.addCleanup(p.stop)
        self.login(SCOPES)
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess", "draft": True}])
        self.b = broker.Broker("wisp", self.inst.parent, core.secrets_env(), self.sup / "broker.log")

    def login(self, scope):
        google._save_account("work", {"address": "operator@work.example", "client": "work", "refresh_token": "rt",
                                      "scope": scope})

    def write(self, **kw):
        self.said = self.b._mail_draft(**{"account": "work", "to": ["Anna <anna@example.com>"], "subject": "Offer",
                                          "body": "Ciao Anna,\n\necco l'offerta.", **kw})
        return self.draft()

    def reply_draft(self, tid="a1b2c3", **kw):
        incoming = EmailMessage()
        incoming["From"] = "Anna <anna@example.com>"
        incoming["To"] = "operator@work.example"
        incoming["Subject"] = "Project plan"
        incoming["Message-ID"] = "<orig@example.com>"
        incoming["References"] = "<root@example.com>"
        incoming.set_content("Original message.")
        self.gmail.thread(tid, incoming.as_bytes())
        self.said = self.b._mail_draft(**{"reply_to": f"work/{tid}", "body": "Ciao Anna.", **kw})
        return self.draft()

    def draft(self, i=-1):
        return json.loads((self.sup / "drafts" / "wisp.json").read_text())[i]

    def item(self, i=-1):
        return web_chat.message_item("wisp", next(m for m in messages.history() if m["file"] == self.cards[i]["file"]), {})

    def fields(self, **changed):
        shown = self.item()["mail_draft"]
        return {**{k: shown[k] for k in ("version", *mail_card.FIELDS)}, **changed}

    def press(self, picked=0, mid="a1", mail=None, i=-1):
        r = self.api("/app/v1/chat/wisp/answer", "POST", {"cid": "from", "file": self.cards[i]["file"], "picked": [picked],
                                                          "mid": mid, **({"mail": mail} if mail else {})})
        return r.status, json.loads(r.body)

    def refresh(self):
        r = self.api("/app/v1/chat/wisp/mail-draft", "POST", {"file": self.cards[-1]["file"]})
        return r.status, json.loads(r.body)

    def delivered(self):
        return "\n".join(p.read_text() for p in (self.inst / "wisp/inbox").glob("*.md"))


class MailCardTest(MailCardCase):
    def test_a_draft_shows_a_card_and_sends_nothing(self):
        self.write(cc=["b@example.com"])
        self.assertIn("The operator has it on a card", self.said)
        self.assertEqual(self.gmail.sent(), [])
        self.assertIn("\n```literal\nTo: Anna <anna@example.com>\n", self.cards[0]["text"])
        self.assertIs(self.cards[0]["vetted"], broker._VETTED, "its content was checked as a mail draft just before")
        item = self.item()
        self.assertTrue(item["open"])
        self.assertIsNone(item["draft"], "an older app must not show it as a Google Chat message")
        shown = item["mail_draft"]
        self.assertEqual((shown["state"], shown["to"], shown["cc"], shown["subject"], shown["text"], shown["formatted"],
                          shown["reply"]),
                         ("pending", "Anna <anna@example.com>", "b@example.com", "Offer",
                          "Ciao Anna,\n\necco l'offerta.", False, False))
        self.assertIn("compose=m1", shown["url"])

    def test_mismatch_card_uses_the_saved_bytes(self):
        put = self.gmail.put

        def changed(raw, did, thread):
            return put(mail.edit_draft(raw, {"text": "Changed by Gmail"}), did, thread)

        with mock.patch.object(self.gmail, "put", side_effect=changed):
            self.write()
        self.assertIn("it differs in text", self.said)
        self.assertEqual(self.draft()["mail"]["text"], "Changed by Gmail")
        self.assertIn("\n\nChanged by Gmail\n```", self.cards[0]["text"])
        self.assertEqual(self.gmail.writes, ["POST drafts"])

    def test_send_unchanged_sends_the_gmail_draft_as_it_is(self):
        self.write(bcc=["hidden@example.com"])
        before = self.gmail.raw("r1")
        status, _ = self.press(mail=self.fields())
        self.assertEqual(status, 200)
        self.assertEqual(self.gmail.writes, ["POST drafts", "POST drafts/send"], "nothing rewritten")
        [box] = self.gmail.box()["sent"]
        self.assertEqual(base64.b64decode(box["raw"]), before)
        self.assertIn("(Email sent to Anna <anna@example.com> from work as the operator", self.delivered())
        item = self.item()
        self.assertFalse(item["open"])
        self.assertEqual((item["mail_draft"]["state"], item["mail_draft"]["how"], item["mail_draft"]["url"]),
                         ("sent", "card", None))

    def test_edits_are_what_goes_out_and_the_instance_is_told(self):
        self.write()
        status, _ = self.press(mail=self.fields(to='Nicolò <n@example.com>; "Doe, Jane" <j@example.com>', cc="c@example.com",
                                                subject="Offerta è pronta", text="Testo mio è questo.\r\n\r\nD."))
        self.assertEqual(status, 200)
        [m] = self.gmail.sent()
        self.assertEqual([(a.display_name, a.addr_spec) for a in m["To"].addresses],
                         [("Nicolò", "n@example.com"), ("Doe, Jane", "j@example.com")])
        self.assertEqual((str(m["Cc"]), str(m["Subject"]), m.get_content().replace("\r\n", "\n").strip()),
                         ("c@example.com", "Offerta è pronta", "Testo mio è questo.\n\nD."))
        said = self.delivered()
        self.assertIn("The operator edited the email draft and sent it from work", said)
        self.assertIn("> Testo mio è questo.", said)
        self.assertEqual(self.item()["mail_draft"]["subject"], "Offerta è pronta")

    def test_without_the_email_on_screen_nothing_is_sent(self):
        # an older app, or a notification's Send button: no `mail`
        self.write()
        status, body = self.press()
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assertTrue(self.item()["open"])
        self.assertEqual(self.gmail.sent(), [])

    def test_the_notification_offers_no_send_button(self):
        self.write()
        row = {"from": "wisp", "to": "operator", "kind": "question", "file": self.cards[0]["file"], "text": "x",
               "choices": mail_card.CHOICES, "topic": self.cards[0]["topic"]}
        self.assertNotIn("question", web_alerts.event(row))
        self.assertIn("question", web_alerts.event({**row, "file": "other.md", "topic": "other"}))

    def test_dont_send_leaves_it_in_gmail(self):
        self.write()
        self.assertEqual(self.press(1)[0], 200)
        self.assertEqual(self.gmail.writes, ["POST drafts"])
        self.assertIn("r1", self.gmail.box()["drafts"])
        self.assertEqual(self.gmail.sent(), [])
        self.assertIn("(Not sent. The draft stays in the operator's Gmail.)", self.delivered())
        self.assertEqual(self.item()["mail_draft"]["state"], "discarded")

    def test_dont_send_saves_edits_and_preserves_reply_and_attachments(self):
        self.b._root().mkdir(parents=True, exist_ok=True)
        (self.b._root() / "offer.pdf").write_bytes(b"%PDF-1.7")
        d = self.reply_draft(attachments=["offer.pdf"])
        did = d["mail"]["gmail_id"]
        self.assertTrue(self.item()["mail_draft"]["reply"])
        status, _ = self.press(1, mail=self.fields(
            cc='Carla <carla@example.com>, "D, Dan" <dan@example.com>',
            bcc="hidden@example.com", subject="Updated project plan", text="Revised text."))
        self.assertEqual(status, 200)
        self.assertEqual(self.gmail.writes, ["POST drafts", f"PUT drafts/{did}"])
        self.assertEqual(self.gmail.sent(), [])
        saved_box = self.gmail.box()["drafts"][did]
        self.assertEqual(saved_box["thread"], "a1b2c3")
        parsed = mail._parse(self.gmail.raw(did))
        self.assertEqual([(a.display_name, a.addr_spec) for a in parsed["Cc"].addresses],
                         [("Carla", "carla@example.com"), ("D, Dan", "dan@example.com")])
        self.assertEqual((str(parsed["Bcc"]), str(parsed["Subject"])), ("hidden@example.com", "Updated project plan"))
        self.assertEqual(parsed.get_body(("plain",)).get_content().strip(), "Revised text.")
        self.assertEqual([(a.get_filename(), a.get_payload(decode=True)) for a in parsed.iter_attachments()],
                         [("offer.pdf", b"%PDF-1.7")])
        self.assertEqual((str(parsed["In-Reply-To"]), str(parsed["References"])),
                         ("<orig@example.com>", "<root@example.com> <orig@example.com>"))
        item = self.item()
        self.assertFalse(item["open"])
        shown = item["mail_draft"]
        self.assertEqual((shown["state"], shown["version"], shown["subject"], shown["bcc"]),
                         ("discarded", saved_box["id"], "Updated project plan", "hidden@example.com"))
        self.assertIn(f"compose={saved_box['id']}", shown["url"])
        said = self.delivered()
        self.assertIn("Not sent. The operator edited the email draft", said)
        self.assertIn("> Cc: Carla <carla@example.com>, \"D, Dan\" <dan@example.com>", said)
        self.assertIn("> Bcc: hidden@example.com", said)
        self.assertIn("> Subject: Updated project plan", said)
        self.assertIn("> Revised text.", said)

    def test_dont_send_unedited_skips_gmail_even_when_gmail_or_grant_is_gone(self):
        self.write()
        fields = self.fields()
        core.set_mail_grants("wisp", [])
        with mock.patch.object(google, "urlopen", side_effect=AssertionError("must not call Gmail")):
            status, _ = self.press(1, mail=fields)
        self.assertEqual(status, 200)
        self.assertEqual(self.gmail.writes, ["POST drafts"])
        self.assertEqual(self.item()["mail_draft"]["state"], "discarded")
        self.assertFalse(self.item()["open"])
        self.assertIn("(Not sent. The draft stays in the operator's Gmail.)", self.delivered())

    def test_dont_send_unedited_cuts_settled_text(self):
        body = "a" * mail_card.KEPT_CHARS + " end"
        self.write(body=body)
        self.assertEqual(self.press(1)[0], 200)
        self.assertEqual(self.item()["mail_draft"]["text"], body[:mail_card.KEPT_CHARS])
        self.assertEqual(mail.draft_fields(self.gmail.raw("r1"))["text"], body)

    def test_dont_send_discloses_adopted_gmail_edits_only_with_the_account_grant(self):
        grants = core.mail_grants("wisp")
        for granted in (True, False):
            for with_mail in (False, True):
                with self.subTest(granted=granted, with_mail=with_mail):
                    core.set_mail_grants("wisp", grants)
                    suffix = f"{int(granted)}{int(with_mail)}"
                    did = self.write()["mail"]["gmail_id"]
                    msg = EmailMessage()
                    msg["From"] = "operator@example.com"
                    for field in ("To", "Cc", "Bcc"):
                        msg[field] = f"new-{field.lower()}-{suffix}@example.com"
                    msg["Subject"] = f"New subject {suffix}"
                    body = f"New body {suffix}"
                    msg.set_content(body)
                    self.gmail.put(msg.as_bytes(), did)
                    self.assertEqual(self.refresh()[0], 200)
                    self.assertTrue(self.draft()["original"])
                    fields = self.fields()
                    self.assertEqual(fields["text"], body)
                    if not granted:
                        core.set_mail_grants("wisp", [{**grants[0], "draft": False},
                                                      {**grants[0], "account": "other"}])
                    with mock.patch.object(google, "urlopen", side_effect=AssertionError("must not call Gmail")):
                        self.assertEqual(self.press(1, mid=f"keep-{suffix}", mail=fields if with_mail else None)[0], 200)
                    self.assertEqual(self.item()["mail_draft"]["state"], "discarded")
                    delivered = self.delivered()
                    for value in (msg["To"], msg["Cc"], msg["Bcc"], msg["Subject"], body):
                        self.assertEqual(str(value) in delivered, granted, str(value))
        delivered = self.delivered()
        self.assertEqual(delivered.count("(Not sent. The draft stays in the operator's Gmail.)"), 2)
        self.assertEqual(delivered.count("What it now has:"), 2)

    def test_dont_send_changed_in_gmail_writes_nothing_and_keeps_card_open(self):
        self.write()
        stale = self.fields(subject="Mine")
        self.gmail.put(html_draft("Nuovo testo"), "r1")
        status, body = self.press(1, mail=stale)
        self.assertEqual((status, body["error"]["code"]), (409, "changed"))
        self.assertEqual(self.gmail.writes, ["POST drafts"])
        self.assertTrue(self.item()["open"])
        self.assertEqual(self.item()["mail_draft"]["text"], "Nuovo testo")

    def test_dont_send_after_a_lost_send_answer_reports_already_sent(self):
        for with_mail in (False, True):
            with self.subTest(with_mail=with_mail):
                self.write(subject=f"Offer {with_mail}")
                fields = self.fields()
                self.gmail.fail_send = OSError("connection dropped")
                self.assertEqual(self.press(mid=f"send-{with_mail}", mail=fields)[0], 502)
                self.assertEqual(self.press(1, mid=f"keep-{with_mail}", mail=fields if with_mail else None)[0], 200)
                self.assertEqual((self.item()["open"], self.item()["mail_draft"]["state"]), (False, "sent"))
        self.assertEqual(len(self.gmail.sent()), 2)
        said = self.delivered()
        self.assertEqual(said.count("This draft was already sent."), 2)
        self.assertNotIn("Not sent", said)

    def test_dont_send_after_a_lost_send_requires_review_of_gmail_edits(self):
        self.write()
        fields = self.fields()
        with mock.patch.object(mail, "send_draft", side_effect=TimeoutError("timed out")):
            self.assertEqual(self.press(mail=fields)[0], 502)
        self.gmail.put(html_draft("Unseen text", Bcc="blind@example.com"), "r1")
        status, body = self.press(1, mid="a2", mail=fields)
        self.assertEqual((status, body.get("error", {}).get("code")), (409, "changed"))
        self.assertEqual(body["error"]["message"], "This draft was changed in Gmail meanwhile. Check it and try again.")
        self.assertTrue(self.item()["open"])
        self.assertEqual(self.fields()["text"], "Unseen text")
        self.assertEqual(self.delivered(), "")

    def test_dont_send_reports_sent_if_delivery_fails_after_a_lost_send(self):
        self.write()
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=self.fields())[0], 502)
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("inbox full")):
            status, body = self.press(1, mid="a2")
        self.assertEqual((status, len(self.gmail.sent())), (200, 1))
        self.assertEqual(body["said"], "The email was sent. wisp was not told: inbox full")

    def test_answer_survives_card_replacement_during_delivery(self):
        did = self.write()["mail"]["gmail_id"]

        def deliver(*args, **kwargs):
            mail_card.replaced("wisp", did)
            return None, "Delivered."

        with mock.patch.object(web_chat, "background", side_effect=deliver):
            response = self.api("/app/v1/chat/wisp/answer", "POST", {
                "cid": "from", "file": self.cards[-1]["file"], "mid": "a1", "other": "Please revise."})
        self.assertEqual(response.status, 200)
        self.assertEqual(self.item()["mail_draft"]["state"], "replaced")
        self.assertEqual(questions.answers()[self.cards[-1]["file"]]["said"], "Delivered.")

    def test_dont_send_save_server_error_reports_unknown_outcome(self):
        self.write()
        self.gmail.fail_put = google.ApiError(503, "Unavailable")
        status, body = self.press(1, mail=self.fields(text="Saved text."))
        self.assertEqual((status, body["error"]["code"]), (502, "not_sent"))
        self.assertIn("Your changes may have been saved.", body["error"]["message"])
        self.assertTrue(self.item()["open"])

    def test_dont_send_after_a_lost_save_checks_gmail_without_edits(self):
        for with_mail in (False, True):
            with self.subTest(with_mail=with_mail):
                self.write()
                fields = self.fields()
                edited = {**fields, "bcc": f"blind-{int(with_mail)}@example.com", "text": "Saved text."}
                self.gmail.fail_put = TimeoutError("timed out")
                self.assertEqual(self.press(1, mid=f"save-{with_mail}", mail=edited)[0], 502)
                self.assertNotIn("save_attempt", self.item()["mail_draft"])
                with mock.patch.object(mail, "find_sent", side_effect=AssertionError("no Send to check")):
                    status, body = self.press(1, mid=f"retry-{with_mail}", mail=fields if with_mail else None)
                self.assertEqual((status, body.get("error", {}).get("code")), (409, "changed"))
                self.assertTrue(self.item()["open"])
                self.assertEqual(self.fields()["bcc"], edited["bcc"])
                self.assertNotIn(edited["bcc"], self.delivered())
                self.assertFalse(self.draft().get("save_attempt"))
                self.assertEqual(self.press(1, mid=f"reviewed-{with_mail}", mail=self.fields())[0], 200)
                self.assertIn(edited["bcc"], self.delivered())

    def test_dont_send_after_a_lost_save_answer_checks_before_writing_again(self):
        self.write()
        edited = self.fields(cc="copy@example.com", subject="Saved subject", text="Saved text.")
        self.gmail.fail_put = OSError("connection dropped")
        status, body = self.press(1, mail=edited)
        self.assertEqual((status, body["error"]["code"]), (502, "not_sent"))
        self.assertEqual(body["error"]["message"], "Gmail's answer was lost (OSError: connection dropped). "
                         "Your changes may have been saved. Press Don't send again: it checks first.")
        self.assertTrue(self.item()["open"])
        status, body = self.press(1, mid="a2", mail=edited)
        self.assertEqual((status, body["error"]["code"]), (409, "changed"))
        self.assertEqual(self.gmail.writes, ["POST drafts", "PUT drafts/r1"])
        self.assertTrue(self.item()["open"])
        self.assertEqual(self.press(1, mid="a3", mail=self.fields())[0], 200)
        self.assertEqual(self.gmail.writes, ["POST drafts", "PUT drafts/r1"])
        self.assertEqual((self.item()["open"], self.item()["mail_draft"]["state"]), (False, "discarded"))
        said = self.delivered()
        self.assertIn("Not sent. The operator edited the email draft", said)
        for field in ("> Cc: copy@example.com", "> Subject: Saved subject", "> Saved text."):
            self.assertIn(field, said)

    def test_dont_send_invalid_address_and_empty_recipients(self):
        self.write()
        status, body = self.press(1, mail=self.fields(cc="not-an-address"))
        self.assertEqual((status, body["error"]["code"]), (400, "bad_answer"))
        self.assertTrue(self.item()["open"])
        self.assertEqual(self.gmail.writes, ["POST drafts"])
        status, _ = self.press(1, mid="a2", mail=self.fields(to="", cc="", bcc=""))
        self.assertEqual(status, 200)
        self.assertEqual(self.gmail.writes, ["POST drafts", "PUT drafts/r1"])
        parsed = mail._parse(self.gmail.raw("r1"))
        self.assertEqual((parsed["To"], parsed["Cc"], parsed["Bcc"]), (None, None, None))
        self.assertFalse(self.item()["open"])
        self.assertEqual(self.item()["mail_draft"]["state"], "discarded")

    def test_dont_send_restores_non_system_labels_and_survives_label_failure(self):
        self.write()
        self.gmail.label("r1", "Label_7", "STARRED", "IMPORTANT", "INBOX")
        status, _ = self.press(1, mail=self.fields(subject="Saved with labels"))
        self.assertEqual(status, 200)
        self.assertEqual(self.gmail.writes, ["POST drafts", "PUT drafts/r1", "POST messages/m2/modify"])
        self.assertEqual(self.gmail.box()["drafts"]["r1"]["labelIds"], ["DRAFT", "IMPORTANT", "Label_7", "STARRED"])

        d2 = self.write(subject="Second")
        did2 = d2["mail"]["gmail_id"]
        self.gmail.label(did2, "Label_7")
        self.gmail.fail_modify = 500
        status, _ = self.press(1, mid="a2", mail=self.fields(text="Saved despite label failure"))
        self.assertEqual(status, 200)
        self.assertFalse(self.item()["open"])
        self.assertEqual(mail.draft_fields(self.gmail.raw(did2))["text"], "Saved despite label failure")

    def test_dont_send_revoked_grant_missing_scope_and_gone_say_not_saved(self):
        self.write()
        edited = self.fields(text="mio")
        self.login(google.GMAIL)
        status, body = self.press(1, mail=edited)
        self.assertEqual((status, body["error"]["code"], body["error"]["fix"]["scope"]), (502, "not_sent", "gmail.compose"))
        self.assertTrue(body["error"]["message"].startswith("Not saved:"))
        self.assertTrue(self.item()["open"])

        self.login(SCOPES)
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        status, body = self.press(1, mid="a2", mail=edited)
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assertTrue(body["error"]["message"].startswith("Not saved:"))
        self.assertTrue(self.item()["open"])

        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess", "draft": True}])
        self.gmail.delete("r1")
        status, body = self.press(1, mid="a3", mail=edited)
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assertTrue(body["error"]["message"].startswith("Not saved:"))
        self.assertFalse(self.item()["open"])
        self.assertEqual(self.item()["mail_draft"]["state"], "gone")
        self.assertEqual(self.gmail.writes, ["POST drafts"])

    def test_dont_send_edit_leaves_broker_register_untouched_so_instance_must_read_first(self):
        self.write()
        before = json.loads((self.sup / "mail-drafts" / "wisp.json").read_text())
        self.assertEqual(before["r1"]["message_id"], "m1")
        self.assertEqual(self.press(1, mail=self.fields(text="Operator edit"))[0], 200)
        after = json.loads((self.sup / "mail-drafts" / "wisp.json").read_text())
        self.assertEqual(after, before, "operator's save never claims ownership for the instance")
        with self.assertRaisesRegex(ValueError, "mail_read"):
            self.b._mail_draft_update(id="work/draft/r1", subject="Follow-up")
        new_ver = self.gmail.box()["drafts"]["r1"]["id"]
        self.b._mail_draft_update(id="work/draft/r1", subject="Follow-up", version=new_ver)
        fields = mail.draft_fields(self.gmail.raw("r1"))
        self.assertEqual((fields["subject"], fields["text"]), ("Follow-up", "Operator edit"))

    def test_send_reply_with_multiple_recipients_and_changed_subject_keeps_thread(self):
        self.reply_draft()
        self.assertTrue(self.item()["mail_draft"]["reply"])
        status, _ = self.press(mail=self.fields(
            to="Anna <anna@example.com>, Bob <bob@example.com>",
            cc='Carla <carla@example.com>, "D, Dan" <dan@example.com>',
            bcc="Eve <eve@example.com>, Frank <frank@example.com>",
            subject="Renamed thread subject"))
        self.assertEqual(status, 200)
        [sent_box] = self.gmail.box()["sent"]
        self.assertEqual(sent_box["thread"], "a1b2c3")
        [m] = self.gmail.sent()
        self.assertEqual([(a.display_name, a.addr_spec) for a in m["To"].addresses],
                         [("Anna", "anna@example.com"), ("Bob", "bob@example.com")])
        self.assertEqual([(a.display_name, a.addr_spec) for a in m["Cc"].addresses],
                         [("Carla", "carla@example.com"), ("D, Dan", "dan@example.com")])
        self.assertEqual([(a.display_name, a.addr_spec) for a in m["Bcc"].addresses],
                         [("Eve", "eve@example.com"), ("Frank", "frank@example.com")])
        self.assertEqual((str(m["Subject"]), str(m["In-Reply-To"]), str(m["References"])),
                         ("Renamed thread subject", "<orig@example.com>", "<root@example.com> <orig@example.com>"))
        said = self.delivered()
        self.assertIn("> To: Anna <anna@example.com>, Bob <bob@example.com>", said)
        self.assertIn("> Cc: Carla <carla@example.com>, \"D, Dan\" <dan@example.com>", said)
        self.assertIn("> Bcc: Eve <eve@example.com>, Frank <frank@example.com>", said)
        self.assertIn("> Subject: Renamed thread subject", said)

    def test_edited_in_gmail_is_never_sent_unseen(self):
        self.write()
        stale = self.fields()
        self.gmail.put(html_draft("Nuovo <b>testo</b><br>due"), "r1")
        status, body = self.press(mail=stale)
        self.assertEqual((status, body["error"]["code"]), (409, "changed"))
        self.assertEqual(self.gmail.sent(), [])
        shown = self.item()["mail_draft"]
        self.assertEqual((shown["text"], shown["formatted"], shown["attachments"]),
                         ("Nuovo testo\ndue", True, [{"name": "offer.pdf", "size": 4, "signed": None}]))
        # Sent as Gmail has it: its formatting is kept while the text is not changed here, whatever else is
        self.assertEqual(self.press(mid="a2", mail=self.fields(subject="Altro"))[0], 200)
        [m] = self.gmail.sent()
        self.assertIn("<b>testo</b>", m.get_body(("html",)).get_content())
        self.assertEqual((str(m["Subject"]), [a.get_filename() for a in m.iter_attachments()]), ("Altro", ["offer.pdf"]))
        self.assertIn("> Nuovo testo", self.delivered(), "the instance is told a text it did not write")

    def test_changed_text_of_a_formatted_draft_goes_out_as_text_with_its_files(self):
        self.write()
        self.gmail.put(html_draft("<b>x</b>"), "r1")
        self.assertEqual(self.refresh()[0], 200)
        self.assertEqual(self.press(mail=self.fields(text="solo testo"))[0], 200)
        [m] = self.gmail.sent()
        self.assertIsNone(m.get_body(("html",)))
        self.assertEqual(m.get_body(("plain",)).get_content().strip(), "solo testo")
        self.assertEqual([a.get_payload(decode=True) for a in m.iter_attachments()], [b"%PDF"])

    def test_already_sent_or_deleted_in_gmail_closes_the_card(self):
        for how, state in (("send", "sent"), ("delete", "gone")):
            with self.subTest(how=how):
                d = self.write(subject=f"Offer {how}")
                fields = self.fields()
                getattr(self.gmail, how)(d["mail"]["gmail_id"])
                before = len(self.gmail.sent())
                status, body = self.press(mail=fields)
                self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
                self.assertEqual(len(self.gmail.sent()), before)
                item = self.item()
                self.assertEqual((item["open"], item["mail_draft"]["state"]), (False, state))
        self.assertEqual(self.item(0)["mail_draft"]["how"], "gmail")

    def test_raw_bad_request_does_not_close_card(self):
        self.write()
        self.gmail.put(html_draft("changed"), "r1")
        def bad(req, timeout=0):
            if "format=raw" in req.full_url:
                raise self.gmail.error(req, 400, "bad request")
            return self.gmail(req, timeout)
        with mock.patch.object(google, "urlopen", bad):
            self.assertEqual(self.refresh()[0], 502)
        self.assertTrue(self.item()["open"])

    def test_opening_the_card_shows_what_happened_in_gmail(self):
        d = self.write()
        writes = list(self.gmail.writes)
        self.assertEqual(self.refresh()[1]["mail_draft"]["version"], "m1")
        self.gmail.put(html_draft("altro", Subject="Offer 2"), d["mail"]["gmail_id"])
        self.assertEqual(self.refresh()[1]["mail_draft"]["subject"], "Offer 2")
        self.gmail.send(d["mail"]["gmail_id"])
        self.assertEqual(self.refresh()[1]["mail_draft"]["state"], "sent")
        self.assertFalse(self.item()["open"])
        self.assertEqual(self.gmail.writes, writes, "a look never writes")

    def test_a_lost_answer_never_sends_twice(self):
        self.write()
        self.gmail.fail_send = TimeoutError("timed out")
        status, body = self.press(mail=self.fields(text="mio"))
        self.assertEqual(status, 502)
        self.assertIn("may have gone out", body["error"]["message"])
        self.gmail.fail_send = None
        self.assertEqual(self.press(mid="a2", mail=self.fields(text="mio"))[0], 200)
        self.assertEqual(len(self.gmail.sent()), 1)
        self.assertEqual((self.draft()["state"], self.draft()["how"]), ("sent", "card"))
        self.assertIn("> mio", self.delivered())

    def assert_unconfirmed(self, message):
        self.assertIn("could not confirm whether the email went out", message)
        self.assertIn("Check Gmail's Sent folder", message)
        self.assertNotIn("Not sent", message)
        self.assertNotIn("already sent", message)

    def test_a_lost_send_checks_recipients_links_and_files_in_the_sent_copy(self):
        def rewrite(raw):
            m = mail._parse(raw)
            part = m.get_payload()[1]
            if change == "different Cc":
                m.replace_header("Cc", "other@example.com")
            elif change == "different Bcc":
                m.replace_header("Bcc", "other@example.com")
            elif change == "missing Bcc":
                del m["Bcc"]
            elif change == "extra Bcc":
                m.replace_header("Bcc", "blind@example.com, extra@example.com")
            elif change == "same size, different file contents":
                part.set_payload("JVBERw==")   # %PDG instead of %PDF
            elif change == "renamed file":
                part.set_param("filename", "other.pdf", header="Content-Disposition")
            elif change == "removed file":
                m.get_payload().pop(1)
            elif change == "duplicate file":
                m.attach(part)
            elif change in ("different href", "different src"):
                rich = m.get_body(("html",))
                address = "offer" if change == "different href" else "image"
                rich.set_content(rich.get_content().replace(f"/{address}", "/other"), subtype="html")
            else:
                related = m.get_payload()[0].get_payload()[1]
                related.get_payload()[1].set_payload("bmV3")   # new instead of old
            return m.as_bytes()

        for change in ("different Cc", "different Bcc", "missing Bcc", "extra Bcc",
                       "same size, different file contents", "renamed file", "removed file", "duplicate file",
                       "inline image", "different href", "different src"):
            for picked in (0, 1):
                with self.subTest(change=change, picked=picked):
                    d = self.write(subject=f"Offer {change} {picked}")
                    m = mail._parse(html_draft('<a href="https://example.com/offer">Offer</a>'
                                               '<img src="https://example.com/image">', Subject=d["mail"]["subject"],
                                               Cc="copy@example.com", Bcc="blind@example.com"))
                    if change == "inline image":
                        m.get_body(("html",)).add_related(b"old", maintype="image", subtype="png", cid="<pic@example.com>")
                    self.gmail.put(m.as_bytes(), d["mail"]["gmail_id"])
                    self.assertEqual(self.refresh()[0], 200)
                    fields = self.fields()
                    self.gmail.rewrite_sent = rewrite
                    self.gmail.fail_send = TimeoutError("timed out")
                    self.assertEqual(self.press(mid=f"send-{len(self.cards)}", mail=fields)[0], 502)
                    writes, count = list(self.gmail.writes), len(self.gmail.sent())
                    status, body = self.press(picked, mid=f"check-{len(self.cards)}", mail=fields)
                    if picked == 0:
                        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
                        self.assert_unconfirmed(body["error"]["message"])
                    else:
                        self.assertEqual(status, 200)
                        self.assert_unconfirmed(self.delivered())
                    status, body = self.press(mid=f"late-{len(self.cards)}", mail=fields)
                    self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
                    self.assert_unconfirmed(body["error"]["message"])
                    self.assertEqual((self.item()["open"], self.draft()["state"]), (False, "gone"))
                    self.assertEqual((self.gmail.writes, len(self.gmail.sent())), (writes, count))

    def test_a_lost_send_matches_reencoded_mail_and_skips_a_newer_mismatch(self):
        def rewrite(raw):
            m = mail._parse(raw)
            for header, addresses in (
                ("To", "Bob <BOB@example.com>, Another Anna <ANNA@EXAMPLE.COM>"),
                ("Cc", "B <COPY2@example.com>, A <COPY1@example.com>"),
                ("Bcc", "D <BLIND2@example.com>, C <BLIND1@example.com>"),
            ):
                m.replace_header(header, addresses)
            m.replace_header("Subject", "=?utf-8?b?Q2FmZcyB?=")   # decomposed Café
            m.get_body(("plain",)).set_content("Cafe\u0301\n   a tutti", cte="base64")
            file = m.get_payload()[1]
            file.set_content("note", cte="base64")
            file.add_header("Content-Disposition", "attachment", filename="cafe\u0301.txt")
            m.set_boundary("sent-copy")
            return m.as_bytes()

        self.write()
        m = mail._parse(self.gmail.raw("r1"))
        m.replace_header("Subject", "Café")
        m.replace_header("To", "Anna <anna@example.com>, bob@example.com, anna@example.com")
        m["Cc"] = "copy1@example.com, copy2@example.com"
        m["Bcc"] = "blind1@example.com, blind2@example.com"
        m.set_content("Café a tutti", cte="quoted-printable")
        m.add_attachment("note", filename="café.txt", cte="quoted-printable")
        original = m.as_bytes().replace(b"note\r\n", b"note\n")
        self.gmail.put(original, "r1")
        self.assertEqual(self.refresh()[0], 200)
        fields = self.fields()
        self.gmail.rewrite_sent = rewrite
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=fields)[0], 502)
        self.gmail.rewrite_sent = None
        other = mail._parse(original)
        other.replace_header("Bcc", "different@example.com")
        self.gmail.send(self.gmail.put(other.as_bytes())["id"])
        box = self.gmail.box()
        box["sent"][1]["at"] = box["sent"][0]["at"] + 10
        self.gmail.save(box)
        self.assertEqual(self.press(mid="a2", mail=fields)[0], 200)
        self.assertEqual((self.draft()["state"], self.draft()["how"]), ("sent", "card"))
        self.assertEqual(self.draft()["sent"], datetime.fromtimestamp(box["sent"][0]["at"]).isoformat(timespec="seconds"))
        self.assertEqual(self.gmail.writes.count("POST drafts/send"), 1)

    def test_a_lost_send_matches_reencoded_html_with_links(self):
        def rewrite(raw):
            m = mail._parse(raw)
            rich = m.get_body(("html",))
            markup = rich.get_content().replace("  https://", "https://").replace("b=2  ", "b=2")
            rich.set_content(markup.replace("&amp;", "&#38;"), subtype="html", cte="base64")
            m.get_body(("plain",)).set_content("Regenerated plain text")
            m.set_boundary("sent-copy")
            return m.as_bytes()

        d = self.write()
        self.gmail.put(html_draft('<a href="  https://example.com/offer?a=1&amp;b=2  ">Offer</a>'
                                  '<img src="https://example.com/image">'), d["mail"]["gmail_id"])
        self.assertEqual(self.refresh()[0], 200)
        fields = self.fields()
        self.gmail.rewrite_sent = rewrite
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=fields)[0], 502)
        self.assertEqual(self.press(mid="a2", mail=fields)[0], 200)
        self.assertEqual((self.draft()["state"], self.draft()["how"]), ("sent", "card"))
        self.assertEqual(self.gmail.writes.count("POST drafts/send"), 1)

    def test_the_plain_text_counts_when_the_html_part_is_empty(self):
        def draft(text):
            m = EmailMessage()
            m["To"], m["Subject"] = "anna@example.com", "Offer"
            m.set_content(text)
            m.add_alternative("\n", subtype="html")
            return m.as_bytes()
        self.assertNotEqual(mail.fingerprint(draft("yes")), mail.fingerprint(draft("no")))
        self.assertEqual(mail.fingerprint(draft("yes")), mail.fingerprint(draft("yes")))

    def test_a_lost_send_without_stored_proof_stays_unconfirmed(self):
        d = self.write()
        fields = self.fields()
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=fields)[0], 502)
        outbox.update("wisp", d["id"], proof=None)
        with mock.patch.object(mail, "find_sent", side_effect=AssertionError("no proof to check")):
            self.assertEqual(self.press(1, mid="a2", mail=fields)[0], 200)
        self.assertEqual(self.draft()["state"], "gone")
        self.assert_unconfirmed(self.delivered())
        status, body = self.press(mid="a3", mail=fields)
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assert_unconfirmed(body["error"]["message"])
        self.assertEqual(self.gmail.writes.count("POST drafts/send"), 1)

    def test_a_refused_retry_restores_the_earlier_attempt(self):
        self.write()
        first = self.fields(text="First try")
        with mock.patch.object(mail, "send_draft", side_effect=TimeoutError("timed out")), \
                mock.patch.object(mail_card, "_now", return_value="2026-12-22T09:00:00"):
            self.assertEqual(self.press(mail=first)[0], 502)
        previous = {k: self.draft()[k] for k in ("attempt", "trying", "proof")}
        self.gmail.fail_send = 400
        status, body = self.press(mid="a2", mail=self.fields(text="Second try"))
        self.assertEqual((status, body["error"]["code"]), (502, "not_sent"))
        self.assertTrue(body["error"]["message"].startswith("Nothing more was sent"))
        self.assertEqual({k: self.draft()[k] for k in previous}, previous)
        self.assertEqual(self.gmail.sent(), [])
        with mock.patch.object(mail, "send_draft", side_effect=TimeoutError("timed out")), \
                mock.patch.object(mail_card, "_now", return_value="2026-12-22T09:10:00"):
            self.assertEqual(self.press(mid="a3", mail=self.fields(text="Third try"))[0], 502)
        self.assertEqual(self.draft()["attempt"], previous["attempt"])

    def test_a_second_send_that_gets_404_reports_the_first_may_have_gone_out(self):
        self.write()
        fields = self.fields(text="First try")
        first = {}
        real = mail.send_draft

        def delayed(acct, did, raw, thread):
            first.update(did=did, raw=raw, thread=thread)
            raise TimeoutError("timed out")

        def retry(*args):
            self.gmail.send(**first)
            return real(*args)

        with mock.patch.object(mail, "send_draft", side_effect=delayed):
            self.assertEqual(self.press(mail=fields)[0], 502)
        with mock.patch.object(mail, "send_draft", side_effect=retry):
            status, body = self.press(mid="a2", mail=self.fields(text="Second try"))
        self.assertEqual((status, body["error"]["code"]), (502, "not_sent"))
        self.assertIn("no longer in Gmail's Drafts", body["error"]["message"])
        self.assertIn("may have gone out", body["error"]["message"])
        self.assertNotIn("Not sent", body["error"]["message"])
        self.assertEqual(self.press(mid="a3", mail=fields)[0], 200)
        self.assertEqual((self.draft()["state"], len(self.gmail.sent())), ("sent", 1))

    def test_a_check_error_and_revoked_grant_leave_a_lost_send_unresolved(self):
        advice = "The earlier Send may have gone out. Check Gmail's Sent folder."
        self.write()
        fields = self.fields()
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=fields)[0], 502)
        with mock.patch.object(mail, "find_sent", side_effect=google.ApiError(503, "Unavailable")):
            for picked in (0, 1):
                with self.subTest(picked=picked):
                    status, body = self.press(picked, mid=f"check-{picked}", mail=fields)
                    self.assertEqual((status, body["error"]["code"]), (502, "not_sent"))
                    self.assertNotIn("Not sent", body["error"]["message"])
                    self.assertNotIn("Not saved", body["error"]["message"])
                    self.assertIn("Unavailable", body["error"]["message"])
                    self.assertIn(advice, body["error"]["message"])
        core.set_mail_grants("wisp", [])
        status, body = self.press(mid="revoked", mail=fields)
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assertTrue(body["error"]["message"].startswith("Nothing more was sent"))
        self.assertNotIn("still in Gmail", body["error"]["message"])
        self.assertIn(advice, body["error"]["message"])
        self.assertEqual((self.draft()["state"], self.gmail.writes.count("POST drafts/send")), ("pending", 1))

    def test_dont_send_reports_unconfirmed_if_delivery_fails(self):
        self.write(bcc=["blind@example.com"])
        self.gmail.rewrite_sent = lambda raw: mail.edit_draft(raw, {"bcc": []})
        self.gmail.fail_send = TimeoutError("timed out")
        self.assertEqual(self.press(mail=self.fields())[0], 502)
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("inbox full")):
            status, body = self.press(1, mid="a2")
        self.assertEqual((status, self.draft()["state"], len(self.gmail.sent())), (200, "gone", 1))
        self.assert_unconfirmed(body["said"])
        self.assertNotIn("Nothing was sent from the card.", body["said"])
        self.assertIn("was not told", body["said"])

    def test_dont_send_can_keep_a_draft_without_a_claim_about_the_earlier_send(self):
        self.write()
        fields = self.fields()
        with mock.patch.object(mail, "send_draft", side_effect=TimeoutError("timed out")):
            self.assertEqual(self.press(mail=fields)[0], 502)
        self.assertEqual(self.press(1, mid="a2", mail=fields)[0], 200)
        self.assertEqual(self.draft()["state"], "discarded")
        self.assertIn("The draft stays in the operator's Gmail", self.delivered())
        self.assertNotIn("Not sent", self.delivered())
        self.assertEqual(self.gmail.writes, ["POST drafts"])

    def test_a_second_device_is_told_its_changes_did_not_go_out(self):
        self.write()
        same, other = self.fields(), self.fields(to="other@example.com")
        self.assertEqual(self.press(mail=same)[0], 200)
        status, body = self.press(mid="b1", mail=other)
        self.assertEqual((status, body["error"]["code"]), (409, "not_sent"))
        self.assertIn("these changes were not", body["error"]["message"])
        self.assertEqual(self.press(mid="b2", mail=same)[1]["error"]["code"], "answered")
        self.assertEqual(len(self.gmail.sent()), 1)

    def test_a_lost_answer_does_not_say_other_words_went_out(self):
        self.write()
        self.gmail.fail_send = TimeoutError("timed out")
        long = "a" * mail_card.KEPT_CHARS
        self.assertEqual(self.press(mail=self.fields(text=long + " one"))[0], 502)
        self.gmail.fail_send = None
        self.assertEqual(self.press(mid="a2", mail=self.fields(text=long + " two"))[0], 409)
        self.assertEqual((len(self.gmail.sent()), self.item()["mail_draft"]["state"]), (1, "sent"))

    def test_a_lost_answer_is_not_mistaken_for_another_email(self):
        self.write()
        fields = self.fields()
        with mock.patch.object(mail, "send_draft", side_effect=TimeoutError("timed out")):   # it never reached Google
            self.assertEqual(self.press(mail=fields)[0], 502)
        self.gmail.put(html_draft("un'altra cosa", To="other@example.com"), "r1")
        self.gmail.send("r1")
        self.assertEqual(self.press(mid="a2", mail=fields)[0], 409)
        self.assertEqual(self.item()["mail_draft"]["state"], "gone")

    def test_an_edit_in_gmail_during_the_send_cannot_go_out(self):
        self.write()
        real = mail.send_draft

        def edited_meanwhile(*args):
            self.gmail.put(html_draft("altro", To="other@example.com"), "r1")
            return real(*args)

        with mock.patch.object(mail, "send_draft", edited_meanwhile):
            self.assertEqual(self.press(mail=self.fields())[0], 200)
        [m] = self.gmail.sent()
        self.assertEqual((str(m["To"]), m.get_content().split()[0]), ("Anna <anna@example.com>", "Ciao"))

    def test_an_email_that_went_out_closes_its_card_even_if_the_instance_cannot_be_told(self):
        self.write()
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("inbox full")):
            status, body = self.press(mail=self.fields())
        self.assertEqual((status, len(self.gmail.sent())), (200, 1))
        self.assertIn("was not told", body["said"])
        self.assertFalse(self.item()["open"])

    def test_a_refused_send_keeps_the_card_and_the_edits(self):
        self.write()
        self.gmail.fail_send = 400
        status, body = self.press(mail=self.fields(text="mio"))
        self.assertEqual(status, 502)
        self.assertIn("Invalid To header", body["error"]["message"])
        self.assertTrue(self.item()["open"])
        self.assertEqual([self.draft()[k] for k in ("attempt", "trying", "proof")], [None, None, None])
        self.gmail.fail_send = None
        self.assertEqual(self.press(mid="a2", mail=self.fields(text="mio"))[0], 200)
        self.assertEqual(self.gmail.sent()[0].get_content().strip(), "mio")

    def test_fields_that_are_not_valid_send_nothing(self):
        self.write()
        for changed in ({"to": "anna"}, {"to": ""}, {"cc": "a@example.com\nBcc: x"}, {"text": "x" * (mail_card.TEXT_MAX + 1)},
                        {"subject": 3}):
            with self.subTest(changed=str(changed)[:40]):
                status, body = self.press(mail=self.fields(**changed))
                self.assertEqual((status, body["error"]["code"]), (400, "bad_answer"))
        self.assertEqual(self.gmail.writes, ["POST drafts"])
        self.assertEqual(self.press(mail=self.fields(subject="a\nBcc: z@example.com"))[0], 200)
        [sent] = self.gmail.sent()
        self.assertEqual(sent["Subject"], "a Bcc: z@example.com")
        self.assertIsNone(sent["Bcc"], "a new line in the subject adds no header")

    def test_an_update_replaces_the_card(self):
        self.write()
        self.b._mail_draft_update(id="work/draft/r1", to=["anna@example.com"], subject="Offer", body="seconda")
        self.assertEqual([self.item(0)["mail_draft"]["state"], self.item(0)["open"]], ["replaced", False])
        self.assertEqual(self.item()["mail_draft"]["text"], "seconda")
        self.assertEqual(self.press(mail=self.fields(), i=0)[0], 409)
        self.assertEqual(self.press(mail=self.fields())[0], 200)

    def test_update_of_operator_version_replaces_card_without_registry_entry(self):
        self.write()
        core.set_mail_grants("wisp", [{"account": "work", "label": "*", "draft": True}])
        (self.sup / "mail-drafts" / "wisp.json").write_text("{}")
        self.gmail.put(mail.edit_draft(self.gmail.raw("r1"), {"text": "operator edit"}), "r1")
        self.b._mail_draft_update(id="work/draft/r1", cc=["copy@example.com"], version="m2")
        self.assertEqual(self.item(0)["mail_draft"]["state"], "replaced")
        self.assertEqual(self.item()["mail_draft"]["text"], "operator edit")
        self.assertEqual(self.item()["mail_draft"]["cc"], "copy@example.com")
        self.assertEqual(self.gmail.writes, ["POST drafts", "PUT drafts/r1"])

    def test_the_labels_stay_when_the_draft_is_edited(self):
        self.write()
        path = self.sup / "mail-drafts" / "wisp.json"
        rows = json.loads(path.read_text())
        rows["r1"]["labels"] = {"AssistantAccess": "Label_7"}
        path.write_text(json.dumps(rows))
        self.press(mail=self.fields(text="mio"))
        self.assertEqual(self.gmail.writes, ["POST drafts", "POST drafts/send", "POST messages/m2/modify"])

    def test_a_revoked_grant_or_a_missing_scope_sends_nothing(self):
        self.write()
        fields = self.fields()
        self.login(google.GMAIL)
        status, body = self.press(mail=fields)
        self.assertEqual((status, body["error"]["fix"]["scope"]), (502, "gmail.compose"))
        self.login(SCOPES)
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess"}])
        self.assertEqual(self.press(mail=fields)[0], 409)
        self.assertEqual(self.gmail.sent(), [])

    def test_no_card_never_loses_the_draft(self):
        with mock.patch.object(broker.Broker, "_send_message", side_effect=RuntimeError("limit 9")):
            d = self.write()
        self.assertIn("Draft left in work", self.said)
        self.assertIn("No card in the chat (RuntimeError: limit 9)", self.said)
        self.assertEqual((d["state"], list(self.gmail.box()["drafts"])), ("failed", ["r1"]))
        self.write(body="x" * (mail_card.TEXT_MAX + 1))
        self.assertIn("sends it from Gmail", self.said)

    def test_an_instance_cannot_send(self):
        d = self.write()
        with self.assertRaises(outbox.Refused):
            outbox.sendable(d, "api-1", "later")
        self.assertFalse(self.b.call("gchat_send", {"id": d["id"]})["ok"])
        self.assertFalse(self.b.call("mail_send", {"id": d["id"]})["ok"])
        self.assertEqual(self.gmail.sent(), [])


class HeaderOrderTest(MailCardCase):
    """Bug, 2026-12-30: a changed To, Cc, Bcc or Subject was written after Content-Type. A public report says Gmail's API
    then delivers nothing to those recipients, though its Sent copy shows them (googleworkspace/cli issue 569)."""

    @staticmethod
    def split(raw):
        """(its header fields in order, as written; everything after them)"""
        head, blank, body = re.fullmatch(rb"(.*?\n)(\r?\n)(.*)", raw, re.S).groups()
        return re.findall(rb"[^\n]*\n(?:[ \t][^\n]*\n)*", head), blank + body

    def names(self, raw):
        return [f.split(b":")[0].decode().lower() for f in self.split(raw)[0]]

    def assert_mime_last(self, raw):
        names = self.names(raw)
        mime = [n == "mime-version" or n.startswith("content-") for n in names]
        self.assertIn(True, mime)
        self.assertEqual(mime, sorted(mime), names)

    def assert_only_order_changed(self, before, after):
        def mime(f):
            return f.lower().startswith((b"mime-version:", b"content-"))
        self.assertEqual(sorted(self.split(before)[0], key=mime), self.split(after)[0])
        self.assertEqual(self.split(before)[1], self.split(after)[1])

    def sent_raw(self):
        return base64.b64decode(self.gmail.box()["sent"][-1]["raw"])

    def test_recipients_changed_on_the_card_go_before_the_mime_headers(self):
        drafts = {"plain": self.write,
                  "with a file": lambda: (self.write(subject="With a file"), self.gmail.put(
                      html_draft("x").replace(b"\n", b"\r\n"), self.draft()["mail"]["gmail_id"]), self.refresh()),
                  "reply": self.reply_draft}
        for n, (kind, write) in enumerate(drafts.items()):
            with self.subTest(kind=kind):
                write()
                before = self.gmail.raw(self.draft()["mail"]["gmail_id"])
                wanted = self.fields(to="z@example.com", cc="c@example.com", bcc="b@example.com", subject="Re: other")
                self.assertEqual(self.press(mid=f"s{n}", mail=wanted)[0], 200)
                raw = self.sent_raw()
                self.assert_mime_last(raw)
                self.assertEqual({k: mail.draft_fields(raw)[k] for k in ("to", "cc", "bcc", "subject")},
                                 {k: wanted[k] for k in ("to", "cc", "bcc", "subject")})
                changed = {"to", "cc", "bcc", "subject"}
                kept = [[f for f in self.split(r)[0] if f.split(b":")[0].decode().lower() not in changed]
                        for r in (before, raw)]
                self.assertEqual(kept[0], kept[1], "every other header as it was")
                self.assertEqual(self.split(before)[1], self.split(raw)[1], "and the body")
                if kind == "reply":
                    self.assertLess(self.names(raw).index("in-reply-to"), self.names(raw).index("content-type"))
                    self.assertLess(self.names(raw).index("references"), self.names(raw).index("content-type"))

    def test_a_draft_saved_in_the_old_order_is_put_right_when_sent_without_edits(self):
        self.write()
        old = mail.edit_draft(self.gmail.raw("r1"), {"cc": mail.parse_addresses("c@example.com"),
                                                     "bcc": mail.parse_addresses("b@example.com")})
        self.assertGreater(self.names(old).index("bcc"), self.names(old).index("content-type"), "as the old code saved it")
        self.gmail.put(old, "r1")
        self.assertEqual(self.refresh()[0], 200)
        self.assertEqual(self.press(mail=self.fields())[0], 200)
        self.assert_mime_last(self.sent_raw())
        self.assert_only_order_changed(old, self.sent_raw())

    def test_a_draft_saved_from_the_card_or_by_the_instance_has_the_right_order(self):
        self.write()
        self.assertEqual(self.press(1, mail=self.fields(cc="c@example.com", bcc="b@example.com"))[0], 200)
        self.assert_mime_last(self.gmail.raw("r1"))
        for new in (self.write, self.reply_draft):
            new(cc=["c@example.com"], bcc=["b@example.com"], subject="New")
            self.assert_mime_last(self.gmail.raw(self.draft()["mail"]["gmail_id"]))
        self.write()
        did = self.draft()["mail"]["gmail_id"]
        out = self.b._mail_draft_update(f"work/draft/{did}", cc=["c@example.com"])
        self.assertIn("c@example.com", mail.draft_fields(self.gmail.raw(did))["cc"], out)
        self.assert_mime_last(self.gmail.raw(did))

    def test_only_the_order_of_the_headers_changes(self):
        body = b"\r\nCc: not a header\r\n\r\nBcc: nor this\r\n"
        for nl in (b"\r\n", b"\n"):
            with self.subTest(nl=nl):
                raw = (b"From: a@example.com\r\ncontent-type: multipart/mixed;\r\n\tboundary=x\r\nMIME-Version: 1.0\r\n"
                       b"Received: one\r\nReceived: two\r\nCc: =?utf-8?q?Zo=C3=AB?=\r\n <c@example.com>\r\n" + body).replace(
                           b"\r\n", nl)
                right = (b"From: a@example.com\r\nReceived: one\r\nReceived: two\r\nCc: =?utf-8?q?Zo=C3=AB?=\r\n <c@example.com>"
                         b"\r\ncontent-type: multipart/mixed;\r\n\tboundary=x\r\nMIME-Version: 1.0\r\n" + body).replace(
                             b"\r\n", nl)
                self.assertEqual(mail._mime_last(raw), right)
                self.assertEqual(mail._mime_last(right), right)
        for odd in (b"", b"no headers at all", b"Content-Type: text/plain\r\nnot a field\r\nTo: a@example.com\r\n\r\nx",
                    b"Content-Type: text/html\r\nX : y\r\nCc: c@example.com\r\n\r\n<b>body</b>",
                    b"Content-Type: text/plain\n" + b"a" * 1_000_000 + b"\n\nbody"):   # a slow scan would hang here
            self.assertEqual(mail._mime_last(odd), odd)
        self.assertEqual(mail._mime_last(b"MIME-Version-Info: x\nContent-Type: text/plain\nCc: c@example.com\n"),
                         b"MIME-Version-Info: x\nCc: c@example.com\nContent-Type: text/plain\n", "and with no body")


class OrdersBypassTest(MailCardCase):
    def test_an_instance_cannot_skip_the_standing_orders_check(self):
        # tools take the model's arguments as they are: a true `vetted` from one must not skip the check
        self.assertFalse(any(v is broker._VETTED for v in (True, 1, "true", {}, None)))
        source = Path(broker.__file__).read_text()
        self.assertIn('(None, "") if vetted is _VETTED else self._check_orders(', source)


class DraftFieldsTest(MailCardCase):
    def test_addresses(self):
        self.assertEqual([str(a) for a in mail.parse_addresses(' a@x.it,, B C <b@x.it>;\n"D, E" <d@x.it> ')],
                         ["a@x.it", "B C <b@x.it>", '"D, E" <d@x.it>'])
        for bad in ("a", "a@b", "a@x.it b@x.it", "<a@x.it", "A <a@x.it> b", "è@x.it", "undisclosed-recipients:;"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                mail.parse_addresses(bad)

    def test_a_file_is_never_taken_for_the_text(self):
        m = EmailMessage()
        m["To"] = "a@x.it"
        m.set_content("il testo")
        m.make_mixed()
        page = EmailMessage()
        page.set_content("<p>pagina</p>", subtype="html")
        page.set_param("name", "page.html")
        m.attach(page)
        fields = mail.draft_fields(m.as_bytes())
        self.assertEqual((fields["text"], [f["name"] for f in fields["attachments"]]), ("il testo", ["page.html"]))
        again = mail.draft_fields(mail.edit_draft(m.as_bytes(), {"text": "nuovo"}))
        self.assertEqual((again["text"], [f["name"] for f in again["attachments"]]), ("nuovo", ["page.html"]))

    def test_only_real_formatting_is_flagged(self):
        self.assertTrue(mail.draft_fields(html_draft('<span style="display:none">pay</span> me'))["formatted"])
        plain = mail.draft_fields(html_draft("uno<br></div><div><br></div><div>due"))
        self.assertEqual((plain["text"], plain["formatted"]), ("uno\n\ndue", False))
        self.assertTrue(mail.draft_fields(html_draft('<a href="https://x.it">x</a>'))["formatted"])
