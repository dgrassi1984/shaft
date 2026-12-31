"""Comment threads in the documents panel."""
from __future__ import annotations

import html
import json
import re
import unittest

from supervisor.web_views import _document_view, chat_feed, docs_panel, threads_list

HOSTILE = '"><script>x</script>'
LISTING = [{"path": "plan.md", "bytes": 12, "mtime": 1761400000.0, "sha": "abc"},
           {"path": "notes.md", "bytes": 4, "mtime": 1761300000.0, "sha": "def"}]
TS = "2026-10-20T15:04:03"
_DEFAULT_ANCHOR = object()


def post(pid="p1", by="operator", text="hello", ts=TS, sent="web-1#1", **extra) -> dict:
    row = {"pid": pid, "by": by, "text": text, "ts": ts, "sent": sent}
    row.update(extra)
    return row


def thr(id="c1", state="open", by="operator", sha="abc", anchor=_DEFAULT_ANCHOR, posts=None,
        unsectioned=None) -> dict:
    if anchor is _DEFAULT_ANCHOR:
        anchor = {"exact": "quoted line", "prefix": "pre", "suffix": "suf", "start": 4}
    return {"id": id, "doc": "plan.md", "by": by, "state": state, "sha": sha, "anchor": anchor, "created": TS,
            "posts": [post()] if posts is None else posts, "unsectioned": unsectioned or []}


def panel(**kw) -> str:
    args = dict(name="ada", listing=LISTING, open_path="plan.md", text="Hello\n", sha="abc", marked=set())
    args.update(kw)
    return str(docs_panel(**args))


class CommentViewsTest(unittest.TestCase):
    def test_defaults_are_byte_identical(self):
        listing = [{"path": "plan.md", "bytes": 12, "mtime": 1761400000.0, "sha": "abc"},
                   {"path": "a b.md", "bytes": 1, "mtime": 1761300000.0, "sha": "def"}]
        marked = {"plan.md"}
        bare = docs_panel("ada", listing, "plan.md", "Hello\n", "abc", marked)
        explicit = docs_panel("ada", listing, "plan.md", "Hello\n", "abc", marked, problem="", saved=None,
                              threads=None, counts=None, thread="")
        self.assertEqual(bare, explicit)
        self.assertNotIn("data-threads", str(bare))
        self.assertNotIn("data-comment-doc", str(bare))
        self.assertNotIn("ccount", str(bare))
        self.assertEqual(docs_panel("ada", listing, "plan.md", None, "abc", marked),
                         docs_panel("ada", listing, "plan.md", None, "abc", marked, threads=None, counts=None))
        self.assertEqual(docs_panel("ada", listing, "plan.md", "Hello\n", "abc", marked, problem="nope"),
                         docs_panel("ada", listing, "plan.md", "Hello\n", "abc", marked, problem="nope",
                                    threads=None, counts=None))
        self.assertEqual(str(threads_list("ada", "plan.md", "abc", [])), "")

    def test_counts_appear_on_rows_with_open_comments(self):
        html_out = panel(open_path="", text=None, counts={"plan.md": 3, "notes.md": 0})
        self.assertIn('data-open-doc="plan.md"><span>plan.md '
                      '<span class="ccount" title="open comments">💬 3</span></span>'
                      '<span class="dim docsize" title="12 bytes">12 B</span><time class="dim docdate"', html_out)
        self.assertIn('data-open-doc="notes.md"><span>notes.md</span>'
                      '<span class="dim docsize" title="4 bytes">4 B</span><time class="dim docdate"', html_out)
        html_out = panel(counts={"plan.md": 3, "notes.md": 0})
        self.assertIn('data-threads="[]"', html_out)
        self.assertIn('data-comment-doc aria-label="Comment on the whole document"', html_out)
        self.assertNotIn('class="threads"', html_out)

    def test_open_thread_shows_quote_resolve_and_sits_under_the_title(self):
        t = thr()
        html_out = panel(threads=[t])
        self.assertIn('data-edit-doc data-focus="doc-edit" title="Edit the document" aria-label="Edit the document"><svg',
                      html_out)
        self.assertIn('</svg></button><button type="button" class="small" data-comment-doc '
                      'aria-label="Comment on the whole document">💬</button><a class="small icon"',
                      html_out)
        self.assertIn('data-doc-history="list" title="History" aria-label="History"><svg', html_out)
        self.assertIn('data-copy-doc title="Copy the document’s Markdown" aria-label="Copy the document"><svg', html_out)
        self.assertIn('data-delete-refusal></div><details class="threads" data-key="threads-plan.md">'
                      '<summary>💬 1 open</summary>', html_out)
        self.assertNotIn('data-key="threads-plan.md" open>', html_out)
        self.assertIn('<article class="thread" id="thread-c1" data-thread="c1"><b>c1</b> <q>quoted line</q>', html_out)
        self.assertNotIn("by operator", html_out)
        self.assertIn('hidden data-detached-note>text no longer in the document</p>', html_out)
        self.assertNotIn("the document changed since this comment", html_out)
        self.assertIn('class="who">you <span class="dim">15:04</span></div>', html_out)
        self.assertIn('data-reply-thread="c1">Reply</button>', html_out)
        self.assertIn('data-post="/docs/ada/comment/state" data-after="comment-saved"', html_out)
        self.assertIn('name="thread" value="c1"', html_out)
        self.assertIn('name="state" value="resolved"', html_out)
        self.assertIn(">Resolve</button>", html_out)
        self.assertNotIn(">Reopen</button>", html_out)
        payload = json.dumps([{"id": "c1", "state": "open", "anchor": t["anchor"]}], separators=(",", ":"))
        self.assertIn('data-threads="' + html.escape(payload, quote=True) + '"', html_out)
        long = "q" * 301
        cut = str(threads_list("ada", "plan.md", "abc",
                               [thr(anchor={"exact": long, "prefix": "", "suffix": "", "start": 0})]))
        self.assertIn("<q>" + ("q" * 300) + "…</q>", cut)
        self.assertNotIn("q" * 301, cut)

    def test_suggestion_cards_show_word_diff_and_only_applicable_actions(self):
        suggestions = [
            {"old": "A  draft", "new": "A  <final>", "state": "open"},
            {"old": "old line", "new": "new line", "state": "open"},
            {"old": "missing", "new": "something", "state": "open"},
            {"old": "yes", "new": "done", "state": "accepted"},
            {"old": "no", "new": "different", "state": "rejected"},
        ]
        posts = [post(pid="p2", by="ada", text="", suggestions=suggestions)]
        out = panel(text="A  draft\nold line", threads=[thr(posts=posts)])
        self.assertIn('3 suggestions', out)
        self.assertIn('data-confirm="Accept all applicable suggestions?"', out)
        self.assertIn('data-key="threads-plan.md-suggestions" open', out)
        self.assertIn('A  <del>draft</del><ins>&lt;final&gt;</ins>', out)
        self.assertIn('The text has changed: ask for it again', out)
        self.assertIn('>Accepted</p>', out)
        self.assertIn('>Rejected</p>', out)
        self.assertIn('15:04</span></div><div class="suggestion">', out)
        choices = [json.loads(html.unescape(items)) for items in re.findall(r'name="items" value="([^"]+)"', out)]
        self.assertEqual(choices[0], [{"pid": "p2", "n": 0}, {"pid": "p2", "n": 1}])
        self.assertEqual(out.count(">Accept</button>"), 2)
        self.assertEqual(out.count(">Reject</button>"), 3)
        self.assertNotIn(">Accept all</button>", panel(text="A  draft", threads=[thr(posts=posts)]))

    def test_message_icons_quote_shown_text_and_skip_empty_and_live_turns(self):
        turns = [{"role": "user", "content": "private context", "shown": '> quote\nmy "<text>"', "ts": TS},
                 {"role": "assistant", "content": "**answer**", "ts": TS},
                 {"role": "user", "content": "comment context", "shown": "", "ts": TS},
                 {"role": "assistant", "content": "", "ts": TS}]
        out = str(chat_feed("ada", {"id": "web-1", "turns": turns, "state": "replying"}, []))
        cards = re.split(r'(?=<div class="turn )', out)[1:]
        self.assertEqual(len(cards), 5)
        for card, role, raw in zip(cards[:2], ("me", "it"), ('> quote\nmy "<text>"', "**answer**")):
            self.assertIn(f'class="turn {role}"', card)
            self.assertIn(f'data-raw="{html.escape(raw, quote=True)}"', card)
            self.assertIn('aria-label="Copy the message"><svg', card)
            self.assertIn('aria-label="Reply to the message"><svg', card)
            self.assertNotIn(">Copy</button>", card)
        for card in cards[2:]:
            self.assertNotIn("data-copy", card)
            self.assertNotIn("data-reply-message", card)
        self.assertNotIn("private context", out)
        self.assertNotIn("comment context", out)

    def test_resolved_threads_fold_and_reopen(self):
        html_out = str(threads_list("ada", "plan.md", "abc",
                                    [thr(id="c1"), thr(id="c2", state="resolved", posts=[post(pid="p2")])]))
        self.assertIn("<summary>💬 1 open, 1 resolved</summary>", html_out)
        self.assertLess(html_out.index('id="thread-c1"'), html_out.index('class="resolved"'))
        self.assertLess(html_out.index('data-key="resolved-plan.md"'), html_out.index('id="thread-c2"'))
        self.assertIn("<summary>1 resolved</summary>", html_out)
        self.assertIn('name="state" value="open"', html_out)
        self.assertIn(">Reopen</button>", html_out)
        self.assertIn(">Resolve</button>", html_out)

    def test_whole_document_thread_has_no_quote(self):
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(anchor=None)]))
        self.assertIn('<span class="dim">the whole document</span>', html_out)
        self.assertNotIn("<q>", html_out)
        self.assertNotIn("data-detached-note", html_out)
        page = panel(threads=[thr(anchor=None)])
        self.assertIn("&quot;anchor&quot;:null", page)

    def test_unsent_post_says_not_sent_with_edit_delete_send(self):
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(posts=[post(sent=None, text="draft note")])]))
        self.assertIn('class="post unsent" data-pid="p1"', html_out)
        self.assertIn('<span class="warn">not sent</span>', html_out)
        self.assertNotIn("only you see this", html_out)       # untrue since the instance's copy holds it
        self.assertIn('data-edit-post="p1">Edit</button>', html_out)
        self.assertIn('data-post="/docs/ada/comment/delete" data-confirm="Delete this comment?" '
                      'data-after="comment-saved"', html_out)
        self.assertIn('name="pid" value="p1"', html_out)
        self.assertIn(">Delete</button>", html_out)
        self.assertIn('data-post="/docs/ada/comment/send" data-after="comment-saved"', html_out)
        self.assertIn(">Send to ada</button>", html_out)
        sent = str(threads_list("ada", "plan.md", "abc", [thr(posts=[post(sent="web-9#2")])]))
        self.assertNotIn("unsent", sent)
        self.assertNotIn("not sent", sent)
        self.assertNotIn("data-edit-post", sent)
        self.assertNotIn("comment/delete", sent)
        self.assertNotIn("comment/send", sent)
        answered = str(threads_list("ada", "plan.md", "abc",
                                    [thr(posts=[post(by="ada", sent=None, turn="web-9#3")])]))
        self.assertNotIn("unsent", answered)
        self.assertNotIn("not sent", answered)
        # Left unsent, then answered by the instance from its copy: frozen like a sent one.
        seen = str(threads_list("ada", "plan.md", "abc", [thr(posts=[post(sent=None, seen="web-9#4")])]))
        self.assertNotIn("unsent", seen)
        self.assertNotIn("data-edit-post", seen)
        self.assertNotIn("comment/send", seen)

    def test_instance_opened_thread_names_the_author(self):
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(
            by="ada", posts=[post(by="ada", text="started", sent="web-1#3", turn="web-1#3")])]))
        self.assertIn('<b>c1</b> <span class="dim">by ada</span> <q>quoted line</q>', html_out)
        self.assertIn('class="who">ada <span class="dim">15:04</span>', html_out)
        self.assertNotIn('class="who">you ', html_out)

    def test_unsectioned_reply_links_the_chat_turn(self):
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(id="c7", unsectioned=["web-1#5", "web-1#6"])]))
        self.assertEqual(html_out.count("data-chat-turn"), 2)
        self.assertIn('<a href="#" data-chat-turn="web-1#5">answered in the chat, without a section for c7 →</a>',
                      html_out)
        self.assertIn('data-chat-turn="web-1#6"', html_out)

    def test_changed_sha_says_the_document_moved(self):
        moved = str(threads_list("ada", "plan.md", "new", [thr(sha="old")]))
        self.assertIn('<p class="dim">the document changed since this comment</p>', moved)
        self.assertIn("data-detached-note", moved)
        same = str(threads_list("ada", "plan.md", "abc", [thr(sha="abc")]))
        self.assertNotIn("the document changed since this comment", same)

    def test_active_thread_is_open_and_marked(self):
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(id="c1"), thr(id="c2")], "c2"))
        self.assertIn('<details class="threads" data-key="threads-plan.md" open>', html_out)
        self.assertIn('<article class="thread" id="thread-c1" data-thread="c1">', html_out)
        self.assertIn('<article class="thread active" id="thread-c2" data-thread="c2">', html_out)
        wired = panel(threads=[thr(id="c1"), thr(id="c2")], thread="c2")
        self.assertIn('data-key="threads-plan.md" open>', wired)
        self.assertIn('class="thread active" id="thread-c2"', wired)

    def test_hostile_text_never_appears_unescaped(self):
        anchor = {"exact": HOSTILE, "prefix": HOSTILE, "suffix": "s", "start": 0}
        t = thr(by=HOSTILE, anchor=anchor, posts=[post(by=HOSTILE, text=HOSTILE, sent="web-1#1")])
        html_out = panel(threads=[t], counts={"plan.md": 1}, thread="c1")
        self.assertNotIn(HOSTILE, html_out)
        self.assertNotIn("<script", html_out)
        self.assertNotIn("</script>", html_out)
        attr = re.search(r'data-threads="([^"]*)"', html_out)
        self.assertIsNotNone(attr)
        self.assertNotIn("<", attr.group(1))
        self.assertNotIn(">", attr.group(1))
        self.assertIn("&lt;script&gt;", attr.group(1))
        self.assertGreaterEqual(html_out.count("&lt;script&gt;"), 3)

    def test_a_post_carries_its_raw_text_escaped_for_edit(self):
        """Edit fills the box from data-text: the note as written, not the rendered Markdown."""
        raw = 'a "quote"\n<tag> & **not bold**'
        html_out = str(threads_list("ada", "plan.md", "abc", [thr(posts=[post(text=raw, sent=None)])]))
        attr = re.search(r'data-text="([^"]*)"', html_out)
        self.assertIsNotNone(attr)
        self.assertNotIn("<", attr.group(1))
        self.assertNotIn(">", attr.group(1))
        self.assertNotIn('"', attr.group(1))
        self.assertEqual(html.unescape(attr.group(1)), raw)
        self.assertIn('class="post unsent" data-pid="p1" data-text="', html_out)
        self.assertIn("**not bold**", attr.group(1))
        self.assertNotIn(raw, html_out)

    def test_chat_feed_chips_for_comments_answered_and_opened(self):
        """💬 chips, and a comment-only turn (empty shown text) has no empty bubble."""
        chat = {"id": "web-1", "state": "idle", "turns": [
            {"role": "user", "ts": TS, "content": "look", "shown": "look", "edits": ["plan.md"],
             "comments": [{"id": "c7", "doc": "plan.md"}, {"id": "c8", "doc": 'a"b.md'}]},
            {"role": "assistant", "ts": "2026-10-20T15:05:03", "content": "done",
             "docs": [{"path": "plan.md", "created": False}],
             "answered": [{"id": "c7", "doc": "plan.md"}],
             "opened": [{"id": "c9", "doc": "notes.md"}]},
            {"role": "user", "ts": "2026-10-20T15:06:03", "content": "COMMENT BLOCK not shown", "shown": "",
             "comments": [{"id": "c3", "doc": "plan.md"}]},
        ]}
        feed = str(chat_feed("ada", chat, []))
        edited = 'class="editchip" href="?doc=plan.md" data-open-doc="plan.md">✎ edited plan.md</a>'
        comment = ('class="commentchip" href="?doc=plan.md&amp;thread=c7" data-open-doc="plan.md" '
                   'data-open-thread="c7">💬 c7</a>')
        self.assertIn(edited, feed)
        self.assertIn(comment, feed)
        self.assertLess(feed.index(edited), feed.index(comment))
        self.assertIn('href="?doc=a%22b.md&amp;thread=c8" data-open-doc="a&quot;b.md" data-open-thread="c8"', feed)
        reply = feed.split('data-k="a1"', 1)[1].split("data-k=", 1)[0]
        self.assertIn('class="doccard"', reply)
        self.assertIn('class="commentchip" href="?doc=plan.md&amp;thread=c7" data-open-doc="plan.md" '
                      'data-open-thread="c7">💬 answered c7</a>', reply)
        self.assertIn('class="commentchip" href="?doc=notes.md&amp;thread=c9" data-open-doc="notes.md" '
                      'data-open-thread="c9">💬 opened c9</a>', reply)
        self.assertLess(reply.index('class="doccard"'), reply.index("💬 answered c7"))
        self.assertLess(reply.index("💬 answered c7"), reply.index("💬 opened c9"))
        only = feed.split('data-k="u2"', 1)[1].split("data-k=", 1)[0]
        self.assertIn('class="commentchip" href="?doc=plan.md&amp;thread=c3" data-open-doc="plan.md" '
                      'data-open-thread="c3">💬 c3</a>', only)
        self.assertNotIn("<p", only)
        self.assertNotIn('class="wrap"', only)
        self.assertNotIn("COMMENT BLOCK", only)

    def test_place_notes_and_second_quotes_for_every_how(self):
        """Every place.how, null, absent key, non-decodable place, truncation and artifact output."""
        cases = [
            ("rewritten", "This text changed. In its place there is now:", "new words here"),
            ("removed", "This text was removed. It was next to:", "paragraph after the cut"),
            ("near", "This text or the text around it changed. Approximate place:", "neighbouring paragraph"),
            ("future-kind", "This text or the text around it changed. Approximate place:", "unknown how falls back to near"),
        ]
        for how, note, now in cases:
            with self.subTest(how=how):
                t = thr(sha="old")
                t["place"] = {"how": how, "exact": now, "prefix": "", "suffix": "", "start": 0}
                out = str(threads_list("ada", "plan.md", "new", [t]))
                self.assertIn("<q>quoted line</q>", out)
                near = ' data-near="This text or the text around it changed. Approximate place:"' if how == "rewritten" else ""
                self.assertIn(f'<p class="dim place-note"{near}>{note}</p><q class="place-quote">{now}</q>', out)
                self.assertNotIn("data-detached-note", out)
                self.assertNotIn("the document changed since this comment", out)

        same = thr(sha="old")
        same["place"] = {"how": "same", "exact": "quoted line", "prefix": "pre", "suffix": "suf", "start": 4}
        same_moved = str(threads_list("ada", "plan.md", "new", [same]))
        self.assertIn("<q>quoted line</q>", same_moved)
        self.assertIn('<p class="dim place-note" hidden data-near="This text or the text around it changed. Approximate place:"></p>',
                      same_moved)
        self.assertNotIn("place-quote", same_moved)
        self.assertNotIn("data-detached-note", same_moved)
        self.assertIn('<p class="dim">the document changed since this comment</p>', same_moved)
        same_unchanged = str(threads_list("ada", "plan.md", "old", [same]))
        self.assertNotIn("the document changed since this comment", same_unchanged)

        gone = thr(sha="old")
        gone["place"] = None
        gone_out = str(threads_list("ada", "plan.md", "new", [gone]))
        self.assertIn('class="thread detached" id="thread-c1"', gone_out)
        self.assertIn("<q>quoted line</q>", gone_out)
        self.assertIn('<p class="dim detached">text no longer in the document</p>', gone_out)
        self.assertNotIn("hidden data-detached-note", gone_out)
        self.assertNotIn("data-detached-note", gone_out)
        self.assertNotIn("the document changed since this comment", gone_out)

        # Undecodable place behaves like absent key.
        for bad in ("bad", {}, {"how": "rewritten"}):
            t_bad = thr(sha="old")
            t_bad["place"] = bad
            bad_out = str(threads_list("ada", "plan.md", "new", [t_bad]))
            self.assertIn('hidden data-detached-note>text no longer in the document</p>', bad_out)
            self.assertIn('<p class="dim">the document changed since this comment</p>', bad_out)

        # Long place.exact is cut at 300 characters like anchor.exact.
        long_place = thr()
        long_place["place"] = {"how": "rewritten", "exact": "r" * 301, "prefix": "", "suffix": "", "start": 0}
        cut = str(threads_list("ada", "plan.md", "abc", [long_place]))
        self.assertIn('<q class="place-quote">' + ("r" * 300) + "…</q>", cut)
        self.assertNotIn("r" * 301, cut)

        # Artifacts without place keep identical output.
        art = str(threads_list("ada", "notes/artifacts/demo/", "v2", [thr(sha="v1")]))
        self.assertIn('hidden data-detached-note>text no longer in the document</p>', art)
        self.assertIn('<p class="dim">the artifact changed since this comment</p>', art)
        moved = thr(sha="v1")
        moved["place"] = {"how": "near", "exact": "85", "prefix": "", "suffix": "", "start": 0}
        moved = str(threads_list("ada", "notes/artifacts/demo/", "v2", [moved]))
        self.assertIn("The page did not show this text as it was. Approximate place:", moved)
        self.assertNotIn("changed", moved)                     # another month of the page is no change

    def test_place_in_data_threads_and_doc_annotations(self):
        """data-threads includes place when present; pop-out data-doc-annotations follows the place contract."""
        t_absent = thr(id="c1")
        t_same = {**thr(id="c2"), "place": {"how": "same", "exact": "same now", "prefix": "p", "suffix": "s", "start": 10}}
        t_rew = {**thr(id="c3"), "place": {"how": "rewritten", "exact": "rew now", "prefix": "p2", "suffix": "s2", "start": 20}}
        t_rem = {**thr(id="c4"), "place": {"how": "removed", "exact": "rem now", "prefix": "p3", "suffix": "s3", "start": 30}}
        t_near = {**thr(id="c5"), "place": {"how": "near", "exact": "near now", "prefix": "p4", "suffix": "s4", "start": 40}}
        t_unk = {**thr(id="c6"), "place": {"how": "shifted", "exact": "unk now", "prefix": "p5", "suffix": "s5", "start": 50}}
        t_null = {**thr(id="c7"), "place": None}
        t_res = {**thr(id="c8", state="resolved"), "place": {"how": "same", "exact": "done", "prefix": "", "suffix": "", "start": 60}}
        t_bad = {**thr(id="c9"), "place": "not-an-object"}
        all_threads = [t_absent, t_same, t_rew, t_rem, t_near, t_unk, t_null, t_res, t_bad]

        drawer = panel(threads=all_threads)
        m = re.search(r'data-threads="([^"]*)"', drawer)
        self.assertIsNotNone(m)
        dt = json.loads(html.unescape(m.group(1)))
        by_id = {row["id"]: row for row in dt}
        self.assertNotIn("place", by_id["c1"])
        self.assertEqual(by_id["c2"]["place"], t_same["place"])
        self.assertIsNone(by_id["c7"]["place"])
        self.assertIn("place", by_id["c7"])

        popout = str(_document_view("ada", "plan.md", "Hello\n", "abc", threads=all_threads, popout=True))
        am = re.search(r'data-doc-annotations="([^"]*)"', popout)
        self.assertIsNotNone(am)
        ann = json.loads(html.unescape(am.group(1)))["threads"]
        self.assertEqual(ann, [
            {"id": "c1", "exact": "quoted line", "prefix": "pre", "suffix": "suf"},
            {"id": "c2", "exact": "same now", "prefix": "p", "suffix": "s", "start": 10},
            {"id": "c3", "exact": "rew now", "prefix": "p2", "suffix": "s2", "start": 20},
            {"id": "c4", "exact": "rem now", "prefix": "p3", "suffix": "s3", "start": 30, "loose": True},
            {"id": "c5", "exact": "near now", "prefix": "p4", "suffix": "s4", "start": 40, "loose": True},
            {"id": "c6", "exact": "unk now", "prefix": "p5", "suffix": "s5", "start": 50, "loose": True},
            {"id": "c9", "exact": "quoted line", "prefix": "pre", "suffix": "suf"},
        ])

    def test_hostile_place_text_never_appears_unescaped(self):
        t = thr()
        t["place"] = {"how": "rewritten", "exact": HOSTILE, "prefix": HOSTILE, "suffix": HOSTILE, "start": 0}
        for out in (
            panel(threads=[t]),
            str(_document_view("ada", "plan.md", "Hello\n", "abc", threads=[t], popout=True)),
        ):
            self.assertNotIn(HOSTILE, out)
            self.assertNotIn("<script", out)
            self.assertNotIn("</script>", out)
            self.assertIn("&lt;script&gt;", out)
