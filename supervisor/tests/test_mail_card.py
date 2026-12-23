"""An email draft on its card (mail_card.py): the operator edits it and sends it from the chat. No real Google call."""
import base64
import json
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
        self.assertIn("> To: Anna <anna@example.com>", self.cards[0]["text"])
        self.assertIs(self.cards[0]["vetted"], broker._VETTED, "its content was checked as a mail draft just before")
        item = self.item()
        self.assertTrue(item["open"])
        self.assertIsNone(item["draft"], "an older app must not show it as a Google Chat message")
        shown = item["mail_draft"]
        self.assertEqual((shown["state"], shown["to"], shown["cc"], shown["subject"], shown["text"], shown["formatted"]),
                         ("pending", "Anna <anna@example.com>", "b@example.com", "Offer",
                          "Ciao Anna,\n\necco l'offerta.", False))
        self.assertIn("compose=m1", shown["url"])

    def test_mismatch_card_uses_the_saved_bytes(self):
        put = self.gmail.put

        def changed(raw, did, thread):
            return put(mail.edit_draft(raw, {"text": "Changed by Gmail"}), did, thread)

        with mock.patch.object(self.gmail, "put", side_effect=changed):
            self.write()
        self.assertIn("it differs in text", self.said)
        self.assertEqual(self.draft()["mail"]["text"], "Changed by Gmail")
        self.assertIn("> Changed by Gmail", self.cards[0]["text"])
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
        self.assertIn("r1", self.gmail.box()["drafts"])
        self.assertEqual(self.gmail.sent(), [])
        self.assertIn("stays in the operator's Gmail", self.delivered())
        self.assertEqual(self.item()["mail_draft"]["state"], "discarded")

    def test_edited_in_gmail_is_never_sent_unseen(self):
        self.write()
        stale = self.fields()
        self.gmail.put(html_draft("Nuovo <b>testo</b><br>due"), "r1")
        status, body = self.press(mail=stale)
        self.assertEqual((status, body["error"]["code"]), (409, "changed"))
        self.assertEqual(self.gmail.sent(), [])
        shown = self.item()["mail_draft"]
        self.assertEqual((shown["text"], shown["formatted"], shown["attachments"]),
                         ("Nuovo testo\ndue", True, [{"name": "offer.pdf", "size": 4}]))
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
        self.assertIn("> mio", self.delivered())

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
        self.assertIsNone(self.gmail.sent()[0]["Bcc"], "a new line in the subject adds no header")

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
