"""Issue #6 delivery counts and observed use by client."""
import json
from datetime import timedelta
from unittest import mock

from supervisor import doc_comments, feedback, outcomes, page_message, pushes, reply_links
from supervisor.tests.test_idle_exit import IsolatedCase, NOW

SENT = NOW - timedelta(days=3)
BODY = "Should I rewrite the parser with a simpler grammar?"


def message(file="item.md", at=SENT, **fields):
    return {"file": file, "from": "ember", "to": "operator", "ts": at.isoformat(), "text": BODY, **fields}


class DeliveriesTest(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(feedback, "FILE", self.sup / "feedback.jsonl"))
        self.drafts = self.sup / "mail-drafts" / "ember.json"

    def write_drafts(self, **drafts):
        self.drafts.parent.mkdir(exist_ok=True)
        self.drafts.write_text(json.dumps({key: {"created": at.astimezone().isoformat(), "subject": key}
                                           for key, at in drafts.items()}))

    def test_issue_6_delivery_kind_and_channel_use_attachments_and_alert(self):
        """Without classification, attachments and Telegram deliveries merge into the message count."""
        self.write(self.sup / "messages.jsonl", [
            message("inbox.md", text="See notes/docs/report.md", delivered_via="document"),
            message("web.md", attachments=[{"path": "notes/docs/report.md"}], alert="web"),
            message("telegram.md", attachments=[], alert="telegram"),
            message("telegram-doc.md", attachments=[{"path": "notes/docs/other.md"}], alert="telegram"),
        ])
        self.assertEqual([(r["delivery"], r["channel"], r["via"]) for r in outcomes.records("ember", NOW)], [
            ("message", "app/web", ""), ("document", "app/web", ""),
            ("message", "telegram", ""), ("document", "telegram", ""),
        ])

    def test_what_a_page_quotes_is_not_the_operators_answer(self):
        """A page's message is quoted line by line: one that repeated a delivery counted as the operator's reply."""
        self.write(self.sup / "messages.jsonl", [message("talk.md")])
        stamp = (SENT + timedelta(hours=1)).isoformat()
        for content, outcome in ((page_message.block({"slug": "k", "text": BODY, "edited": False}), False),
                                 ("> " + BODY, True)):
            self.write(self.root / "memory/episodes/2026-11-08.jsonl", [
                {"kind": "talk", "role": "user", "ts": stamp, "talk_id": "chat-1", "content": content}])
            row, = outcomes.records("ember", NOW)
            self.assertEqual(row["evidence"] == f"quote:talk:chat-1@{stamp}", outcome, row)

    def test_issue_6_use_source_preserves_each_evidence_kind(self):
        """Without source attribution, explicit replies, quotes, thumbs and comments lose their labels."""
        reply_at = SENT + timedelta(hours=1)
        stamp = reply_at.isoformat()
        self.write(self.sup / "messages.jsonl", [
            message("app.md"), message("web.md"), message("legacy.md"), message("telegram.md"),
            message("in-reply-to.md"), message("thumb.md"),
            message("inbox.md", text="A distinct delivery quoted in the inbox."),
            message("talk.md", text="A distinct delivery quoted in a live conversation."),
            message("doc.md", attachments=[{"path": "notes/docs/report.md"}]),
            message("explicit.md", reply_at, in_reply_to="in-reply-to.md", **{"from": "operator", "to": "ember"}),
            message("quoted.md", reply_at, text="> A distinct delivery quoted in the inbox.",
                    **{"from": "operator", "to": "ember"}),
        ])
        self.write(self.sup / "reply-links.jsonl", [
            {"instance": "ember", "in_reply_to": file, "ts": stamp, "key": key, **client}
            for file, key, client in [("app.md", "send:ember:a", {"client": "app"}),
                                      ("web.md", "send:ember:w", {"client": "web"}),
                                      ("legacy.md", "send:ember:l", {}), ("telegram.md", "telegram:42", {})]
        ])
        self.write(self.root / "memory/episodes/2026-11-08.jsonl", [
            {"kind": "talk", "role": "user", "ts": stamp, "talk_id": "chat-1",
             "content": "> A distinct delivery quoted in a live conversation."},
        ])
        self.write(feedback.FILE, [{"event": "rated", "id": "f-1", "ts": stamp, "instance": "ember",
                                   "login": "operator", "target": {"kind": "message", "file": "thumb.md"},
                                   "thumb": "down", "reason": "", "reply_ts": "", "reply_sha": ""}])
        comments = [{"id": "c1", "doc": "report.md", "posts": [{"pid": "p1", "by": "operator", "ts": stamp}]}]
        with mock.patch.object(doc_comments, "threads", return_value=comments):
            rows = outcomes.records("ember", NOW)
        self.assertEqual({r["file"]: (r["outcome"], r["evidence"], r["via"]) for r in rows}, {
            "app.md": ("followed_up", "reply:send:ember:a", "app"),
            "web.md": ("followed_up", "reply:send:ember:w", "web"),
            "legacy.md": ("followed_up", "reply:send:ember:l", "app or web"),
            "telegram.md": ("followed_up", "reply:telegram:42", "telegram"),
            "in-reply-to.md": ("followed_up", "message:explicit.md", "app or web"),
            "inbox.md": ("followed_up", "quote:message:quoted.md", "inbox quote"),
            "talk.md": ("followed_up", f"quote:talk:chat-1@{stamp}", "conversation"),
            "thumb.md": ("followed_up", "feedback:f-1", "thumb"),
            "doc.md": ("edited", "comment:c1:p1", "doc comment"),
        })

    def test_issue_6_drafts_age_without_evidence_and_unreadable_store_is_empty(self):
        """Without draft handling, drafts disappear or appear to have been sent without evidence."""
        self.assertEqual(outcomes.draft_records("ember", NOW), [])
        self.write_drafts(fresh=NOW - timedelta(hours=47), expired=NOW - timedelta(hours=48),
                          old=NOW - timedelta(days=8), future=NOW + timedelta(seconds=1))
        rows = outcomes.draft_records("ember", NOW, since=NOW - timedelta(days=7))
        self.assertEqual([(r["text"], r["delivery"], r["channel"], r["outcome"], r["via"]) for r in rows], [
            ("fresh", "mail draft", "mail", "open", ""), ("expired", "mail draft", "mail", "no_link", ""),
        ])
        self.assertEqual(rows[1]["ts"], (NOW - timedelta(hours=48)).isoformat())
        for raw in (b"{broken", b"\xff", b"[]", b'{"bad": {"created": []}}'):
            with self.subTest(raw=raw):
                self.drafts.write_bytes(raw)
                self.assertEqual(outcomes.draft_records("ember", NOW), [])

    def test_delivery_feedback_is_counted_by_channel_without_linking_a_thumb(self):
        """Issue #486: delivery marks remove earlier thumbs but preserve replies and quotes."""
        reply_at = SENT + timedelta(hours=1)
        self.write(self.sup / "messages.jsonl", [
            message("inbox.md"),
            message("doc.md", attachments=[{"path": "notes/docs/report.md"}], alert="telegram"),
            message("quoted.md", text="A distinct delivery about notification timing."),
            message("reply.md", reply_at, in_reply_to="doc.md", **{"from": "operator", "to": "ember"}),
            message("quote.md", reply_at, text="> A distinct delivery about notification timing.",
                    **{"from": "operator", "to": "ember"}),
        ])
        stamp = reply_at.isoformat()
        with mock.patch.object(feedback, "datetime") as clock:
            clock.now.return_value = reply_at
            targets = [{"kind": "message", "file": f} for f in ("inbox.md", "doc.md", "quoted.md")]
            feedback.rate("ember", "operator", targets[0], "down", "", stamp, BODY)
            for target in targets:
                feedback.rate("ember", "operator", target, "down", "", stamp, BODY, about="delivery")
            rows = {r["file"]: r for r in outcomes.records("ember", NOW)}
            self.assertEqual(rows["inbox.md"]["outcome"], "no_link")
            self.assertEqual(rows["inbox.md"]["evidence"], "")
            self.assertEqual(rows["doc.md"]["evidence"], "message:reply.md")
            self.assertTrue(rows["quoted.md"]["quoted"])
            report = outcomes.record_text("ember", as_of=NOW)
            self.assertRegex(report, r"message · app/web: [^\n]+notification not needed 2")
            self.assertRegex(report, r"document · telegram: [^\n]+notification not needed 1")
            self.assertIn("· no_link · Notification not needed · " + BODY, report)
            clock.now.return_value = reply_at + timedelta(minutes=1)
            plain = feedback.rate("ember", "operator", targets[0], "down", "", stamp, BODY)
            [row] = [r for r in outcomes.records("ember", NOW) if r["file"] == "inbox.md"]
            self.assertEqual(row["evidence"], f"feedback:{plain['id']}")
            self.assertNotIn("notification_unneeded", row)

    def test_issue_486_clearing_delivery_feedback_does_not_restore_the_earlier_thumb(self):
        """Reverting the fix makes the earlier thumb count as use again after clearing the delivery rating."""
        self.write(self.sup / "messages.jsonl", [message()])
        rated_at = SENT + timedelta(hours=1)
        stamp = rated_at.isoformat()
        target = {"kind": "message", "file": "item.md"}
        with mock.patch.object(feedback, "datetime") as clock:
            clock.now.return_value = rated_at
            feedback.rate("ember", "operator", target, "up", "", stamp, BODY)
            clock.now.return_value += timedelta(minutes=1)
            delivery = feedback.rate("ember", "operator", target, "down", "", stamp, BODY, about="delivery")
            clock.now.return_value += timedelta(minutes=1)
            feedback.clear(delivery["id"], "operator")

        [row] = outcomes.records("ember", NOW)
        self.assertEqual(row["outcome"], "no_link")
        self.assertEqual(row["evidence"], "")
        self.assertNotIn("notification_unneeded", row)
        report = outcomes.record_text("ember", as_of=NOW)
        self.assertIn("linked as used 0", report)
        self.assertNotIn("notification not needed", report.lower())

    def test_issue_6_delivery_lines_count_groups_and_only_show_rates_with_enough_rows(self):
        """Without grouped counts, delivery channels and small samples are indistinguishable."""
        self.assertEqual(outcomes.delivery_lines("ember", NOW), [])
        self.write(self.sup / "messages.jsonl", [
            *(message(f"msg{i}.md") for i in range(10)),
            message("doc.md", NOW, attachments=[{"path": "notes/docs/report.md"}], alert="telegram"),
            message("old.md", NOW - timedelta(days=7, seconds=1)),
        ])
        self.write(self.sup / "reply-links.jsonl", [
            {"instance": "ember", "in_reply_to": f"msg{i}.md", "key": f"send:ember:{i}",
             "ts": SENT.isoformat(), "client": "web"} for i in range(3)
        ])
        self.write_drafts(draft=NOW - timedelta(days=7))
        header, *counts, use = outcomes.delivery_lines("ember", NOW)
        self.assertIn("last 7 days, 48 h window", header)
        self.assertIn("floor", header)
        self.assertEqual(counts, [
            "document · telegram: delivered 1 — linked as used 0, no link 0, open 1 (too few to read a rate)",
            "mail draft · mail: delivered 1 — linked as used 0, no link 1, open 0 (cannot be linked)",
            "message · app/web: delivered 10 — linked as used 3, no link 7, open 0; used ≥ 30% of 10 (a floor)",
        ])
        self.assertEqual(use, "linked uses by where he answered: web 3")
        report = pushes.lines("ember", [], NOW)
        self.assertTrue(report[0].startswith("operator outcomes"))
        self.assertEqual(report[1:6], [header, *counts, use])

    def test_issue_6_broker_deliveries_limits_rows_and_hides_later_evidence_and_deliveries(self):
        """Without the replay cutoff, the broker exposes future items or marks a future reply as used."""
        broker = self.box(replay=True)
        self.assertEqual(broker.call("record", {"kind": "deliveries"})["result"], "No deliveries in the last 7 days.")
        self.write(self.sup / "messages.jsonl", [
            message("earlier.md", NOW - timedelta(hours=1), text="**Older** [delivery](https://example.com)"),
            message("future.md", NOW + timedelta(hours=1), text="Future message"),
        ])
        record = {"instance": "ember", "in_reply_to": "earlier.md", "client": "app"}
        self.write(self.sup / "reply-links.jsonl", [
            {**record, "key": "send:ember:future", "ts": (NOW + timedelta(minutes=5)).isoformat()},
        ])
        self.write_drafts(Subject=NOW, FutureDraft=NOW + timedelta(minutes=1))
        result = broker.call("record", {"kind": "deliveries", "limit": 1})
        self.assertTrue(result["ok"], result)
        lines = result["result"].splitlines()
        self.assertEqual(lines[:4], outcomes.delivery_lines("ember", NOW))
        self.assertEqual(lines[4:], [f"{NOW:%Y-%m-%d %H:%M} · mail draft · mail · open · Subject"])
        result = broker.call("record", {"kind": "deliveries", "limit": 2})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["result"].splitlines()[-2:], [
            f"{NOW - timedelta(hours=1):%Y-%m-%d %H:%M} · message · app/web · open · Older delivery",
            lines[-1],
        ])
        with mock.patch.object(outcomes, "datetime", mock.Mock(now=lambda: NOW + timedelta(hours=2))):
            result = self.box().call("record", {"kind": "deliveries", "limit": 4})
        self.assertTrue(result["ok"], result)
        self.assertIn("· followed_up via app · Older delivery", result["result"])
        self.assertIn("Future message", result["result"])
        self.assertIn("FutureDraft", result["result"])

    def test_issue_6_reply_link_client_is_optional_and_stays_with_first_send(self):
        """Without the optional client field and dedupe, old callers break or retries relabel the reply."""
        self.write(self.sup / "messages.jsonl", [message()])
        reply_links.record("ember", "item.md", "send:ember:legacy")
        reply_links.record("ember", "item.md", "send:ember:linked", client="app")
        reply_links.record("ember", "item.md", "send:ember:linked", client="web")
        legacy, linked = reply_links.records()
        self.assertNotIn("client", legacy)
        self.assertEqual(linked["client"], "app")

    def test_issue_6_choice_answer_names_its_client_not_app_or_web(self):
        """A choice answer writes an in_reply_to message and a client-tagged reply link in the same second; the
        message evidence sorts first, so without the refinement every such answer reads 'app or web'."""
        reply_at = SENT + timedelta(hours=1)
        self.write(self.sup / "messages.jsonl", [
            message("q.md"),
            message("answer.md", reply_at, in_reply_to="q.md", **{"from": "operator", "to": "ember"}),
        ])
        self.write(self.sup / "reply-links.jsonl", [{"instance": "ember", "in_reply_to": "q.md",
                                                     "ts": reply_at.isoformat(), "key": "send:ember:x",
                                                     "client": "web"}])
        row, = [r for r in outcomes.records("ember", NOW) if r["file"] == "q.md"]
        self.assertEqual((row["evidence"], row["via"]), ("message:answer.md", "web"))
