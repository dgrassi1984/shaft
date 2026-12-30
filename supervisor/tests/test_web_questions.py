"""Choice cards in both web feeds and native form posts through the answer route."""
import re
import unittest
import urllib.parse
from html import escape, unescape
from html.parser import HTMLParser
from unittest import mock

from supervisor import app_api, core, gchat, google, outbox, questions, web, web_pages, web_views
from supervisor.tests import test_app_api as fixtures


class Fields(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.values = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "hidden":
            self.values[attrs["name"]] = attrs.get("value", "")


class QuestionCardTest(unittest.TestCase):
    def item(self, **extra):
        return {"key": "sq", "type": "sent", "file": 'q"<.md', "ts": "2026-11-03T14:02:00",
                "kind": "question", "read": False, "text": "When?", "attachments": [], "rating": None,
                "choices": {"options": [{"label": '<img src=x onerror="alert(1)">', "detail": "<soon>"},
                                         {"label": "Later", "detail": None}], "multiple": False},
                "answer": None, "open": True, **extra}

    def render(self, item, cid='web-"<id>'):
        return str(web_views.feed_html({"instance": "wisp", "chat": {"id": cid}, "archived": False,
                                       "earlier": 0, "items": [item], "reply": None,
                                       "queued": [], "pending_feedback": [], "pending_edits": []}))

    def test_single_and_multiple_markup_and_escaping(self):
        item = self.item()
        html = self.render(item)
        self.assertEqual(html.count('type="radio"'), 2)
        self.assertIn('name="picked" value="0"', html)
        self.assertIn('class="dim question-detail">&lt;soon&gt;</span>', html)
        self.assertIn('<label for="other-q&quot;&lt;.md">Other…</label>', html)
        self.assertRegex(
            html,
            r'<input id="other-q&quot;&lt;.md" type="text" name="other" maxlength="2000">'
            r'<button type="button" class="dictate iconbtn" hidden aria-pressed="false" '
            r'title="Dictate" aria-label="Dictate"><svg[^>]*aria-hidden="true"[^>]*>.*?</svg></button>',
        )
        self.assertIn('method="post" action="/chat/wisp/answer"', html)
        self.assertIn('data-post="/chat/wisp/answer" data-answer="1"', html)
        self.assertIn('<button type="submit">Send</button>', html)
        self.assertNotIn('<img src=x', html)
        self.assertIn('&lt;img src=x onerror=&quot;alert(1)&quot;&gt;', html)
        self.assertIn('value="q&quot;&lt;.md"', html)
        self.assertIn('value="web-&quot;&lt;id&gt;"', html)
        fields = Fields(html).values
        self.assertEqual(fields["file"], item["file"])
        self.assertEqual(fields["cid"], 'web-"<id>')
        self.assertEqual(fields["mid"], "", "the page's JS sets the id at Send: the same HTML at every poll")
        self.assertEqual(self.render(item), html)
        item["choices"]["multiple"] = True
        html = self.render(item)
        self.assertEqual(html.count('type="checkbox"'), 2)
        self.assertNotIn('type="radio"', html)
        self.assertIn('name="picked[]" value="1"', html)

    def test_answered_card_escapes_labels_and_other(self):
        html = self.render(self.item(answer={"picked": [0, 1], "other": "<tomorrow>"}, open=False))
        self.assertIn('You answered: &lt;img src=x onerror=&quot;alert(1)&quot;&gt;; Later; Other: &lt;tomorrow&gt;', html)
        self.assertNotIn('data-answer="1"', html)
        self.assertNotIn('<img src=x', html)
        other_only = self.render(self.item(answer={"picked": [], "other": "Tomorrow"}, open=False))
        self.assertIn("You answered: Other: Tomorrow", other_only)

    def test_draft_textarea_and_edited_answer_escape_text(self):
        draft = {"app": "gchat", "label": "Room", "text": "</textarea><script>x</script>\nNext",
                 "signature": "[Sent by <Example>]", "max": 4000}
        html = self.render(self.item(draft=draft))
        self.assertIn('<label for="draft-q&quot;&lt;.md">Message to send</label>', html)
        self.assertIn('[Sent by &lt;Example&gt;]', html)
        self.assertIn('name="text" maxlength="4000" rows="5">&lt;/textarea&gt;&lt;script&gt;x&lt;/script&gt;\nNext', html)
        self.assertLess(html.index("draft-signature"), html.index('name="text"'))
        self.assertLess(html.index('name="text"'), html.index("<fieldset>"))
        self.assertNotIn("<script>x</script>", html)
        answered = self.render(self.item(answer={"picked": [0], "text": draft["text"]}, open=False))
        self.assertIn("You edited it before sending:", answered)
        self.assertIn('&lt;/textarea&gt;&lt;script&gt;x&lt;/script&gt;\nNext', answered)
        self.assertNotIn('name="text"', answered)

    def test_closed_and_plain_questions_have_no_form(self):
        html = self.render(self.item(open=False))
        self.assertIn("No longer waiting for an answer.", html)
        self.assertNotIn('data-answer="1"', html)
        html = self.render(self.item(choices=None))
        self.assertNotIn("No longer waiting", html)
        self.assertNotIn('data-answer="1"', html)

    def mail_draft(self, **extra):
        return {"state": "pending", "account": "work", "from": 'Operator <op"a@example.com>',
                "to": 'Anna <a@example.com>, "O\'Neil" <o@example.com>', "cc": "<cc@example.com>",
                "bcc": 'b"c@example.com', "subject": 'Re: <script>alert(1)</script>',
                "text": "</textarea><script>x</script>\nLine 2", "formatted": True,
                "attachments": [{"name": "<a&b>.pdf", "size": 1536}, {"name": "note.txt", "size": 512}],
                "version": 'v"1<2>', "max": 50000,
                "url": 'https://mail.google.com/mail/?authuser=op%40example.com&x="1"#drafts?compose=v1',
                "sent": None, "how": None, **extra}

    def test_mail_draft_pending_markup_and_escaping(self):
        unsafe = '''"</textarea><script>x</script>' '''
        long_list = ", ".join(f"person-{i}@example.com" for i in range(60))
        md = self.mail_draft(to=long_list + unsafe, cc=long_list + unsafe, bcc=long_list + unsafe,
                             subject=unsafe, text=unsafe + "\nLine 2")
        item = self.item(mail_draft=md)
        html = self.render(item)
        fields = Fields(html).values
        self.assertEqual(fields["mail_version"], 'v"1<2>')
        for suffix, name, label in (
            ("to", "mail_to", "To"), ("cc", "mail_cc", "Cc"), ("bcc", "mail_bcc", "Bcc"),
            ("subject", "mail_subject", "Subject"),
        ):
            self.assertIn(f'<label for="mail-{suffix}-q&quot;&lt;.md">{label}</label>', html)
            opening = f'<textarea class="mail-header" id="mail-{suffix}-q&quot;&lt;.md" name="{name}" rows="1">\n'
            field = html.split(opening)[1].split("</textarea>")[0]
            self.assertEqual(field, escape(md[suffix]))
            self.assertEqual(unescape(field), md[suffix])
        self.assertIn('<label for="mail-text-q&quot;&lt;.md">Body</label>', html)
        self.assertIn('<textarea id="mail-text-q&quot;&lt;.md" name="mail_text" maxlength="50000"', html)
        self.assertIn(f'>\n{escape(md["text"])}</textarea>', html)
        self.assertIn('<p class="dim"><small>Don\'t send saves any changes you make here in Gmail\'s Drafts. '
                      'wisp is told what you changed, Bcc included, whether you send or not.</small></p>', html)
        self.assertIn('From Operator &lt;op&quot;a@example.com&gt;', html)
        self.assertIn('&lt;a&amp;b&gt;.pdf <span class="dim">(1.5 KB)</span>', html)
        self.assertIn('note.txt <span class="dim">(512 B)</span>', html)
        self.assertIn('href="https://mail.google.com/mail/?authuser=op%40example.com&amp;x=&quot;1&quot;#drafts?compose=v1"'
                      ' target="_blank" rel="noopener">Open in Gmail</a>', html)
        self.assertNotIn("<script>", html)
        self.assertEqual(self.render(item), html)

        plain = self.render(self.item(mail_draft=self.mail_draft(formatted=False, url=None, attachments=[])))
        self.assertNotIn("formatting made in Gmail", plain)
        self.assertNotIn("Open in Gmail", plain)
        self.assertNotIn("Attachments", plain)

    def test_mail_formatting_warning_applies_when_saving_edits(self):
        html = self.render(self.item(mail_draft=self.mail_draft(formatted=True)))
        self.assertIn("This email has formatting made in Gmail. Changing its text here replaces that formatting "
                      "with plain text.", html)

    def test_mail_draft_settled_states(self):
        sent_card = self.render(self.item(
            open=False, answer={"picked": [0], "other": None},
            mail_draft=self.mail_draft(state="sent", how="card", sent="2026-11-03T14:05:00", url=None)))
        self.assertIn("Sent 14:05", sent_card)
        self.assertNotIn("Sent from Gmail", sent_card)
        self.assertIn('To: Anna &lt;a@example.com&gt;, &quot;O&#x27;Neil&quot; &lt;o@example.com&gt;', sent_card)
        self.assertIn("Subject: Re: &lt;script&gt;alert(1)&lt;/script&gt;", sent_card)
        self.assertIn("&lt;/textarea&gt;&lt;script&gt;x&lt;/script&gt;\nLine 2", sent_card)
        self.assertNotIn('data-answer="1"', sent_card)
        self.assertNotIn("No longer waiting for an answer.", sent_card)
        self.assertNotIn("<script>", sent_card)

        sent_gmail = self.render(self.item(
            open=False, answer=None,
            mail_draft=self.mail_draft(state="sent", how="gmail", sent="2026-11-03T14:09:00", url=None)))
        self.assertIn("Sent from Gmail 14:09", sent_gmail)
        self.assertIn("Subject: Re: &lt;script&gt;alert(1)&lt;/script&gt;", sent_gmail)
        self.assertIn("&lt;/textarea&gt;&lt;script&gt;x&lt;/script&gt;\nLine 2", sent_gmail)
        self.assertNotIn('data-answer="1"', sent_gmail)

        for state, expected, answer in (
            ("gone", "No longer in Gmail&#x27;s Drafts.", None),
            ("replaced", "Replaced by a newer draft.", None),
            ("discarded", "Not sent: it is in Gmail&#x27;s Drafts.", {"picked": [1], "other": None}),
        ):
            with self.subTest(state=state):
                html = self.render(self.item(open=False, answer=answer, mail_draft=self.mail_draft(state=state)))
                self.assertIn(expected, html)
                self.assertNotIn('data-answer="1"', html)
                self.assertNotIn("No longer waiting for an answer.", html)

        other_only = self.render(self.item(
            open=False, answer={"picked": [], "other": "Ask about Friday"},
            mail_draft=self.mail_draft(state="pending")))
        self.assertIn("You answered: Other: Ask about Friday", other_only)
        self.assertNotIn('data-answer="1"', other_only)


class QuestionRoutesTest(fixtures.AppTest):
    choice_question = fixtures.ChoiceAnswerTest.choice_question

    def setUp(self):
        super().setUp()
        self.cookie = self.paired()
        patch = mock.patch.object(web, "_docs_panel", return_value=("", web_pages.Html("")))
        patch.start()
        self.addCleanup(patch.stop)

    def html(self, path):
        response = self.req(path, cookie=self.cookie)
        self.assertEqual(response.status, 200, response.body)
        return response.body.decode()

    def card(self, html):
        return re.search(r'<form class="question-card".*?</form>', html, re.S)[0]

    def post(self, fields, headers=None):
        return self.req("/chat/wisp/answer", "POST", cookie=self.cookie,
                        body=urllib.parse.urlencode(fields, doseq=True).encode(),
                        headers={"content-type": "application/x-www-form-urlencoded",
                                 "sec-fetch-site": "same-origin", **(headers or {})})

    def test_thread_and_from_pages_and_fragments_render_cards(self):
        chat = self.chat([])
        self.choice_question(file="thread.md", thread=chat["id"])
        self.choice_question(file="from.md", talk=None)
        for suffix, cid, file in ((f'?id={chat["id"]}', chat["id"], "thread.md"), ("", "from", "from.md")):
            for prefix in ("/i/wisp/chat", "/fragment/chat/wisp"):
                with self.subTest(path=prefix + suffix):
                    fields = Fields(self.card(self.html(prefix + suffix))).values
                    self.assertEqual((fields["cid"], fields["file"]), (cid, file))
                    self.assertNotIn("csrf", fields, "the token goes as the header, as every fetch sends it")

    def test_native_form_post_stores_answer_and_second_mid_conflicts(self):
        self.choice_question(talk=None, multiple=True)
        fields = Fields(self.card(self.html("/i/wisp/chat"))).values
        fields.update({"picked[]": [0, 1], "other": "After lunch"})
        fields["mid"] = "web-answer-1"                  # what the page's JS sets at Send
        token = {"x-csrf-token": self.csrf(self.cookie)}
        response = self.post(fields, token)
        self.assertEqual(response.status, 200, response.body)
        saved = questions.answers()["choice.md"]["answer"]
        self.assertEqual((saved["picked"], saved["other"]), ([0, 1], "After lunch"))
        self.assertIn("You answered: Now; Later; Other: After lunch", self.html("/fragment/chat/wisp"))
        self.assertEqual(self.post(fields, token).status, 200)  # lost response: the same mid is safe to retry
        response = self.post({**fields, "mid": "another-answer"}, token)
        self.assertEqual(response.status, 409, response.body)
        self.assertIn(b"already answered", response.body)
        self.assertEqual(questions.answers()["choice.md"]["answer"], saved)

    def test_crlf_form_post_of_unchanged_draft_is_not_edited(self):
        self.choice_question(talk=None)
        core.set_gchat_grants("wisp", [{"account": "work", "send": True}])
        draft = outbox.new("wisp", "gchat", conversation="work/room", label="Room",
                           text="First\nSecond", account="work", space="room")
        outbox.update("wisp", draft["id"], card="choice.md")
        fields = Fields(self.card(self.html("/i/wisp/chat"))).values
        fields.update(picked="0", mid="web-answer-1", text="First\r\nSecond")
        with mock.patch.object(core, "secrets_env", return_value={}), \
                mock.patch.object(google.Account, "require", lambda acct, scope: acct), \
                mock.patch.object(gchat, "send", return_value={"text": "First\nSecond"}) as send:
            response = self.post(fields, {"x-csrf-token": self.csrf(self.cookie)})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(send.call_args.args[2], "First\nSecond")
        self.assertNotIn("text", questions.answers()["choice.md"]["answer"])
        self.assertNotIn("You edited it before sending:", self.html("/fragment/chat/wisp"))

    def test_native_form_keeps_csrf_and_origin_checks(self):
        self.choice_question(talk=None)
        fields = Fields(self.card(self.html("/i/wisp/chat"))).values
        fields.update(picked="0", mid="web-answer-1")
        self.assertEqual(self.post(fields).status, 403)
        self.assertEqual(self.post(fields, {"x-csrf-token": "wrong"}).status, 403)
        self.assertEqual(self.post(fields, {"sec-fetch-site": "cross-site"}).status, 403)
        self.assertNotIn("choice.md", questions.answers())
        self.assertEqual(self.post(fields, {"x-csrf-token": self.csrf(self.cookie)}).status, 200)

    def test_mail_draft_post_builds_mail_for_send_and_dont_send(self):
        token = {"x-csrf-token": self.csrf(self.cookie)}
        base = {"cid": "from", "file": "choice.md", "mid": "web-mail-1",
                "mail_version": "v1", "mail_to": "a@example.com", "mail_cc": "c@example.com",
                "mail_bcc": "", "mail_subject": "Hello", "mail_text": "Line 1\r\nLine 2"}
        expected = {"version": "v1", "to": "a@example.com", "cc": "c@example.com",
                    "bcc": "", "subject": "Hello", "text": "Line 1\r\nLine 2"}
        with mock.patch.object(app_api, "_answer_question", return_value={"said": "Sent."}) as answer_q:
            r = self.post({**base, "picked": "0"}, token)
            self.assertEqual(r.status, 200, r.body)
            data = answer_q.call_args.args[2]
            self.assertEqual(data["picked"], [0])
            self.assertEqual(data["mail"], expected)

            answer_q.reset_mock()
            r = self.post({**base, "picked": "1"}, token)
            self.assertEqual(r.status, 200, r.body)
            data = answer_q.call_args.args[2]
            self.assertEqual(data["picked"], [1])
            self.assertEqual(data["mail"], expected)

            answer_q.reset_mock()
            r = self.post({**base, "picked": "", "other": "Wait"}, token)
            self.assertEqual(r.status, 200, r.body)
            data = answer_q.call_args.args[2]
            self.assertEqual(data["picked"], [])
            self.assertNotIn("mail", data)

            answer_q.reset_mock()
            r = self.post({"cid": "from", "file": "choice.md", "mid": "web-mail-2", "picked": "0"}, token)
            self.assertEqual(r.status, 200, r.body)
            self.assertNotIn("mail", answer_q.call_args.args[2])
