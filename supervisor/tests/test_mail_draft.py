"""Draft-only Gmail writes through the real broker and Google transport."""
import base64
import json
import threading
import urllib.parse
from email import policy
from email.parser import BytesParser
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

from supervisor import actions, broker, core, google, mail
from supervisor.tests import test_mail as read
from supervisor.tests.gmail_drafts import full_message


class DraftGmail(read.FakeGmail):
    def __init__(self):
        super().__init__()
        self.urls, self.uploads, self.drafts = [], [], {}
        self.upload_accounts, self.modified, self.writes, self.refuse_modify = [], [], [], False
        self.read_backs, self.on_read_back = [], None
        self.awaiting_read_back = set()
        self.draft_list_calls = []
        self.draft_page_size = 50

    def __call__(self, req, timeout=0):
        self.urls.append(req.full_url)
        assert '/send' not in req.full_url, req.full_url
        if req.full_url == google.TOKEN_URL:
            super().__call__(req, timeout)
            form = dict(urllib.parse.parse_qsl(req.data.decode()))
            return self._answer({'access_token': 'at-' + form['refresh_token'], 'expires_in': 3600})
        path = urllib.parse.urlsplit(req.full_url).path
        if req.get_method() != 'GET':
            self.writes.append(path)
        if req.get_method() == 'POST' and path.endswith('/modify'):
            # the one label write: a message of a draft, never a thread, a batch or a trash
            mid = path.removeprefix('/gmail/v1/users/me/messages/').removesuffix('/modify')
            assert mid in {d['message']['id'] for d in self.drafts.values()}, path
            body = json.loads(req.data)
            assert set(body) == {'addLabelIds', 'removeLabelIds'}, body
            if self.refuse_modify:
                raise self._error(req.full_url, 400, {'error': {'code': 400, 'message': 'Invalid label'}})
            self.modified.append((mid, body['addLabelIds'], body['removeLabelIds']))
            msg = next(d['message'] for d in self.drafts.values() if d['message']['id'] == mid)
            msg['labelIds'] = sorted((set(msg.get('labelIds', [])) | set(body['addLabelIds']))
                                     - set(body['removeLabelIds']))
            return self._answer({'id': mid})
        if '/drafts' not in path:
            return super().__call__(req, timeout)
        if req.get_method() == 'GET':
            if path.endswith('/drafts'):
                params = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query, keep_blank_values=True)
                self.draft_list_calls.append(params)
                start = int(params.get('pageToken', ['0'])[0])
                size = min(self.draft_page_size, int(params['maxResults'][0]))
                ids = sorted(self.drafts, key=lambda d: int(self.drafts[d]["message"]["internalDate"]), reverse=True)
                end = start + size
                return self._answer({'drafts': [{'id': did} for did in ids[start:end]],
                                     **({'nextPageToken': str(end)} if end < len(ids) else {})})
            did = path.rsplit('/', 1)[1]
            form = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)['format'][0]
            if did in self.awaiting_read_back and form == 'raw':
                self.awaiting_read_back.remove(did)
                self.read_backs.append(did)
                if self.on_read_back:
                    self.on_read_back(did)
            if did not in self.drafts:
                raise self._error(req.full_url, 404, {})
            message = self.drafts[did]["message"]
            return self._answer({"id": did, "message": full_message(message) if form == "full" else message})
        assert req.get_method() in ('POST', 'PUT')
        assert path.startswith('/upload/gmail/v1/users/me/drafts')
        assert urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query) == {'uploadType': ['multipart']}
        parsed = BytesParser(policy=policy.default).parsebytes(
            ('Content-Type: ' + req.get_header('Content-type') + '\r\n\r\n').encode() + req.data)
        metadata, content = list(parsed.iter_parts())
        message = content.get_payload()[0]
        self.upload_accounts.append(req.get_header('Authorization'))
        self.uploads.append((req.get_method(), json.loads(metadata.get_payload(decode=True)), message))
        did = path.rsplit('/', 1)[1] if req.get_method() == 'PUT' else f'd{len(self.uploads)}'
        answer = {'id': did, 'message': {'id': f'm{len(self.uploads)}'}}
        self.awaiting_read_back.add(did)
        self.drafts[did] = {'id': did, 'message': {**answer['message'],
                            'threadId': self.uploads[-1][1]['message'].get('threadId', 'new-thread'),
                            'labelIds': ['DRAFT'], 'internalDate': read.ms(10),
                            'raw': base64.urlsafe_b64encode(message.as_bytes()).decode()}}
        return self._answer(answer)


class DraftTest(read.MailCase):
    def fake_gmail(self):
        self.gmail = DraftGmail()
        return self.gmail

    def setUp(self):
        super().setUp()
        for alias in ('work', 'home'):
            google._save_account(alias, {'address': f'operator@{alias}.example', 'client': 'work',
                                        'refresh_token': 'rt-' + alias,
                                        'scope': ' '.join((google.GMAIL, google.GMAIL_COMPOSE, google.GMAIL_MODIFY))})
        self.grants = [{'account': a, 'label': 'AssistantAccess', 'draft': True} for a in ('work', 'home')]
        core.set_mail_grants('wisp', self.grants)
        self.gmail.threads['aaa111'][-1]['payload']['headers'] += [
            {'name': 'Reply-To', 'value': 'reply@example.com'}, {'name': 'Message-ID', 'value': '<last@example.com>'},
            {'name': 'References', 'value': '<first@example.com>'}]
        self.update = {'to': ['reader@example.com'], 'subject': 'PRIVATE SUBJECT', 'body': 'PRIVATE BODY'}
        self.args = {'account': 'work', 'to': ['reader@example.com'], 'subject': 'PRIVATE SUBJECT',
                     'body': 'PRIVATE BODY'}

    def tearDown(self):
        # Every test, including refusals and replay, checks every URL observed by the transport.
        self.assertTrue(all('/send' not in u for u in self.gmail.urls), self.gmail.urls)
        # ... and every write is a draft upload or a label change on a draft's message (DraftGmail checks which).
        for path in self.gmail.writes:
            self.assertTrue(path.startswith('/upload/gmail/v1/users/me/drafts')
                            or (path.startswith('/gmail/v1/users/me/messages/') and path.endswith('/modify'))
                            or path == urllib.parse.urlsplit(google.TOKEN_URL).path, path)
        super().tearDown()

    def draft(self, b=None, **args):
        return self.ok(b or self.broker(), 'mail_draft', args or self.args)

    def test_read_back_matches_create_and_update(self):
        self.assertIn('Read back from Gmail: it matches what you wrote.', self.draft())
        self.assertIn('Read back from Gmail: it matches what you wrote.', self.ok(
            self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', **self.update}))
        self.assertEqual(self.gmail.read_backs, ['d1', 'd1'])
        self.assertEqual([u[0] for u in self.gmail.uploads], ['POST', 'PUT'])

    def test_read_back_differences(self):
        (self.root / 'file.txt').write_text('attachment')
        for part, changes in [('text', {'text': 'one charactEr\n> quote'}),
                              ('text', {'text': 'one character\n> quote\n> quote'}),
                              ('to', {'to': ['other@example.com']}),
                              ('attachments', None), ('thread', {})]:
            with self.subTest(part=part, changes=changes):
                def change(did):
                    msg = self.gmail.drafts[did]['message']
                    raw = base64.urlsafe_b64decode(msg['raw'])
                    if part == 'thread':
                        msg['threadId'] = 'wrong-thread'
                    elif part == 'attachments':
                        parsed = BytesParser(policy=policy.default).parsebytes(raw)
                        parsed.set_payload([list(parsed.iter_parts())[0]])
                        msg['raw'] = base64.urlsafe_b64encode(parsed.as_bytes()).decode()
                    else:
                        if 'to' in changes:
                            changes['to'] = mail.parse_addresses(changes['to'][0])
                        msg['raw'] = base64.urlsafe_b64encode(mail.edit_draft(raw, changes)).decode()
                self.gmail.on_read_back = change
                before = len(self.gmail.uploads)
                out = self.draft(reply_to='work/aaa111', body='one character\n> quote', attachments=['file.txt'])
                self.assertIn(f'Read back from Gmail: it differs in {part}.', out)
                self.assertIn('Nothing was written again.', out)
                self.assertEqual(len(self.gmail.uploads), before + 1)
                self.assertEqual(len(self.gmail.read_backs), before + 1)

    def test_read_back_unavailable_changed_or_gone_keeps_write_handle(self):
        def unavailable(did):
            raise RuntimeError('PRIVATE SECRET')

        def changed(did):
            self.gmail.drafts[did]['message']['id'] = 'operator-edit'

        for hook, expected in [(unavailable, 'not verified (RuntimeError)'), (changed, 'changed meanwhile'),
                               (self.gmail.drafts.pop, 'the draft is not there')]:
            with self.subTest(expected=expected):
                self.gmail.on_read_back = hook
                before = len(self.gmail.uploads)
                out = self.draft()
                did, mid = f'd{before + 1}', f'm{before + 1}'
                self.assertIn(expected, out)
                self.assertNotIn('PRIVATE SECRET', out)
                self.assertIn(f'Handle: work/draft/{did}', out)
                rows = json.loads((self.sup / 'mail-drafts/wisp.json').read_text())
                self.assertEqual(rows[did]['message_id'], mid)
                self.assertEqual(len(self.gmail.uploads), before + 1)
                self.assertEqual(len(self.gmail.read_backs), before + 1)
                if hook == changed:
                    self.assertIn('operator changed or wrote this draft', self.refused(self.broker(), 'mail_draft_update',
                                                            {'id': f'work/draft/{did}', **self.update}))
                    self.assertEqual(len(self.gmail.uploads), before + 1)

    def test_an_update_read_back_as_the_version_before_is_not_called_an_operator_edit(self):
        self.draft()
        self.gmail.on_read_back = lambda did: self.gmail.drafts[did]['message'].update(id='m1')
        out = self.ok(self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', **self.update})
        self.assertIn('it was not verified', out)
        self.assertNotIn("the operator's now", out)

    def test_read_back_differences_on_update_and_recipient_normalisation(self):
        self.draft()

        def changed(did):
            msg = self.gmail.drafts[did]['message']
            raw = base64.urlsafe_b64decode(msg['raw'])
            changes = {'to': mail.parse_addresses('Reader <READER@example.com>'), 'text': 'Changed'}
            msg['raw'] = base64.urlsafe_b64encode(mail.edit_draft(raw, changes)).decode()
        self.gmail.on_read_back = changed
        out = self.ok(self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', **self.update})
        self.assertIn('it differs in text.', out)
        self.assertEqual(self.gmail.read_backs, ['d1', 'd1'])
        self.assertEqual([u[0] for u in self.gmail.uploads], ['POST', 'PUT'])

    def test_gone_read_back_does_not_try_to_label_a_missing_message(self):
        self.gmail.on_read_back = self.gmail.drafts.pop
        out = self.draft(**self.args, labels=['AssistantAccess'])
        self.assertIn('the draft is not there', out)
        self.assertIn('Labels: not set', out)
        self.assertEqual(len(self.gmail.uploads), 1)
        self.assertEqual(self.gmail.read_backs, ['d1'])
        self.assertEqual(self.gmail.modified, [])

    def test_in_thread_reply(self):
        out = self.draft(reply_to='work/aaa111', body='reply')
        method, metadata, msg = self.gmail.uploads[-1]
        self.assertEqual((method, metadata), ('POST', {'message': {'threadId': 'aaa111'}}))
        self.assertEqual(str(msg['To']), 'reply@example.com')
        self.assertEqual(str(msg['Subject']), 'Re: Project notes')
        self.assertEqual(str(msg['In-Reply-To']), '<last@example.com>')
        self.assertEqual(str(msg['References']), '<first@example.com> <last@example.com>')
        self.assertIn('in thread work/aaa111', out)
        self.assertIn('work/draft/d1', out)
        # bug guard: /mail/u/<address>/ links answered Gmail's 404; authuser= opens the draft
        self.assertIn('https://mail.google.com/mail/?authuser=operator%40work.example#drafts?compose=m1', out)
        self.assertNotIn('/mail/u/', out)

    def test_cross_account_and_overrides(self):
        core.set_mail_grants('wisp', [{**self.grants[0], 'draft': False}, self.grants[1]])
        out = self.draft(account='home', reply_to='work/aaa111', body='reply', to=['other@example.com'],
                         cc=['copy@example.com'], subject='Explicit')
        _, metadata, msg = self.gmail.uploads[-1]
        self.assertEqual(metadata, {'message': {}})
        self.assertEqual(str(msg['From']), 'operator@home.example')
        self.assertEqual(self.gmail.upload_accounts[-1], 'Bearer at-rt-home')
        self.assertEqual(str(msg['To']), 'other@example.com')
        self.assertEqual(str(msg['Cc']), 'copy@example.com')
        self.assertEqual(str(msg['Subject']), 'Explicit')
        self.assertEqual(str(msg['In-Reply-To']), '<last@example.com>')
        self.assertIn("in home's Drafts with reply headers to work/aaa111", out)

    def test_operator_followup_uses_its_to_cc(self):
        headers = self.gmail.threads['aaa111'][-1]['payload']['headers']
        for h in headers:
            if h['name'] == 'From':
                h['value'] = 'operator@home.example'
            if h['name'] == 'To':
                h['value'] = 'guest@example.com'
        headers.append({'name': 'Cc', 'value': 'copy@example.com'})
        self.draft(reply_to='work/aaa111', body='again')
        msg = self.gmail.uploads[-1][2]
        self.assertEqual(str(msg['To']), 'guest@example.com')
        self.assertEqual(str(msg['Cc']), 'copy@example.com')

    def test_grants_and_visibility(self):
        b = self.broker()
        core.set_mail_grants('wisp', [{**self.grants[0], 'draft': False}, self.grants[1]])
        err = self.refused(b, 'mail_draft', self.args)
        self.assertIn("allowed: home", err)
        self.assertIn('not visible', self.refused(b, 'mail_draft', {'reply_to': 'home/bbb222', 'body': 'x'}))
        core.set_mail_grants('wisp', [self.grants[0], {'account': 'work', 'label': 'Other'}])
        self.gmail.threads['bbb222'][0]['labelIds'] = [read.OTHER]
        self.assertIn('no label granted for drafts', self.refused(b, 'mail_draft',
                                                               {'reply_to': 'work/bbb222', 'body': 'x'}))
        self.assertEqual(self.gmail.uploads, [])

    def test_attachments_paths_and_total(self):
        b = self.broker()
        (self.root / 'safe.txt').write_text('file')
        (self.root / 'link.txt').symlink_to(self.root / 'safe.txt')
        (self.root / 'linked').symlink_to(self.root / 'notes', target_is_directory=True)
        for path, error in [('secrets/private.txt', 'reserved'), ('logs/log.txt', 'reserved'),
                            ('link.txt', 'link'), ('linked/file', 'link')]:
            self.assertIn(error, self.refused(b, 'mail_draft', {**self.args, 'attachments': [path]}))
        with mock.patch.object(mail, 'FILE_MAX', 7):
            self.assertIn('25 MB', self.refused(b, 'mail_draft', {**self.args, 'attachments': ['safe.txt', 'safe.txt']}))
        for folder in ('mail', 'gdrive'):
            (self.root / folder).mkdir()
            (self.root / folder / 'file.txt').write_text('text')
        out = self.draft(attachments=['mail/file.txt', 'gdrive/file.txt'], **self.args)
        self.assertIn('4 bytes', out)
        parts = list(self.gmail.uploads[-1][2].iter_attachments())
        self.assertEqual([p.get_content_type() for p in parts], ['text/plain', 'text/plain'])
        self.assertEqual([p.get_payload(decode=True) for p in parts], [b'text', b'text'])

    def test_reply_to_a_sender_whose_encoded_name_holds_a_comma(self):
        # bug (Gemini review): the decoded name "Doe, Jane" split at its comma, and the default reply was refused
        headers = self.gmail.threads['aaa111'][-1]['payload']['headers']
        headers[:] = [h for h in headers if h['name'] != 'Reply-To']
        headers.append({'name': 'Reply-To', 'value': '=?utf-8?Q?Doe=2C_Jane?= <jane@example.com>'})
        self.draft(reply_to='work/aaa111', body='reply')
        to = self.gmail.uploads[-1][2]['To']
        self.assertEqual([(a.display_name, a.addr_spec) for a in to.addresses], [('Doe, Jane', 'jane@example.com')])

    def test_empty_recipient_entry_and_bad_argument_types_refused(self):
        # bug (Gemini review): getaddresses skipped "" silently, leaving a malformed To header
        for to in ([''], ['a@example.com', ''], ['  ']):
            self.assertIn('is not an email address', self.refused(self.broker(), 'mail_draft', {**self.args, 'to': to}))
        self.assertIn('must be text', self.refused(self.broker(), 'mail_draft', {**self.args, 'body': 123}))
        self.assertIn('must be text', self.refused(self.broker(), 'mail_draft_update', {'id': 123, 'body': 'x'}))
        self.assertEqual(self.gmail.uploads, [])

    def test_attachment_count_capped(self):
        # bug (Gemini review): only bytes were capped, so thousands of empty files built one huge message
        (self.root / 'empty.txt').write_text('')
        self.assertIn('at most 10', self.refused(self.broker(), 'mail_draft',
                                                 {**self.args, 'attachments': ['empty.txt'] * 11}))
        self.assertEqual(self.gmail.uploads, [])

    def test_new_message_without_account_is_an_input_error_not_a_refused_action(self):
        b = self.broker()
        with mock.patch.object(broker.Broker, '_action_denied') as denied:
            error = self.refused(b, 'mail_draft', {'to': ['a@example.com'], 'subject': 'S', 'body': 'x'})
        self.assertIn('needs account, to and subject', error)
        denied.assert_not_called()

    def test_header_injection_and_recipient_validation(self):
        for patch in ({'subject': 'hello\r\nBcc: intruder@example.com'}, {'to': ['a@example.com\nBcc: b@example.com']},
                      {'cc': ['missing-at']}, {'to': []}, {'bcc': ['bad\raddress@example.com']}):
            self.refused(self.broker(), 'mail_draft', {**self.args, **patch})
        self.assertFalse(self.gmail.uploads)

    def test_update_ownership_and_replacement(self):
        b = self.broker()
        self.draft(b)
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'replacement',
                                       'to': ['new@example.com'], 'subject': 'new'})
        method, metadata, msg = self.gmail.uploads[-1]
        self.assertEqual(method, 'PUT')
        self.assertEqual(str(msg['To']), 'new@example.com')
        self.assertEqual(str(msg['Subject']), 'new')
        self.assertEqual(msg.get_body().get_content().strip(), 'replacement')
        rows = json.loads((self.sup / 'mail-drafts/wisp.json').read_text())
        self.assertEqual(rows['d1']['message_id'], 'm2')
        self.assertIn('is not visible to you', self.refused(b, 'mail_draft_update', {'id': 'work/draft/no', 'body': 'x'}))
        self.gmail.drafts['d1']['message']['id'] = 'operator-edit'
        self.assertIn('operator changed or wrote this draft', self.refused(
            b, 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'x'}))
        del self.gmail.drafts['d1']
        self.assertIn('sent or deleted', self.refused(b, 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'x'}))
        self.assertEqual(json.loads((self.sup / 'mail-drafts/wisp.json').read_text()), {})
        self.assertEqual(len(self.gmail.uploads), 2)

    def test_update_preserves_omitted_fields(self):
        self.draft(reply_to='work/aaa111', body='first', to=['explicit@example.com'], cc=['copy@example.com'],
                   bcc=['blind@example.com'], subject='Explicit')
        self.ok(self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'second'})
        method, metadata, msg = self.gmail.uploads[-1]
        self.assertEqual((method, metadata), ('PUT', {'message': {'threadId': 'aaa111'}}))
        self.assertEqual(str(msg['To']), 'explicit@example.com')
        self.assertEqual(str(msg['Subject']), 'Explicit')
        self.assertEqual(str(msg['In-Reply-To']), '<last@example.com>')
        self.assertEqual(str(msg['Cc']), 'copy@example.com')
        self.assertEqual(str(msg['Bcc']), 'blind@example.com')
        self.assertEqual(list(msg.iter_attachments()), [])

    def test_update_of_new_message_can_omit_or_clear_recipients(self):
        self.draft()
        self.ok(self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'new'})
        self.assertEqual(str(self.gmail.uploads[-1][2]['Subject']), self.args['subject'])
        self.ok(self.broker(), 'mail_draft_update', {'id': 'work/draft/d1', 'to': []})
        self.assertIsNone(self.gmail.uploads[-1][2]['To'])

    def operator_draft(self, did="operator", labels=(), thread="new-thread", date=10):
        msg = EmailMessage(policy=policy.SMTP)
        msg["From"] = "operator@work.example"
        msg["To"] = "reader@example.com"
        msg["Cc"] = "old@example.com"
        msg["Bcc"] = "blind@example.com"
        msg["Subject"] = "Original"
        msg.set_content("The old price.\nSignature\nQuoted message")
        msg.add_alternative("<div>The <b>old price</b>.</div><div>Signature</div>"
                            "<blockquote>Quoted message</blockquote>", subtype="html")
        msg.add_attachment(b"one", maintype="application", subtype="octet-stream", filename="résumé.pdf")
        msg.add_attachment(b"two", maintype="text", subtype="plain", filename="other.txt")
        if thread == "aaa111":
            msg["In-Reply-To"] = "<last@example.com>"
            msg["References"] = "<first@example.com> <last@example.com>"
        self.gmail.drafts[did] = {"id": did, "message": {"id": "operator-version", "threadId": thread,
            "raw": read.b64(msg.as_bytes()), "labelIds": ["DRAFT", *labels], "internalDate": read.ms(date)}}
        return BytesParser(policy=policy.default).parsebytes(msg.as_bytes())

    def test_operator_html_draft_read_version_cc_and_edits_preserve_message(self):
        original = self.operator_draft(labels=[read.TAG, read.OTHER, "STARRED", "IMPORTANT"], thread="aaa111")
        b = self.broker()
        id = "work/draft/operator"
        page = self.ok(b, "mail_read", {"id": id, "message": 99})
        for item in ("operator-version", "Original", "Quoted message", "résumé.pdf", "work/aaa111", "Formatted: yes"):
            self.assertIn(item, page)
        with mock.patch.object(b, "_action_denied") as denied:
            self.assertIn("ValueError: the operator changed", self.refused(b, "mail_draft_update",
                                                                          {"id": id, "cc": []}))
        denied.assert_not_called()
        self.assertFalse(self.gmail.uploads)
        with mock.patch.object(b, "_check_orders", return_value=(None, "")) as judge:
            self.ok(b, "mail_draft_update", {"id": id, "cc": ["new@example.com"], "version": "operator-version"})
        self.assertIn("The operator wrote or edited this draft. The instance changes only: cc.", judge.call_args.args[0])
        first = self.gmail.uploads[-1][2]
        self.assertEqual(self.gmail.uploads[-1][1], {"message": {"threadId": "aaa111"}})
        self.assertEqual(str(first["Cc"]), "new@example.com")
        for field in ("From", "To", "Bcc", "Subject", "In-Reply-To", "References"):
            self.assertEqual(str(first[field]), str(original[field]))
        self.assertEqual(first.get_body(("html",)).get_payload(decode=True),
                         original.get_body(("html",)).get_payload(decode=True))
        self.assertEqual([(a.get_filename(), a.get_payload(decode=True)) for a in first.iter_attachments()],
                         [("résumé.pdf", b"one"), ("other.txt", b"two")])
        self.assertEqual(self.gmail.modified[-1], ("m1", sorted([read.TAG, read.OTHER, "STARRED", "IMPORTANT"]), []))
        self.ok(b, "mail_draft_update", {"id": id, "edits": [{"find": "old price", "replace": "new & price"}]})
        second = self.gmail.uploads[-1][2]
        self.assertIn("<b>new &amp; price</b>", second.get_body(("html",)).get_content())
        self.assertIn("Signature", second.get_body(("html",)).get_content())
        self.assertIn("<blockquote>Quoted message</blockquote>", second.get_body(("html",)).get_content())
        self.assertIn("new & price", second.get_body(("plain",)).get_content())
        self.assertEqual([(a.get_filename(), a.get_payload(decode=True)) for a in second.iter_attachments()],
                         [("résumé.pdf", b"one"), ("other.txt", b"two")])
        self.assertEqual(str(second["Cc"]), "new@example.com")
        for find, reason in (("The new", "tag boundary"), ("missing", "0 times")):
            self.assertIn(reason, self.refused(b, "mail_draft_update",
                                              {"id": id, "edits": [{"find": find, "replace": "x"}]}))
        self.assertEqual(len(self.gmail.uploads), 2)
        out = self.ok(b, "mail_draft_update", {"id": id, "body": "Plain"})
        self.assertIn("The formatting, links and images of the text were lost.", out)
        last = self.gmail.uploads[-1][2]
        self.assertIsNone(last.get_body(("html",)))
        self.assertEqual(last.get_body(("plain",)).get_content().strip(), "Plain")

    def test_html_edit_keeps_plain_only_links_and_whitespace(self):
        msg = self.operator_draft(labels=[read.TAG])
        plain = msg.get_body(("plain",))
        plain.set_content("The old\u00a0  price.\nLink <https://example.com/>\nSignature")
        self.gmail.drafts["operator"]["message"]["raw"] = read.b64(msg.as_bytes())
        self.ok(self.broker(), "mail_draft_update", {"id": "work/draft/operator", "version": "operator-version",
                "edits": [{"find": "old price", "replace": "new price"}]})
        text = self.gmail.uploads[-1][2].get_body(("plain",)).get_content()
        self.assertEqual(text.replace("\r\n", "\n").strip(),
                         "The new price.\nLink <https://example.com/>\nSignature")

    def test_attachment_number_strings_can_be_names(self):
        msg = EmailMessage()
        msg.set_content("body")
        for name in ("other", "1", "Case", "case", "99"):
            msg.add_attachment(b"x", maintype="application", subtype="octet-stream", filename=name)
        parts = mail.draft_attachment_parts(msg.as_bytes())
        self.assertEqual(mail.draft_attachment_index(parts, 1), 0)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            mail.draft_attachment_index(parts, "1")
        self.assertEqual(mail.draft_attachment_index(parts, "Case"), 2)
        self.assertEqual(mail.draft_attachment_index(parts, "99"), 4)
        self.assertEqual(mail.draft_attachment_index(parts, "2"), 1)

    def test_reply_defaults_are_frozen_after_judge(self):
        self.draft()
        b = self.broker()
        id = "work/draft/d1"
        def judge(content, *args):
            for h in self.gmail.threads["aaa111"][0]["payload"]["headers"]:
                if h["name"] == "Subject":
                    h["value"] = "Changed subject"
            for h in self.gmail.threads["aaa111"][-1]["payload"]["headers"]:
                if h["name"] == "Message-ID":
                    h["value"] = "<later@example.com>"
                if h["name"] == "References":
                    h["value"] = "<later-ref@example.com>"
            return None, ""
        with mock.patch.object(b, "_check_orders", side_effect=judge):
            self.ok(b, "mail_draft_update", {"id": id, "reply_to": "work/aaa111", "labels": ["AssistantAccess"]})
        msg = self.gmail.uploads[-1][2]
        self.assertEqual(str(msg["In-Reply-To"]), "<last@example.com>")
        self.assertEqual(str(msg["Subject"]), "Re: Project notes")
        self.assertIn("<first@example.com>", str(msg["References"]))
        self.assertNotIn("later", str(msg["References"]))
    def test_judge_sees_labels_and_reply_requested(self):
        self.draft()
        b = self.broker()
        id = "work/draft/d1"
        with mock.patch.object(b, "_check_orders", return_value=(None, "")) as judge:
            self.ok(b, "mail_draft_update", {"id": id, "reply_to": "work/aaa111", "labels": ["AssistantAccess"]})
        self.assertIn("Labels: AssistantAccess", judge.call_args.args[0])
        self.assertIn("Reply to: work/aaa111", judge.call_args.args[0])
        with mock.patch.object(b, "_check_orders", return_value=(None, "")) as judge:
            self.ok(b, "mail_draft_update", {"id": id, "reply_to": "none", "labels": []})
        self.assertIn("Reply to: none", judge.call_args.args[0])
        self.assertIn("Labels: none", judge.call_args.args[0])

    def test_restored_labels_result_and_retry(self):
        self.operator_draft(labels=[read.TAG, read.OTHER, "STARRED"])
        id = "work/draft/operator"
        b = self.broker()
        self.gmail.refuse_modify = True
        self.assertIn("labels were not set", self.refused(b, "mail_draft_update",
                         {"id": id, "version": "operator-version", "labels": ["AssistantAccess"]}))
        self.gmail.refuse_modify = False
        out = self.ok(b, "mail_draft_update", {"id": id, "body": "next"})
        self.assertIn("Labels: AssistantAccess and 2 other label(s) kept", out)
        self.assertNotIn(read.OTHER, out)
        self.assertEqual(self.gmail.modified[-1], ("m2", sorted([read.TAG, read.OTHER, "STARRED"]), []))

    def test_draft_reads_release_registry_lock_before_fetch(self):
        self.operator_draft(labels=[read.TAG])
        b = self.broker()
        original = b._draft_registry
        import contextlib
        held = False
        @contextlib.contextmanager
        def registry():
            nonlocal held
            with original() as rows:
                held = True
                try:
                    yield rows
                finally:
                    held = False
        def transport(req, timeout=0):
            self.assertFalse(held, req.full_url)
            return self.gmail(req, timeout)
        with mock.patch.object(b, "_draft_registry", registry), mock.patch.object(google, "urlopen", transport):
            self.ok(b, "mail_drafts", {"account": "work"})
            self.ok(b, "mail_read", {"id": "work/draft/operator"})
            self.ok(b, "mail_attachment", {"id": "work/draft/operator", "attachment": 1})

    def test_bad_request_does_not_forget_registered_draft(self):
        self.draft()
        path = self.sup / "mail-drafts/wisp.json"
        before = path.read_bytes()
        def bad(req, timeout=0):
            if "/drafts/d1" in req.full_url:
                raise self.gmail._error(req.full_url, 400, {})
            return self.gmail(req, timeout)
        with mock.patch.object(google, "urlopen", bad):
            self.assertEqual(self.refused(self.broker(), "mail_draft_update", {"id": "work/draft/d1", "body": "x"}),
                             "NotVisible: work/draft/d1 is not visible to you")
        self.assertEqual(path.read_bytes(), before)

    def test_cross_account_reply_update_omits_thread_id(self):
        self.draft(account="home", reply_to="work/aaa111", body="reply")
        self.ok(self.broker(), "mail_draft_update", {"id": "home/draft/d1", "body": "next"})
        self.assertEqual(self.gmail.uploads[-1][1], {"message": {}})
        self.assertEqual(str(self.gmail.uploads[-1][2]["In-Reply-To"]), "<last@example.com>")

    def test_plain_edits_use_the_text_shown_by_read(self):
        self.draft(body=" First line\nSecond line\n", account="work", to=["a@example.com"], subject="S")
        b = self.broker()
        id = "work/draft/d1"
        page = self.ok(b, "mail_read", {"id": id})
        self.assertIn("First line\nSecond line", page)
        self.assertIn("0 times", self.refused(b, "mail_draft_update",
                                             {"id": id, "edits": [{"find": " First", "replace": "x"}]}))
        self.ok(b, "mail_draft_update", {"id": id,
                                         "edits": [{"find": "First line\nSecond line", "replace": "Replacement"}]})
        self.assertEqual(self.gmail.uploads[-1][2].get_content().strip(), "Replacement")

    def test_draft_visibility_and_listing(self):
        core.set_mail_grants("wisp", [{"account": "work", "label": "AssistantAccess", "draft": True},
                                      {"account": "work", "label": "Other"},
                                      {"account": "work", "label": "Deleted", "draft": True}])
        self.operator_draft("labelled", [read.TAG], date=11)
        self.operator_draft("in-thread", thread="aaa111")
        self.operator_draft("read-only", [read.OTHER])
        self.operator_draft("invisible")
        b = self.broker()
        listed = self.ok(b, "mail_drafts", {"account": "work"})
        self.assertLess(listed.index("work/draft/labelled"), listed.index("work/draft/in-thread"))
        self.assertNotIn("work/draft/read-only", listed)
        self.assertNotIn("work/draft/invisible", listed)
        for did in ("read-only", "invisible", "missing", "../send"):
            self.assertEqual(self.refused(b, "mail_read", {"id": f"work/draft/{did}"}),
                             f"NotVisible: work/draft/{did} is not visible to you")
        self.assertIn("not visible", self.refused(b, "mail_attachment", {"id": "work/draft/read-only", "attachment": 1}))
        self.assertIn("not visible", self.refused(b, "mail_draft_update", {"id": "work/draft/read-only",
                                                                        "version": "operator-version", "body": "x"}))
        self.assertFalse(self.gmail.uploads)
        core.set_mail_grants("wisp", [{"account": "work", "label": "*"}])
        self.assertNotIn("mail_drafts", {x["function"]["name"] for x in b.tool_specs()})
        self.assertIn("no mail granted to you for drafts", self.refused(b, "mail_drafts", {}))
        self.assertIn("not visible", self.refused(b, "mail_read", {"id": "work/draft/labelled"}))
        core.set_mail_grants("wisp", [{"account": "work", "label": "*", "draft": True}])
        self.assertIn("work/draft/invisible", self.ok(b, "mail_drafts", {"account": "work"}))

    def test_own_draft_edited_into_hidden_thread_is_no_longer_covered(self):
        self.draft()
        msg = self.gmail.drafts["d1"]["message"]
        raw = mail._b64(msg["raw"])
        msg.update(id="operator-edit", threadId="bbb222", raw=read.b64(mail.edit_draft(
            raw, {"In-Reply-To": "<hidden@example.com>", "References": "<hidden@example.com>"})))
        for m in self.gmail.threads["bbb222"]:
            m["labelIds"] = ["TRASH"]
        b = self.broker()
        self.assertIn("not visible", self.refused(b, "mail_read", {"id": "work/draft/d1"}))
        self.assertIn("not visible", self.refused(b, "mail_draft_update", {"id": "work/draft/d1",
                                                                        "version": "operator-edit", "body": "x"}))
        self.assertEqual(len(self.gmail.uploads), 1)

    def test_draft_list_bounds_pages_and_forwards_query(self):
        for i in range(6):
            self.operator_draft(f"d{i}", [read.TAG], date=i + 1)
        self.gmail.draft_page_size = 1
        b = self.broker()
        result = self.ok(b, "mail_drafts", {"account": "work", "query": "subject:Original", "max": 2})
        self.assertIn("work/draft/d5", result)
        self.assertIn("work/draft/d4", result)
        self.assertNotIn("work/draft/d3", result)
        self.assertIn("there may be more drafts", result)
        self.assertEqual(len(self.gmail.draft_list_calls), 2)
        self.assertEqual([p["pageToken"][0] for p in self.gmail.draft_list_calls[1:]], ["1"])
        gets = [u for u in self.gmail.urls if "/drafts/" in u]
        self.assertEqual(len(gets), 2)
        self.assertTrue(all("format=full" in u for u in gets))
        self.assertTrue(all(p["q"] == ["subject:Original"] for p in self.gmail.draft_list_calls))

    def test_draft_listing_still_bounds_pages_when_nothing_is_covered(self):
        for i in range(6):
            self.operator_draft(f"d{i}", date=i + 1)
        self.gmail.draft_page_size = 1
        result = self.ok(self.broker(), "mail_drafts", {"account": "work", "max": 2})
        self.assertIn("0 draft(s)", result)
        self.assertIn("stopped after 5 list pages", result)
        self.assertEqual(len(self.gmail.draft_list_calls), 5)

    def test_coverage_includes_non_reply_drafts_in_visible_threads(self):
        self.operator_draft()
        msg = self.gmail.drafts["operator"]["message"]
        msg["threadId"] = "aaa111"
        self.assertIn("work/draft/operator", self.ok(self.broker(), "mail_drafts", {"account": "work"}))
        docs = Path(mail.__file__).resolve().parents[1] / "docs" / "integrations.md"
        self.assertIn("any drafts in visible threads under that label", " ".join(docs.read_text().split()))

    def test_draft_read_continuation_does_not_spend_mail_cap(self):
        raw = mail.build_message("operator@work.example", ["a@example.com"], [], [], "Long", "x" * 8000, [])
        self.operator_draft(labels=[read.TAG])
        self.gmail.drafts["operator"]["message"]["raw"] = read.b64(raw)
        b = self.broker()
        with mock.patch.object(broker, "MAIL_CALLS_PER_RUN", 1):
            first = self.ok(b, "mail_read", {"id": "work/draft/operator"})
            self.assertLessEqual(len(first), mail.THREAD_CHARS)
            offset = int(first.rsplit("offset=", 1)[1].split(")", 1)[0])
            rest = self.ok(b, "mail_read", {"id": "work/draft/operator", "offset": offset})
            self.assertIn("End of draft", rest)
            self.assertIn("mail calls per run", self.refused(b, "mail_drafts", {"account": "work"}))

    def test_html_edits_normalize_whitespace_and_keep_inline_images(self):
        draft = EmailMessage(policy=policy.SMTP)
        draft["From"] = "operator@work.example"
        draft["To"] = "reader@example.com"
        draft.set_content('<div><b>old&nbsp;  price</b><img src="cid:logo"></div>', subtype="html")
        draft.add_related(b"logo bytes", maintype="image", subtype="png", cid="<logo>")
        draft.add_attachment(b"one", maintype="application", subtype="octet-stream", filename="same.txt")
        draft.add_attachment(b"two", maintype="application", subtype="octet-stream", filename="same.txt")
        self.operator_draft(labels=[read.TAG])
        self.gmail.drafts["operator"]["message"]["raw"] = read.b64(draft.as_bytes())
        b = self.broker()
        id = "work/draft/operator"
        self.assertIn("ambiguous", self.refused(b, "mail_draft_update", {"id": id, "version": "operator-version",
                                                                       "remove_attachments": ["same.txt"]}))
        self.ok(b, "mail_draft_update", {"id": id, "version": "operator-version", "attachments": [],
                                         "edits": [{"find": "old price", "replace": "new\n<price>"}]})
        msg = self.gmail.uploads[-1][2]
        self.assertIn("<b>new<br>&lt;price&gt;</b>", msg.get_body(("html",)).get_content())
        self.assertIn("new\r\n<price>", msg.get_body(("plain",)).get_content())
        self.assertEqual([p.get_payload(decode=True) for p in msg.walk() if p.get_content_type() == "image/png"],
                         [b"logo bytes"])
        self.assertFalse(mail.draft_fields(msg.as_bytes())["attachments"])

    def test_replay_lists_and_reads_only_drafts_as_of(self):
        self.operator_draft("old", [read.TAG], date=10)
        self.operator_draft("future", [read.TAG], date=13)
        state = self.project / "replay"
        state.mkdir()
        b = broker.ReplayBroker("wisp", self.project, self.secrets, self.sup / "broker.log", state_root=state,
                                start_commit="0", as_of=read.T0.replace(hour=12), cache={}, cache_lock=threading.Lock(),
                                billed="wisp@trial:t", tools_log=self.sup / "t.log")
        listed = self.ok(b, "mail_drafts", {"account": "work"})
        self.assertIn("work/draft/old", listed)
        self.assertNotIn("work/draft/future", listed)
        self.assertIn("Original", self.ok(b, "mail_read", {"id": "work/draft/old"}))
        self.assertIn("not visible", self.refused(b, "mail_read", {"id": "work/draft/future"}))
        self.ok(b, "mail_draft_update", {"id": "work/draft/old", "version": "operator-version", "subject": "Simulated"})
        self.assertIn("Simulated", self.ok(b, "mail_read", {"id": "work/draft/old"}))
        self.assertEqual(self.gmail.drafts["old"]["message"]["id"], "operator-version")
        self.assertFalse(self.gmail.uploads)

    def test_update_changes_during_judge_and_stale_version(self):
        self.draft()
        id = "work/draft/d1"
        b = self.broker()
        def operator_edit(*args):
            self.gmail.drafts["d1"]["message"]["id"] = "operator-edit"
            return None, ""
        with (mock.patch.object(b, "_check_orders", side_effect=operator_edit),
              mock.patch.object(b, "_action_denied") as denied):
            self.assertIn("operator changed", self.refused(b, "mail_draft_update", {"id": id, "body": "new"}))
            self.assertIn("operator changed", self.refused(b, "mail_draft_update",
                                                           {"id": id, "version": "m1", "body": "new"}))
        denied.assert_not_called()
        self.assertEqual(len(self.gmail.uploads), 1)
        self.ok(b, "mail_draft_update", {"id": id, "version": "operator-edit", "subject": "new"})
        self.ok(b, "mail_draft_update", {"id": id, "bcc": ["new@example.com"]})
        self.assertEqual(str(self.gmail.uploads[-1][2]["Subject"]), "new")

    def test_draft_attachments_download_add_remove_and_replace(self):
        self.operator_draft(labels=[read.TAG])
        b = self.broker()
        id = "work/draft/operator"
        out = self.ok(b, "mail_attachment", {"id": id, "attachment": "résumé.pdf"})
        self.assertIn("mail/work/draft-operator/", out)
        self.assertEqual(next((self.root / "mail/work/draft-operator").iterdir()).read_bytes(), b"one")
        (self.root / "new.txt").write_bytes(b"three")
        for args in ({"remove_attachments": ["unknown"]}, {"attachments": [], "add_attachments": []},
                     {"body": "x", "edits": []}, {"to": ["a@example.com,b@example.com"]}, {"subject": "x\ny"}):
            self.refused(b, "mail_draft_update", {"id": id, "version": "operator-version", **args})
        self.assertFalse(self.gmail.uploads)
        self.ok(b, "mail_draft_update", {"id": id, "version": "operator-version",
                                         "remove_attachments": [2], "add_attachments": ["new.txt"]})
        self.assertEqual([(p.get_filename(), p.get_payload(decode=True))
                          for p in self.gmail.uploads[-1][2].iter_attachments()],
                         [("résumé.pdf", b"one"), ("new.txt", b"three")])
        self.ok(b, "mail_draft_update", {"id": id, "attachments": []})
        self.assertEqual(list(self.gmail.uploads[-1][2].iter_attachments()), [])

    def test_update_joins_and_leaves_thread(self):
        self.draft()
        b = self.broker()
        id = "work/draft/d1"
        out = self.ok(b, "mail_draft_update", {"id": id, "reply_to": "work/aaa111"})
        _, meta, msg = self.gmail.uploads[-1]
        self.assertEqual(meta, {"message": {"threadId": "aaa111"}})
        self.assertEqual(str(msg["Subject"]), "Re: Project notes")
        self.assertEqual(str(msg["To"]), self.args["to"][0])
        self.assertEqual(str(msg["In-Reply-To"]), "<last@example.com>")
        self.assertIn("Subject set to", out)
        self.ok(b, "mail_draft_update", {"id": id, "reply_to": "none"})
        _, meta, msg = self.gmail.uploads[-1]
        self.assertEqual(meta, {"message": {}})
        self.assertIsNone(msg["In-Reply-To"])
        self.assertIsNone(msg["References"])
        self.assertEqual(str(msg["Subject"]), "Re: Project notes")

    def test_demoted_reversible_class_refuses_draft_instead_of_writing(self):
        # bug guard: _action_route's staged mode was ignored, so a demoted instance still drafted
        b = self.broker()
        staged = {'class': 'reversible', 'id': 'a1', 'mode': 'staged'}
        with mock.patch.object(broker.Broker, '_action_route', return_value=staged):
            self.assertIn('restore reversible', self.refused(b, 'mail_draft', self.args))
        self.assertEqual(self.gmail.uploads, [])

    def test_update_rechecks_draft_grant(self):
        self.draft()
        core.set_mail_grants('wisp', [self.grants[1]])
        self.assertIn('not visible to you', self.refused(self.broker(), 'mail_draft_update',
                                                  {'id': 'work/draft/d1', 'body': 'x'}))

    def test_limits_include_updates_and_mail_reads(self):
        b = self.broker()
        self.draft(b)
        for _ in range(20):
            self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'x'})
        self.assertIn('at most 20', self.refused(b, 'mail_draft_update', {'id': 'work/draft/d1', 'body': 'x'}))
        for _ in range(4):
            self.draft(b)
        self.assertIn('at most 5', self.refused(b, 'mail_draft', self.args))
        b = self.broker()
        with mock.patch.object(broker, 'MAIL_CALLS_PER_RUN', 1):
            self.ok(b, 'mail_read', {'id': 'work/aaa111'})
            self.assertIn('mail calls per run', self.refused(b, 'mail_draft', self.args))

    def test_offer_and_action_class(self):
        b = self.broker()
        specs = {s['function']['name']: s['function'] for s in b.tool_specs()}
        self.assertIn('Draft from: home (operator@home.example; labels: AssistantAccess), '
                      'work (operator@work.example; labels: AssistantAccess)', specs['mail_draft']['description'])
        for tool in broker.MAIL_DRAFT_TOOLS:
            self.assertIn('labels', specs[tool]['parameters']['properties'])
        self.assertIn('work/AssistantAccess [drafts]', b.mail_env())
        for tool in broker.MAIL_DRAFT_TOOLS:
            self.assertEqual(actions.classify(tool, {}), 'reversible')
        core.set_mail_grants('wisp', [{**self.grants[0], 'draft': False}])
        self.assertFalse(set(broker.MAIL_DRAFT_TOOLS) & {s['function']['name'] for s in b.tool_specs()})
        self.assertEqual(self.refused(b, 'mail_draft', self.args), 'no mail granted to you for drafts')

    def test_log_redacts_success_and_errors(self):
        self.draft()
        self.refused(self.broker(), 'mail_draft', {**self.args, 'subject': 'PRIVATE SUBJECT\nInjected'})
        self.refused(self.broker(), 'mail_draft', {**self.args, 'body': 123, 'to': 123})
        self.refused(self.broker(), 'mail_draft', {**self.args, 'account': 'reader@example.com'})
        text = (self.sup / 'broker.log').read_text()
        for secret in ('PRIVATE BODY', 'PRIVATE SUBJECT', 'reader@example.com', 'operator@work.example'):
            self.assertNotIn(secret, text)
        self.assertIn('body_length', text)

    def test_replay_reads_and_updates_without_writes(self):
        state = self.project / 'replay'
        state.mkdir()
        b = broker.ReplayBroker('wisp', self.project, self.secrets, self.sup / 'broker.log', state_root=state,
                                start_commit='0', as_of=read.T0.replace(hour=12), cache={}, cache_lock=threading.Lock(),
                                billed='wisp@trial:t', tools_log=self.sup / 't.log')
        self.assertIn('mail_draft', {s['function']['name'] for s in b.tool_specs()})
        out = self.ok(b, 'mail_draft', {'reply_to': 'work/aaa111', 'body': 'simulated'})
        self.assertIn('work/draft/simulated-1', out)
        self.assertIn('simulated: not drafted', b.trace[-1]['tags'])
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/simulated-1', 'body': 'next', 'to': ['a@example.com']})
        self.assertIn('simulated: not drafted', b.trace[-1]['tags'])
        self.assertIn('next', self.ok(b, 'mail_read', {'id': 'work/draft/simulated-1'}))
        self.assertIn('work/draft/simulated-1', self.ok(b, 'mail_drafts', {'account': 'work'}))
        self.assertFalse(self.gmail.uploads)
        self.assertFalse((self.sup / 'mail-drafts').exists())
        self.assertTrue(b.cache)

    def test_real_size_limit_and_outside_path(self):
        with (self.root / 'large.bin').open('wb') as f:
            f.truncate(25 * 1024 ** 2 + 1)
        self.assertIn('25 MB', self.refused(self.broker(), 'mail_draft',
                                          {**self.args, 'attachments': ['large.bin']}))
        self.assertIn('in your folder', self.refused(self.broker(), 'mail_draft',
                                                   {**self.args, 'attachments': ['../outside']}))
        self.assertFalse(self.gmail.uploads)

    def test_upload_refresh_and_quota_use_same_bytes(self):
        bodies = []

        def transport(req, timeout=0):
            if '/upload/' in req.full_url:
                bodies.append(req.data)
                if len(bodies) < 3:
                    raise self.gmail._error(req.full_url, 401 if len(bodies) == 1 else 429, {})
            return self.gmail(req, timeout)
        with mock.patch.object(google, 'urlopen', transport), mock.patch.object(google, 'sleep') as sleep:
            self.draft()
        self.assertEqual(len(bodies), 3)
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[1], bodies[2])
        sleep.assert_called_once_with(2.0)

    def test_replay_existing_draft_rechecks_operator_edit(self):
        self.draft()
        path = self.sup / 'mail-drafts/wisp.json'
        before = path.read_bytes()
        state = self.project / 'replay'
        state.mkdir()
        b = broker.ReplayBroker('wisp', self.project, self.secrets, self.sup / 'broker.log', state_root=state,
                                start_commit='0', as_of=read.T0.replace(hour=12), cache={}, cache_lock=threading.Lock(),
                                billed='wisp@trial:t', tools_log=self.sup / 't.log')
        self.gmail.drafts['d1']['message']['id'] = 'operator-edit'
        self.assertIn('operator changed or wrote this draft', self.refused(b, 'mail_draft_update',
                                               {'id': 'work/draft/d1', 'body': 'x', 'to': ['a@example.com']}))
        del self.gmail.drafts['d1']
        self.assertIn('sent or deleted', self.refused(b, 'mail_draft_update',
                                               {'id': 'work/draft/d1', 'body': 'x', 'to': ['a@example.com']}))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(self.gmail.uploads), 1)

    def test_labels_go_on_the_draft_and_stay_unless_removed(self):
        b = self.broker()
        out = self.draft(b, **self.args, labels=['AssistantAccess'])
        self.assertIn('Labels: AssistantAccess', out)
        self.assertEqual(self.gmail.modified, [('m1', [read.TAG], [])])
        rows = json.loads((self.sup / 'mail-drafts/wisp.json').read_text())
        self.assertEqual(rows['d1']['labels'], {'AssistantAccess': read.TAG})
        # An omitted label list keeps the prior labels on the new version.
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', **self.update, 'labels': ['AssistantAccess']})
        self.assertEqual(self.gmail.modified[-1], ('m2', [read.TAG], []))
        out = self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', **self.update})
        self.assertIn('Labels: AssistantAccess', out)
        self.assertEqual(self.gmail.modified[-1], ('m3', [read.TAG], []))
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', 'labels': []})
        self.assertEqual(self.gmail.modified[-1], ('m4', [], [read.TAG]))
        self.assertNotIn('labels', json.loads((self.sup / 'mail-drafts/wisp.json').read_text())['d1'])
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', **self.update})
        self.assertEqual(len(self.gmail.modified), 4)          # nothing to change: no label call at all
        self.assertIn('Labels: none', self.draft())             # a draft without labels makes none either
        self.assertEqual(len(self.gmail.modified), 4)
        self.assertIn('"labels": 1', (self.sup / 'broker.log').read_text())
        self.assertNotIn('AssistantAccess', (self.sup / 'broker.log').read_text().split('mail_draft', 1)[1])

    def test_only_a_label_granted_for_drafts_on_that_account_and_nothing_written_otherwise(self):
        core.set_mail_grants('wisp', self.grants + [{'account': 'work', 'label': 'Other', 'draft': False}])
        b = self.broker()
        for label in ('Other', 'INBOX', 'TRASH', 'NoSuchLabel'):   # read-only grant, system labels, unknown
            self.assertIn(f"label {label!r} is not granted to you for drafts on work; allowed: AssistantAccess",
                          self.refused(b, 'mail_draft', {**self.args, 'labels': ['AssistantAccess', label]}))
        b = self.broker()
        # a reply takes no label from its thread: only the ones asked, and those are checked the same way
        self.assertIn("label 'Other' is not granted", self.refused(b, 'mail_draft', {'reply_to': 'work/aaa111', 'body': 'x', 'labels': ['Other']}))
        self.assertIn('labels: an array of label names', self.refused(b, 'mail_draft', {**self.args, 'labels': 'Other'}))
        self.assertIn('labels: an array of label names', self.refused(b, 'mail_draft', {**self.args, 'labels': [7]}))
        self.gmail.labels[read.TAG] = 'AssistantAccess-renamed'     # the granted label renamed since: refused, not guessed
        self.assertIn("has no label 'AssistantAccess'", self.refused(b, 'mail_draft', {**self.args, 'labels': ['AssistantAccess']}))
        self.assertEqual((self.gmail.uploads, self.gmail.modified), ([], []))

    def test_a_reply_gets_no_label_unless_asked(self):
        # the bug this names: the thread's own labels were taken for the asked ones, labelling every reply draft
        self.assertIn('Labels: none', self.draft(reply_to='work/aaa111', body='x'))
        self.assertEqual(self.gmail.modified, [])
        self.assertIn('Labels: AssistantAccess', self.draft(reply_to='work/aaa111', body='x', labels=['AssistantAccess']))
        self.assertEqual(self.gmail.modified, [('m2', [read.TAG], [])])

    def test_labels_need_the_modify_scope_and_drafts_without_them_do_not(self):
        saved = google.account('work')
        google._save_account('work', {**saved, 'scope': google.GMAIL + ' ' + google.GMAIL_COMPOSE})
        b = self.broker()
        error = self.refused(b, 'mail_draft', {**self.args, 'labels': ['AssistantAccess']})
        self.assertIn('gmail.modify', error)
        self.assertEqual((self.gmail.uploads, self.gmail.modified), ([], []))   # refused before the draft is written
        self.assertIn('Labels: none', self.draft(b))

    def test_a_refused_label_call_names_the_draft_that_was_left(self):
        b = self.broker()
        self.gmail.refuse_modify = True
        error = self.refused(b, 'mail_draft', {**self.args, 'labels': ['AssistantAccess']})
        self.assertIn('the draft is left as work/draft/d1, but its labels were not set', error)
        rows = json.loads((self.sup / 'mail-drafts/wisp.json').read_text())
        self.assertEqual(rows['d1']['message_id'], 'm1')        # still the instance's draft: it can set them again
        self.assertEqual(rows['d1']['labels'], {'AssistantAccess': read.TAG})
        self.assertEqual(rows['d1']['labels_owed'], [read.TAG])
        self.gmail.refuse_modify = False
        self.ok(b, 'mail_draft_update', {'id': 'work/draft/d1', **self.update})
        rows = json.loads((self.sup / 'mail-drafts/wisp.json').read_text())
        self.assertNotIn('labels_owed', rows['d1'])
        self.assertEqual(rows['d1']['labels'], {'AssistantAccess': read.TAG})
        self.assertEqual(self.gmail.modified, [('m2', [read.TAG], [])])

    def test_replay_never_labels(self):
        state = self.project / 'replay'
        state.mkdir()
        b = broker.ReplayBroker('wisp', self.project, self.secrets, self.sup / 'broker.log', state_root=state,
                                start_commit='0', as_of=read.T0.replace(hour=12), cache={}, cache_lock=threading.Lock(),
                                billed='wisp@trial:t', tools_log=self.sup / 't.log')
        out = self.ok(b, 'mail_draft', {'reply_to': 'work/aaa111', 'body': 'simulated', 'labels': ['AssistantAccess']})
        self.assertIn('Labels: AssistantAccess', out)
        self.assertEqual(b.trace[-1]['tags'] and {'simulated: not drafted', 'simulated: not labelled'} <= set(b.trace[-1]['tags']), True)
        self.assertIn('not granted to you for drafts', self.refused(b, 'mail_draft', {'reply_to': 'work/aaa111', 'body': 'x', 'labels': ['Other']}))
        self.assertEqual((self.gmail.uploads, self.gmail.modified, self.gmail.writes, self.gmail.read_backs),
                         ([], [], [], []))

    def test_the_only_message_write_is_the_label_change(self):
        # gmail.modify could trash, delete or relabel anything: mail.py holds one modify URL and no other write
        text = (Path(mail.__file__).parent / 'mail.py').read_text()
        self.assertEqual(text.count('/modify'), 1)
        for endpoint in ('/trash', '/untrash', 'batchModify', 'batchDelete', 'acct.delete', '"DELETE"', "'DELETE'"):
            self.assertNotIn(endpoint, text)

    def test_an_operator_account_cannot_send_whatever_the_code_asks(self):
        # the token (gmail.compose, gmail.modify) could send, trash and delete: the one door to Google refuses each
        # before a request exists, so a later caller cannot send from the operator's address by mistake
        acct, api = google.Account('work', self.secrets), mail.API
        before = len(self.gmail.urls)
        for method, url in (
                ('POST', api + '/messages/send'), ('POST', api + '/drafts/send'), ('POST', api + '/drafts/d1/send'),
                ('POST', api.replace('/gmail/v1', '/upload/gmail/v1') + '/messages/send'),
                ('POST', api.replace('/gmail/v1', '/upload/gmail/v1') + '/drafts/send'),
                ('POST', 'https://www.googleapis.com/gmail/v1/users/me/messages/send'),
                ('POST', 'https://www.googleapis.com/batch/gmail/v1'), ('POST', 'https://gmail.googleapis.com/batch'),
                ('POST', api + '/messages'), ('POST', api + '/messages/import'), ('POST', api + '/messages/m1/trash'),
                ('POST', api + '/messages/batchModify'), ('POST', api + '/threads/aaa111/modify'),
                ('POST', api + '/messages/m1%2Fsend/modify'), ('POST', api + '/messages/m1/modify/send'),
                ('POST', api + '/settings/sendAs'), ('PUT', api + '/settings/autoForwarding'),
                ('POST', api + '/settings/filters'), ('POST', api + '/drafts'), ('PATCH', api + '/messages/m1'),
                ('POST', 'https://GMAIL.googleapis.com/gmail/v1/users/me/messages/send'),
                ('POST', 'https://gmail.googleapis.com/gmail/v1/users/other@example.com/messages/m1/modify')):
            with self.subTest(url=url), self.assertRaises(google.ForbiddenWrite):
                acct._response(method, url, {}, json.load, 5)
        with self.assertRaises(google.ForbiddenWrite):
            acct.post(api + '/messages/send', {'raw': ''})
        with self.assertRaises(google.ForbiddenWrite):
            acct.upload('POST', api.replace('/gmail/v1', '/upload/gmail/v1') + '/messages/send', b'', 'message/rfc822')
        self.assertEqual(len(self.gmail.urls), before)             # nothing reached the transport, not even a token call
        google.check_gmail_write('POST', 'https://www.googleapis.com/calendar/v3/calendars/primary/events')   # other APIs pass
        self.assertEqual(self.draft(**self.args, labels=['AssistantAccess']).count('Labels: AssistantAccess'), 1)   # the two writes pass

    def test_only_the_operators_card_reaches_the_send_endpoint(self):
        # the modules that build Google requests (a judge prompt may name the endpoint; it never calls it)
        root = Path(mail.__file__).parent
        for f in ('mail.py', 'mail_card.py', 'broker.py', 'calendar.py', 'gdrive.py', 'gchat.py', 'calendar_proposals.py'):
            for endpoint in ('drafts/send', 'messages/send'):
                self.assertNotIn(endpoint, (root / f).read_text(), f"{f}: forbidden endpoint {endpoint}")
        self.assertEqual((root / 'google.py').read_text().count('/drafts/send'), 1)
        self.assertNotIn('messages/send', (root / 'google.py').read_text())
        # one chain of callers, from the card's answer to the send: a new caller must be added here on purpose
        callers = {name: {p.name for p in root.glob('*.py') if name in p.read_text()}
                   for name in ('send_gmail_draft(', 'mail.send_draft(', 'mail_card.send(', '_mail_answered(')}
        self.assertEqual(callers, {'send_gmail_draft(': {'google.py', 'mail.py'}, 'mail.send_draft(': {'mail_card.py'},
                                   'mail_card.send(': {'app_api.py'}, '_mail_answered(': {'app_api.py'}})

    def test_the_send_door_sends_an_existing_draft_only(self):
        acct = google.Account('work', self.secrets)
        for bad in ('', 'd1/../send', 'd1"}', 'd 1', None):
            with self.subTest(bad=bad), self.assertRaises(google.ForbiddenWrite):
                acct.send_gmail_draft(bad, b'{"id": "%s"}' % str(bad).encode(), 'multipart/related')
        with self.assertRaises(google.ForbiddenWrite):          # a body that names no draft would be a new message
            acct.send_gmail_draft('d1', b'{"message": {}} message/rfc822 "id": "d1"', 'multipart/related')

    # -- the whole mailbox ("*") ------------------------------------------------------------------------------
    def test_a_draft_grant_on_the_whole_mailbox_replies_into_an_untagged_thread(self):
        core.set_mail_grants('wisp', [{'account': 'work', 'label': '*', 'draft': True}])
        self.draft(reply_to='work/bbb222', body='reply')
        self.assertEqual(self.gmail.uploads[-1][1], {'message': {'threadId': 'bbb222'}})

    def test_a_read_only_whole_mailbox_beside_a_drafted_label_does_not_draft_untagged_threads(self):
        core.set_mail_grants('wisp', [{'account': 'work', 'label': '*'},
                                      {'account': 'work', 'label': 'AssistantAccess', 'draft': True}])
        self.assertIn('no label granted for drafts', self.refused(self.broker(), 'mail_draft',
                                                                  {'reply_to': 'work/bbb222', 'body': 'x'}))
        self.assertEqual(self.gmail.uploads, [])

    def test_the_covering_draft_grant_taken_back_during_the_order_check_stops_the_reply(self):
        # bug guard: only the account was checked again after the (slow) standing-order check, so a reply went into a
        # thread whose covering draft grant had been revoked meanwhile, on the strength of another label's grant
        core.set_mail_grants('wisp', [{'account': 'work', 'label': '*', 'draft': True},
                                      {'account': 'work', 'label': 'AssistantAccess', 'draft': True}])
        real = broker.Broker._check_orders

        def revoke_then_check(b, *a, **kw):
            core.set_mail_grants('wisp', [{'account': 'work', 'label': '*'},
                                          {'account': 'work', 'label': 'AssistantAccess', 'draft': True}])
            return real(b, *a, **kw)
        with mock.patch.object(broker.Broker, '_check_orders', revoke_then_check):
            self.assertIn('no label granted for drafts', self.refused(self.broker(), 'mail_draft',
                                                                      {'reply_to': 'work/bbb222', 'body': 'x'}))
        self.assertEqual(self.gmail.uploads, [])
