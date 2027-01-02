"""Approval cards preserve their values through Markdown and require the full view."""
import html
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import (action_ticket, broker, browser_act, calendar_proposals, core, docs_card, file_card, gdoc_edit,
                        group_context, logins, mail, mail_card, meeting_proposals, meetings, outbox, tabs, telegram, voices,
                        waiting, web_alerts, web_md)

MARKUP = "[pay](https://evil.example) ![x](https://evil.example/p.png) `tick` &amp; ~~strike~~"
HIDDEN = "\u202e\u200b"
MARKERS = "[U+202E][U+200B]"
ENGLAND = "🏴" + "".join(chr(0xE0000 + ord(c)) for c in "gbeng") + "\U000e007f"


class LiteralCardTest(unittest.TestCase):
    def blocks(self, rendered, *, links=0):
        self.assertEqual(rendered.count("<a "), links, rendered)
        self.assertNotIn("🖼", rendered)
        self.assertNotIn("<img", rendered)
        return [html.unescape(s) for s in re.findall(r"<pre[^>]*><code[^>]*>(.*?)</code></pre>", rendered, re.S)]

    def test_only_contextual_joiners_and_the_three_flags_are_allowed(self):
        for text in ("👩‍👩‍👧‍👦", "👩🏿‍💻", "🙂\u200d↔\ufe0f", "❤️‍🔥", "می‌روم", "അവന്\u200d", "✔\ufe0e done", "☀\ufe0f ‼\ufe0f ℹ\ufe0f 1\ufe0f\u20e3 #\ufe0f\u20e3", "क्\u200d ख", ENGLAND,
                     "🏴" + "".join(chr(0xE0000 + ord(c)) for c in "gbsct") + "\U000e007f",
                     "🏴" + "".join(chr(0xE0000 + ord(c)) for c in "gbwls") + "\U000e007f"):
            with self.subTest(text=text):
                self.assertEqual(action_ticket.visible(text, "value"), text)
                self.assertEqual(action_ticket.reveal(text), text)
        for text, char in (("x‍y", "\u200d"), ("👩‌👩", "\u200c"), ("ا‍1", "\u200d"), ("x\U000e0067", "\U000e0067"),
                           (ENGLAND[:-1], "\U000e0067"), ("x\xad", "\xad"), ("x\u3164", "\u3164"),
                           # Bug: U+FE0F passed anywhere, so a card showed a command that was not the one that ran.
                           ("rm a\ufe0f", "\ufe0f"), ("\ufe0f", "\ufe0f"), ("1\ufe0f", "\ufe0f"), (" \ufe0f", "\ufe0f"),
                           ("☀\ufe0f\ufe0f", "\ufe0f")):
            with self.subTest(text=text):
                self.assertEqual(action_ticket.hidden(text), char)
        self.assertEqual(action_ticket.reveal(HIDDEN), MARKERS)

    def test_plain_preserves_punctuation_and_spaces(self):
        value = MARKUP + "  | #"
        escaped = action_ticket.plain(value)
        for rendered in (web_md.inline(escaped), telegram.to_html(escaped)):
            self.assertEqual(self.blocks(rendered), [])
            self.assertEqual(html.unescape(rendered), value)

    def test_browser_values_and_complete_same_site_destination(self):
        url = "https://example.test/one/page"
        target = "../two?q=ok#confirm"
        written = MARKUP + HIDDEN + ENGLAND
        facts = {"url": url, "href": target, "label": written, "fields": [{"label": "Name", "value": written}]}
        card = browser_act.card_text(facts, "click", {})
        data, = self.blocks(web_md.render(card))
        self.assertIn('Destination: "https://example.test/two?q=ok#confirm"', data)
        label = data.split("Action: click ", 1)[1].split("\n", 1)[0]
        self.assertIn(r"\u202e\u200b", label)
        self.assertEqual(json.loads(label), written)
        self.assertNotIn(HIDDEN, data)
        for target in ("javascript:void(0)", None):
            self.assertNotIn("Destination:", browser_act.card_text({**facts, "href": target}, "click", {}))
        for key in ("text", "option", "key"):
            with self.subTest(key=key), self.assertRaisesRegex(tabs.Refused, r"U\+202E"):
                browser_act.card_text(facts, "type", {key: written})
        with self.assertRaisesRegex(tabs.Refused, re.escape(browser_act.TOO_MUCH)):
            browser_act.card_text({**facts, "title": "x" * 7000}, "click", {})

    def test_chat_and_whatsapp_values_are_literal_and_messages_refuse_hidden_text(self):
        body = MARKUP + "\n```\nwith\ta tab"
        draft = {"label": MARKUP + HIDDEN + "\nRoom", "text": body}
        for card, links in ((outbox.card_text(draft), 0), (outbox.whatsapp_note(draft, "123"), 1)):
            for render in (web_md.render, telegram.to_html):
                with self.subTest(links=links, render=render.__module__):
                    rendered = render(card)
                    self.assertEqual(self.blocks(rendered, links=links), [body])
                    self.assertIn(MARKUP + MARKERS + "[U+000A]Room", html.unescape(rendered))
        b = broker.Broker.__new__(broker.Broker)
        for draft_message in (b._gchat_draft, b._whatsapp_draft):
            with self.assertRaisesRegex(ValueError, r"U\+202E"):
                draft_message("example", MARKUP + HIDDEN)
        self.assertEqual(b._draft_text("a" + " " * 40 + "b"), "a" + " " * 40 + "b")

    def test_gmail_preview_spells_out_hidden_text_and_fits_long_headers(self):
        value = MARKUP + HIDDEN
        email = {"to": value, "cc": "", "bcc": "", "subject": value, "text": value, "attachments": [{"name": value}]}
        card = mail_card.card_text(email, "work")
        self.assertEqual(self.blocks(web_md.render(card)), [
            f"To: {MARKUP}{MARKERS}\nSubject: {MARKUP}{MARKERS}\nAttachment: {MARKUP}{MARKERS}\n\n{MARKUP}{MARKERS}"])
        for email in ({**email, "text": "x" * (mail_card.CARD_CHARS + 1)}, {**email, "to": "`" * 9000}):
            card = mail_card.card_text(email, "work")
            self.assertLessEqual(len(card), broker.MAX_MESSAGE_CHARS)
            self.assertEqual(len(self.blocks(web_md.render(card))), 1)
            self.assertTrue(card.endswith("This is not the whole email. It is sent only from the card that shows all of it."))

    def test_mail_agent_fields_refuse_hidden_text_and_reply_defaults_remove_it(self):
        b = broker.Broker.__new__(broker.Broker)
        clean = {"account": "work", "to": ["a@example.com"], "subject": "Title", "body": "Body"}
        for k, value in (("body", MARKUP + HIDDEN), ("subject", MARKUP + HIDDEN), ("to", ["A" + HIDDEN + " <a@example.com>"]),
                         ("cc", ["c" + HIDDEN + "@example.com"]), ("bcc", ["b" + HIDDEN + "@example.com"])):
            with self.subTest(field=k), self.assertRaisesRegex(ValueError, r"U\+202E"):
                b._mail_draft(**{**clean, k: value})
        for change in ({"body": MARKUP + HIDDEN}, {"edits": [{"find": "x", "replace": MARKUP + HIDDEN}]},
                       {"add_attachments": ["file" + HIDDEN + ".txt"]}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, r"U\+202E"):
                b._mail_draft_update("example", **change)
        with self.assertRaisesRegex(ValueError, r"U\+202E"):
            b._draft_files(["file" + HIDDEN + ".txt"])
        headers = [{"name": "From", "value": f"Example{HIDDEN} <a@example.com>"},
                   {"name": "Subject", "value": "Title" + HIDDEN}]
        defaults = mail.reply_defaults([{"payload": {"headers": headers}}], set())
        self.assertEqual((defaults["subject"], defaults["to"]), ("Re: Title", ["Example <a@example.com>"]))

    def test_oversize_draft_card_stops_before_delivery(self):
        b = mock.Mock(spec=broker.Broker)
        b.as_of = None
        b.talk_id = None
        with self.assertRaisesRegex(ValueError, "too long for one card.*Shorten the text"):
            broker.Broker._draft_card(b, {"id": "example"}, "x" * (broker.MAX_MESSAGE_CHARS + 1), None)
        b._send_message.assert_not_called()

    def test_docs_marks_existing_hidden_chars_and_refuses_new_ones(self):
        old = f"Before {MARKUP}{HIDDEN}\n"
        paragraph = {"paragraph": {"elements": [{"startIndex": 1, "textRun": {"content": old}}]}}
        doc = gdoc_edit.parse({"title": MARKUP + HIDDEN,
                               "tabs": [{"documentTab": {"body": {"content": [paragraph]}}}]})
        changes, _ = gdoc_edit.plan(doc, gdoc_edit.check_edits([{"old": "Before", "new": "After"}]))
        card = docs_card.card_text({"title": doc.title, "changes": changes}, "work", "")
        rendered = web_md.render(card)
        self.assertEqual(self.blocks(rendered), [f"@@\n- Before {MARKUP}{MARKERS}\n+ After {MARKUP}{MARKERS}"])
        self.assertIn(MARKUP + MARKERS, html.unescape(rendered))
        for bad in (HIDDEN, "\u3164", "x‍y"):
            with self.assertRaises(gdoc_edit.Refused):
                gdoc_edit.check_edits([{"old": "Before", "new": MARKUP + bad}])
        with self.assertRaisesRegex(gdoc_edit.Refused, r"U\+202E"):
            docs_card.propose(None, "work", "doc", "example", None, [], MARKUP + HIDDEN)

    def test_file_cards_show_literal_notes_and_refuse_hidden_values(self):
        for want in ({"kind": "marks", "name": MARKUP, "pages": [], "purpose": "signature"},
                     {"kind": "photo", "purpose": MARKUP}):
            with self.subTest(kind=want["kind"]):
                card = file_card.card_text({**want, "note": MARKUP})
                self.assertEqual(self.blocks(web_md.render(card)), [MARKUP])
        for operation in (lambda: file_card.propose(None, "file" + HIDDEN + ".pdf", "notes"),
                          lambda: file_card.propose(None, "file.pdf", "notes", MARKUP + HIDDEN),
                          lambda: file_card.propose_photo(None, "Example" + HIDDEN),
                          lambda: file_card.propose_photo(None, "Example", MARKUP + HIDDEN)):
            with self.assertRaisesRegex(ValueError, r"U\+202E"):
                operation()

    def test_calendar_reveals_external_values_and_fences_telegram(self):
        value = MARKUP + HIDDEN
        row = {"id": "example", "instance": "example", "tool": "calendar_move", "state": "pending",
               "request": {"body": {"summary": "New", "description": value}}, "before": {"summary": value},
               "account": "work", "calendar": "primary", "calendar_name": value, "attendees": [value],
               "created_at": "", "expires_at": ""}
        shown = calendar_proposals.view(row)
        self.assertEqual(shown["changes"], [f"Previous title: {MARKUP}{MARKERS}", f"Description: {MARKUP}{MARKERS}"])
        self.assertEqual(shown["calendar"], f"work/{MARKUP}{MARKERS}")
        self.assertEqual(shown["notified"], [MARKUP + MARKERS])
        quiet = calendar_proposals.view({**row, "request": {**row["request"], "sendUpdates": "none"}})
        self.assertEqual(quiet["notified"], [])
        self.assertIn("Who would be told: nobody", calendar_proposals.whole(quiet))
        with mock.patch("supervisor.channel.route", return_value=("telegram", None)), \
                mock.patch.object(telegram, "tokens", return_value={"example": "token"}), \
                mock.patch.object(telegram, "paired_id", return_value=123), \
                mock.patch("supervisor.web.url", return_value="https://example.test"), \
                mock.patch.object(telegram, "send") as send:
            calendar_proposals._notify(row)
        data, = self.blocks(telegram.to_html(send.call_args.args[2]))
        self.assertIn(f"Description: {MARKUP}{MARKERS}", data)

    def test_calendar_rejects_hidden_fields_and_multiline_titles_or_locations(self):
        b = mock.Mock(spec=broker.Broker)
        b.calendar_grants.return_value = [{"account": "work", "name": "example", "write": True}]
        values = {"title": "Title", "location": "Room", "description": "Notes", "attendees": None}
        for field in values:
            value = [{"email": "a" + HIDDEN + "@example.com"}] if field == "attendees" else MARKUP + HIDDEN
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, r"U\+202E"):
                broker.Broker._calendar_write(b, "calendar_create", "work/example", start="", end="", timezone="",
                                              **{**values, field: value})
        for field in ("title", "location"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "must be one line"):
                broker.Broker._calendar_write(b, "calendar_create", "work/example", start="", end="", timezone="",
                                              **{**values, field: "Line one\nLine two"})
        b._google_account.assert_not_called()

    def test_login_descriptions_reveal_hidden_characters(self):
        recipe = logins.recipe(["example.com"], {"url": "https://example.com/login", "form": {
            "field": MARKUP + HIDDEN + "{{password}}"}}, {"reply": "reply"}, {"headers": {"X": "{{reply}}"}})
        self.assertIn(MARKUP + MARKERS + "{{password}}", logins.uses(recipe)[0])

    def test_a_login_value_cannot_pass_for_the_end_of_its_line(self):
        recipe = logins.recipe(["example.com"], {"url": "https://example.com/login", "form": {
            "field": "{{password}}”\nx"}}, {"reply": "reply"}, {"headers": {"X": "{{reply}}"}})
        self.assertIn("inside “{{password}}[U+201D][U+000A]x”", logins.uses(recipe)[0])

    def test_meeting_notification_marks_the_cut(self):
        row = {"id": "example", "speaker": "M1", "instance": "example", "name": "Example", "why": "x" * 301}
        with mock.patch("supervisor.webpush.notify") as notify:
            meeting_proposals._notify(row, {"id": "example"})
        body = notify.call_args.args[0]["body"]
        self.assertEqual(body, ("Speaker M1 is Example? " + row["why"])[:300] + "…")

    def test_proposal_fields_refuse_hidden_text_before_storage(self):
        with mock.patch.object(group_context.web_chat, "_inst_lock") as group_lock, \
                mock.patch.object(meeting_proposals, "_root") as meeting_store, \
                mock.patch.object(voices.core, "config_lock") as voice_lock:
            for operation in (lambda: group_context.propose("example", None, "question", MARKUP + HIDDEN),
                              lambda: meeting_proposals.create("example", {}, "M1", "Example" + HIDDEN, "Reason"),
                              lambda: meeting_proposals.create("example", {}, "M1", "Example", MARKUP + HIDDEN),
                              lambda: voices.propose("example", "en", "voice", MARKUP + HIDDEN)):
                with self.assertRaisesRegex((ValueError, meetings.Invalid), r"U\+202E"):
                    operation()
        group_lock.assert_not_called()
        meeting_store.assert_not_called()
        voice_lock.assert_not_called()

    def test_telegram_closes_only_a_matching_fence_and_reopens_a_split(self):
        for fence, shorter, other in (("````", "```", "~~~~~"), ("~~~~~~", "~~~~", "```````")):
            body = "\n".join([shorter, other, fence + "js", MARKUP, "another line"])
            md = f"{fence}diff\n{body}\n{fence + fence[0]}\nDone"
            self.assertEqual(self.blocks(telegram.to_html(md)), [body])
            parts = telegram.split_markdown(md, 100)
            self.assertGreater(len(parts), 1)
            self.assertIn(f"{fence}diff\n", parts[1])
            self.assertEqual("\n".join(block for part in parts for block in self.blocks(telegram.to_html(part))), body)
        self.assertEqual(telegram.to_html(r"`\[x\]`"), r"<code>\[x\]</code>")
        # Bug (2027-01-01): a blank line between two long ones became an empty message of its own.
        parts = telegram.split_markdown(action_ticket.block("a" * 3000 + "\n\n" + "b" * 3000))
        self.assertEqual([p.replace("literal", "").strip("`\n")[:1] for p in parts], ["a", "b", "I"])

    def test_browser_text_is_shown_as_it_is_typed(self):
        facts = {"url": "https://example.org/form", "label": "Note", "title": "pay\x7f100"}
        text = browser_act.card_text(facts, "type", {"text": 'say "hi"\nDestination: here'})
        page, typed = self.blocks(web_md.render(text))
        self.assertIn('Page: "pay\\u007f100"', page)
        self.assertEqual(typed, 'say "hi"\nDestination: here')

    def test_windows_line_ends_are_line_ends(self):
        self.assertEqual(broker.Broker._draft_text("Hello\r\nWorld"), "Hello\nWorld")
        with self.assertRaisesRegex(ValueError, r"U\+000D"):
            broker.Broker._draft_text("Hello\rWorld")

    def test_points_read_code_spans_as_the_page_does(self):
        self.assertIsNone(web_md.points(r"List: \` then `a · b · c`"))
        self.assertEqual(web_md.points("List: a · b · c"), ("List:", ["a", "b", "c"]))


class DraftNotificationTest(unittest.TestCase):
    def test_push_and_waiting_keep_browser_and_chat_rows_without_choices(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "SUP_DIR", Path(tmp)), \
                mock.patch.object(web_alerts, "_cid_of_message", return_value="from"), \
                mock.patch.object(waiting, "_question_chat", return_value="from"), \
                mock.patch.object(waiting, "_superseded", return_value=False):
            for app in ("browser", "gchat"):
                draft = outbox.new("example", app, conversation="example", label="Example", text="Draft value",
                                   act={"tab": "tab", "digest": "digest"})
                row = {"file": f"{app}.md", "from": "example", "kind": "question", "ts": "",
                       "choices": {"options": [{"label": "Approve"}]}, "text": draft["text"],
                       "topic": f"draft {draft['id']}"}
                for recorded in (False, True):
                    with self.subTest(app=app, recorded=recorded), \
                            mock.patch.object(waiting, "_open_questions", return_value=[row]):
                        event = web_alerts.event(row)
                        self.assertEqual(event["_receipt"], {"file": row["file"]})
                        self.assertNotIn("question", event)
                        item, = waiting._questions(["example"], [row])
                        self.assertEqual(item["file"], row["file"])
                        self.assertIsNone(item["choices"])
                    if not recorded:
                        outbox.update("example", draft["id"], card=row["file"])

    def test_push_marks_where_the_first_line_was_cut(self):
        row = {"file": "note.md", "from": "example", "kind": "note", "text": "a" * 161}
        with mock.patch.object(web_alerts, "_cid_of_message", return_value="from"):
            self.assertEqual(web_alerts.event(row)["body"], "a" * 160 + "…")
