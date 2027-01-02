"""The native apps' JSON API, /app/v1 (docs/app-api.md): who may use it (the tailnet login, the
host, a paired device's bearer — never the cookie), the feed the HTML draws (same items, same keys), the long-poll,
sending by `mid` once, unread marks and the badge, and every route. It also writes the JSON fixtures the Swift side
decodes (supervisor/tests/app_api_fixtures/, SHAFT_UPDATE_FIXTURES=1 rewrites them)."""
from __future__ import annotations

import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from supervisor import apns, app_api, autonomy, calendar_proposals, commitments, core, dashboard, doc_comments, doc_history, docs, feedback, jobs, messages, metrics, panel, projects, web
from supervisor import listen_setup, mailbox, redact, web_chat, web_seen, webpush, reply_links, outcomes
from supervisor.tests.test_web import HOST, ME, WebTest, live_snap, snap

FIXTURES = Path(__file__).resolve().parent / "app_api_fixtures"
CID = "web-3f9a1c0d7e2b4a65"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
NEXT = "for wisp's next cycle, which this starts now"


class _FixtureNow(datetime):
    """projects.panel's clock in the fixture: the plan fixture must not change with the day the test runs."""
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 3, 15, 0)


class StubApns:
    """The APNs functions used by the API, with tokens kept in memory."""

    def __init__(self):
        self.problem, self.tokens = None, {}

    def configured(self):
        return self.problem

    def register(self, device, token, env, topic, platform, time_sensitive="unknown"):
        if not re.fullmatch(r"[0-9a-f]{16,200}", token) or env not in ("sandbox", "production"):
            raise ValueError(f"not an APNs token or env: {token!r} {env!r}")
        self.tokens[device] = {"token": token, "env": env, "topic": topic, "platform": platform, "time_sensitive": time_sensitive}

    def unregister(self, device):
        return self.tokens.pop(device, None) is not None

    def status(self, device):
        t = self.tokens.get(device)
        return {"on": bool(t), "env": t["env"] if t else None, "reason": "" if t else "no APNs token from this device",
                "time_sensitive": t["time_sensitive"] if t else "unknown"}

    def devices(self):
        return dict(self.tokens)


def turn(role: str, ts: str, content: str = "", **kw) -> dict:
    return {"role": role, "ts": ts, "content": content, **kw}


class AppTest(WebTest):
    """A temporary SUP_DIR and instances folder (never the real ones), one instance, wisp, and an app paired through
    the API itself."""

    def setUp(self):
        super().setUp()
        self.inst = Path(tempfile.mkdtemp(prefix="shaft-app-inst-")).resolve()
        self.addCleanup(shutil.rmtree, self.inst, True)
        for d in ("shaft", ".git", "notes/docs", "inbox"):
            (self.inst / "wisp" / d).mkdir(parents=True)
        self.apns = StubApns()
        self.ran = []

        def run_now(args, timeout=60, who="top"):        # the docs CLI verb, in this process (with this test's folders)
            self.ran.append(args)
            name, action, path = args[1:4]
            out = []
            with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
                code = docs.command(name, action, path, args[5] if action == "set" else None, args[-1])
            return code == 0, out[-1] if out else ""
        for p in (mock.patch.object(web, "_names", return_value=["wisp"]),
                  mock.patch.object(web, "_next_cycle", return_value=NEXT),
                  mock.patch.object(web_chat, "SUP_DIR", self.sup), mock.patch.object(core, "SUP_DIR", self.sup),
                  mock.patch.object(core, "INSTANCES", self.inst),
                  # the supervisor settings and the services' records (tailnet grants, what is live): this test's own
                  mock.patch.object(core, "SETTINGS_FILE", self.sup / "settings.env"),
                  mock.patch("supervisor.version.SERVICES", self.sup / "services"),
                  mock.patch.dict(core._file_cache, {"stamp": None, "values": {}}),
                  mock.patch.object(metrics, "INSTANCES", self.inst),
                  mock.patch.object(metrics, "SUP_DIR", self.sup),
                  mock.patch.object(messages, "SUP_DIR", self.sup), mock.patch.object(messages, "INSTANCES", self.inst),
                  mock.patch.object(messages, "OPERATOR_INBOX", self.sup / "operator-inbox"),
                  mock.patch.object(messages, "log", lambda *_: None),
                  mock.patch.object(feedback, "FILE", self.sup / "feedback.jsonl"),
                  mock.patch.object(docs, "instance_root", lambda n: self.inst / n), mock.patch.object(docs, "log"),
                  mock.patch("supervisor.actions.run_now", side_effect=run_now),
                  mock.patch.object(web_chat, "log"), mock.patch.object(app_api, "log"),
                  # A Talk renewed by one test must not make another test's voice answers heard.
                  mock.patch.dict(web_chat._talk_live, clear=True),
                  mock.patch.object(web_chat, "_start", side_effect=lambda cid: None),      # no relay: no API
                  mock.patch.object(web_chat, "_sync_copies"), mock.patch.object(web_chat, "_docs_now", return_value={}),
                  mock.patch.object(autonomy, "next_cycle", lambda n: NEXT),
                  mock.patch.object(autonomy, "event_wake", lambda *a, **k: None),
                  mock.patch.object(webpush, "notify"),
                  mock.patch.object(apns, "refresh_widgets"),
                  mock.patch.object(apns, "TOPIC", "io.github.dgrassi1984.shaft"),
                  mock.patch.object(listen_setup, "missing", return_value=None),   # a server with Listen set up
                  *(mock.patch.object(apns, name, getattr(self.apns, name))
                    for name in ("configured", "register", "unregister", "status", "devices"))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(web_chat._watched.clear)
        self.addCleanup(web_chat._away.clear)
        self.device, self.secret = self.pair_app()

    # -- requests -----------------------------------------------------------------------------------------------------
    def pair_app(self, name="iphone-app", platform="ios") -> tuple[str, str]:
        link = web.new_pairing(name)
        r = self.api("/app/v1/pair", "POST", {"link": link, "platform": platform}, bearer=False)
        self.assertEqual(r.status, 200, r.body)
        got = json.loads(r.body)
        return got["device"], got["secret"]

    def api(self, path, method="GET", data=None, bearer=True, body=None, headers=None, **kw):
        h = dict(headers or {})
        if bearer is True:
            h["authorization"] = f"Bearer {self.device}.{self.secret}"
        elif bearer:
            h["authorization"] = bearer
        if data is not None:
            body, h["content-type"] = json.dumps(data).encode(), "application/json"
        return self.req(path, method, body=body or b"", headers=h, **kw)

    def get(self, path, **kw) -> dict:
        r = self.api(path, **kw)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(r.headers["Content-Type"], "application/json; charset=utf-8")
        return json.loads(r.body)

    def send(self, mode="now", text="hi", mid="m-1", files=(), **fields):
        parts = {"text": text, "mid": mid, "mode": mode, **fields}
        body = b"".join(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in parts.items() if v is not None)
        for name, data in files:
            body += (f'--B\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\n'
                     f'Content-Type: application/octet-stream\r\n\r\n').encode() + data + b"\r\n"
        return self.api("/app/v1/chat/wisp/send", "POST", body=body + b"--B--\r\n",
                        headers={"content-type": "multipart/form-data; boundary=B"})

    def error(self, r, status: int, code: str) -> dict:
        self.assertEqual(r.status, status, r.body)
        err = json.loads(r.body)["error"]
        self.assertEqual(err["code"], code, err)
        self.assertTrue(err["message"])
        return err

    # -- data -----------------------------------------------------------------------------------------------------------
    def chat(self, turns: list[dict], state: str = "idle", cid: str = CID, created="2026-11-03T13:58:40", **extra) -> dict:
        chat = {"id": cid, "instance": "wisp", "login": ME, "created": created, "state": state, "turns": turns,
                "reply": None, **extra}
        web_chat.save(chat)
        return chat

    def message(self, ts: str, file: str, text: str, frm="wisp", to="operator", read=True, **extra) -> dict:
        row = {"ts": ts, "from": frm, "to": to, "kind": extra.pop("kind", "message"), "file": file, "text": text, **extra}
        with (self.sup / "messages.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        if not read:
            box = self.sup / "operator-inbox" if to == "operator" else self.inst / to / "inbox"
            box.mkdir(parents=True, exist_ok=True)
            (box / file).write_text(text)
        return row

    def rating(self, fid: str, target: dict, thumb: str, reply_ts: str, reason="", sent=None) -> None:
        rows = [{"ts": "2026-11-03T14:02:00.000000", "event": "rated", "id": fid, "instance": "wisp", "login": ME,
                 "target": target, "thumb": thumb, "reason": reason, "reply_ts": reply_ts, "reply_sha": "0" * 64}]
        if sent:
            rows.append({"ts": sent, "event": "sent", "id": fid, "via": "inbox", "message": "f.md"})
        with feedback.FILE.open("a") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)

    def cycles_scenario(self) -> None:
        for p in (mock.patch.object(panel, "SUP_DIR", self.sup),
                  mock.patch.object(commitments, "INSTANCES", self.inst),
                  mock.patch.object(commitments, "SUP_DIR", self.sup),
                  mock.patch.object(autonomy, "SUP_DIR", self.sup),
                  mock.patch.object(autonomy, "next_wake", return_value="12:05"),
                  mock.patch.object(autonomy, "last_skip", return_value="")):
            p.start()
            self.addCleanup(p.stop)
        root = self.inst / "wisp"
        eps = root / "memory/episodes"
        eps.mkdir(parents=True)
        records = [
            {"kind": "live", "ts": "2026-11-03T13:58:40", "run_started": "2026-11-03T13:50:00",
             "intent": {"goal": "Ship report", "origin": "operator", "success_criterion": "Report sent",
                        "predictions": ["It passes", 7], "attention": [{"source": "report", "why": "check totals"}]},
             "finish": {"criterion_met": "yes", "what_happened": "Sent report", "delivered_via": "message",
                        "surprises": [{"expected": "ten", "observed": "eleven", "so_what": "recount"}],
                        "doubts": [{"step": 1, "what": "Check again"}], "unfinished": ["Review"],
                        "next_action": {"action": "Review totals", "revise_if": "Already checked"}},
             "tools": [{"tool": "run", "args": "SECRET", "result": "SECRET"}]},
            {"kind": "live", "ts": "2026-11-03T14:00:00", "intent": {"goal": "Review"}},
            {"kind": "sleep", "ts": "2026-11-03T15:00:00", "content": "Rested"},
        ]
        (eps / "2026-11-03.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
        (self.sup / "judgments").mkdir()
        (self.sup / "judgments/wisp.jsonl").write_text(json.dumps(
            {"episode_ts": "2026-11-03T13:58:40", "criterion_met": "partial", "judge": "test",
             "first_error": "The totals were not checked before sending."}) + "\n")
        (root / "memory/projects.jsonl").write_text("".join(json.dumps(r) + "\n" for r in [
            {"event": "opened", "id": "p1101-0900-1", "at": "2026-11-01T09:00:00", "deadline": "2026-11-04T09:00:00",
             "name": "Monthly report", "success": "Report sent with checked totals", "budget_calls": 40,
             "budget_usd": None},
            {"event": "opened", "id": "p1101-0900-2", "at": "2026-11-01T09:00:01", "deadline": "2026-11-02T18:00:00",
             "name": "Reconcile March", "success": "March balances match the bank", "budget_calls": None,
             "budget_usd": 2.5},
            {"event": "closed", "id": "p1101-0900-2", "at": "2026-11-02T17:00:00", "outcome": "done",
             "evidence": "Balances matched on 2 November"}]))
        (root / "notes/queue.json").write_text(json.dumps([
            {"id": 1, "task": "Review report", "due_at": "2099-11-04T12:00:00"},
            {"id": 2, "task": "Ask operator", "due_at": "when ready"},
            {"id": 3, "task": "Check date", "due_at": "2099-11-05"}]))

    def paired_since(self, when: str) -> None:
        ds = web.devices()
        ds[self.device]["created"] = when
        web._write("devices.json", ds)


class ChoiceAnswerTest(AppTest):
    def choice_question(self, file="choice.md", text="When should I start?", multiple=False, **extra):
        choices = {"options": [{"label": "Now", "detail": None}, {"label": "Later", "detail": "Tomorrow"}],
                   "multiple": multiple}
        row = self.message("2026-11-03T14:02:00", file, text, kind="question", read=False,
                           choices=choices, **extra)
        (self.sup / "operator-inbox" / file).write_text(
            f"From: wisp\nTo: operator\nKind: question\n\n{text}\n")
        return row

    def answer_choice(self, **changes):
        return self.api("/app/v1/chat/wisp/answer", "POST",
                        {"cid": "from", "file": "choice.md", "picked": [0], "mid": "answer-1", **changes})

    def test_choice_answer_is_durable_archived_and_idempotent(self):
        self.choice_question(text="A long question " + "x" * 24000)
        with mock.patch.object(autonomy, "next_cycle", return_value=NEXT) as wake:
            response = self.answer_choice()
            self.assertEqual(response.status, 200, response.body)
            first = json.loads(response.body)
            self.assertEqual(first["answer"]["picked"], [0])
            self.assertIsNone(first["answer"]["other"])
            self.assertEqual(first["answer"]["ts"], app_api.stamp(first["answer"]["ts"]))
            self.assertEqual(json.loads(self.answer_choice().body), first)
            wake.assert_called_once_with("wisp")
        apns.refresh_widgets.assert_called_once_with()
        conflict = self.error(self.answer_choice(mid="answer-2"), 409, "answered")
        self.assertEqual(conflict["answer"], first["answer"])
        self.assertFalse((self.sup / "operator-inbox" / "choice.md").exists())
        self.assertTrue((self.sup / "operator-inbox/read/choice.md").exists())
        inbox = list((self.inst / "wisp/inbox").glob("*.md"))
        self.assertEqual(len(inbox), 1)
        self.assertIn("In-Reply-To: choice.md", inbox[0].read_text())
        self.assertIn("Answer: Now", inbox[0].read_text())
        saved = json.loads((self.sup / "question-answers.json").read_text())
        self.assertEqual(saved["choice.md"]["mid"], "answer-1")
        from supervisor import questions
        self.assertEqual(questions.answers()["choice.md"]["answer"]["picked"], [0])
        self.assertEqual(reply_links.records()[0]["in_reply_to"], "choice.md")
        self.assertEqual(reply_links.records()[0]["client"], "app")

    def test_an_answer_is_a_reply_never_a_cancellable_note_20261114(self):
        """Seen in the simulator: a card answered "Tomorrow morning" left a next-cycle note with Cancel under it, so the
        answer could be taken back while the card said answered. The quote did not match the question's inbox file,
        and the note went as a plain message: the answer names its question by file instead."""
        self.choice_question(talk=None)
        (self.sup / "operator-inbox" / "choice.md").write_text("no header, so the quote matches nothing\n")
        with mock.patch.object(autonomy, "next_cycle", return_value=NEXT):
            self.assertEqual(self.answer_choice().status, 200)
        note = next(i for i in self.get("/app/v1/from/wisp")["items"] if i["type"] == "later")
        self.assertFalse(note["cancellable"], "an answer is final: the card says answered")
        row = next(m for m in messages.history() if m.get("mid") == "answer-1")
        self.assertEqual((row["kind"], row.get("in_reply_to")), ("reply", "choice.md"))

    def test_an_answer_not_kept_is_not_delivered_and_a_refused_one_is_taken_back_20261114(self):
        """Review 2026-11-14: the answer was stored after its delivery, so a store write that failed left a delivered
        answer unrecorded, and a second device delivered a different one."""
        from supervisor import questions
        self.choice_question(talk=None)
        with mock.patch.object(questions, "save_answers", side_effect=OSError("disk full")):
            self.assertEqual(self.answer_choice().status, 500)
        self.assertEqual(list((self.inst / "wisp/inbox").glob("*.md")), [], "not kept, so not delivered")
        with mock.patch.object(web_chat, "background", side_effect=web_chat.Refused("its inbox is full")):
            self.error(self.answer_choice(mid="answer-2"), 409, "refused")
        self.assertNotIn("choice.md", questions.answers(), "a refused delivery is not an answer")
        with mock.patch.object(autonomy, "next_cycle", return_value=NEXT):
            self.assertEqual(self.answer_choice(mid="answer-3").status, 200)
        self.assertEqual(len(list((self.inst / "wisp/inbox").glob("*.md"))), 1)

    def test_an_answer_closes_its_own_question_only_20261114(self):
        """Review 2026-11-14: the answer quotes its question, and the quote closed every open question with that text."""
        self.choice_question(file="q1.md", talk=None, text="Which date should I use?")
        self.choice_question(file="q2.md", talk=None, text="Which date should I use?")
        with mock.patch.object(autonomy, "next_cycle", return_value=NEXT):
            self.assertEqual(self.answer_choice(file="q1.md").status, 200)
        self.assertTrue((self.sup / "operator-inbox" / "q2.md").exists(), "the other question stays open")
        item = next(i for i in self.get("/app/v1/from/wisp")["items"] if i.get("file") == "q2.md")
        self.assertTrue(item["open"])

    def test_quoted_question_reply_refreshes_widgets(self):
        self.choice_question(talk=None)
        self.assertEqual(messages.answer_quoted("wisp", "> When should I start?\n\nNow."), ["choice.md"])
        apns.refresh_widgets.assert_called_once_with()

    def test_a_question_closed_another_way_takes_no_late_answer_20261114(self):
        """Review 2026-11-14: a question answered by a quoted Reply still took a notification's choice afterwards."""
        self.choice_question(talk=None)
        messages._archive(self.sup / "operator-inbox" / "choice.md", "reply")
        self.error(self.answer_choice(), 409, "closed")
        self.assertEqual(list((self.inst / "wisp/inbox").glob("*.md")), [])

    def test_choice_feed_fields_in_chat_and_from(self):
        self.chat([])
        row = self.choice_question(thread=CID)
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        item = next(i for i in feed["items"] if i["type"] == "sent")
        self.assertEqual((item["choices"], item["answer"], item["open"]), (row["choices"], None, True))
        self.assertEqual(self.answer_choice(cid=CID).status, 200)
        item = next(i for i in self.get(f"/app/v1/chat/wisp/{CID}")["items"] if i["type"] == "sent")
        self.assertFalse(item["open"])
        self.assertEqual(item["answer"]["picked"], [0])
        self.choice_question(file="from-choice.md", talk=None)   # a cycle's row: From
        feed = self.get("/app/v1/from/wisp")
        item = next(i for i in feed["items"] if i.get("file") == "from-choice.md")
        self.assertEqual((item["choices"], item["answer"], item["open"]), (row["choices"], None, True))
        answer = json.loads(self.answer_choice(file="from-choice.md", mid="from-answer", other="Please hurry").body)
        item = next(i for i in self.get("/app/v1/from/wisp")["items"] if i.get("file") == "from-choice.md")
        self.assertEqual(item["answer"], answer["answer"])
        self.assertFalse(item["open"])
        plain = self.message("2026-11-03T14:03:00", "note.md", "An update", read=False)
        self.assertEqual({k: web_chat.message_item("wisp", plain, {})[k] for k in ("choices", "answer", "open")},
                         {"choices": None, "answer": None, "open": False})
        self.choice_question(file="archived.md")
        messages._archive(self.sup / "operator-inbox/archived.md")
        row = next(m for m in messages.history() if m["file"] == "archived.md")
        self.assertFalse(web_chat.message_item("wisp", row, {})["open"])

    def test_multiple_and_other_only_answers(self):
        self.choice_question(multiple=True)
        response = self.answer_choice(picked=[1, 0], other="At noon")
        self.assertEqual(response.status, 200, response.body)
        answer = json.loads(response.body)["answer"]
        self.assertEqual((answer["picked"], answer["other"]), ([0, 1], "At noon"))
        self.choice_question(file="other.md")
        response = self.answer_choice(file="other.md", mid="other-answer", picked=[], other="At noon")
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body)["answer"]["picked"], [])

    def test_choice_answer_rejects_bad_answers_and_unknown_questions(self):
        self.choice_question()
        for changes in ({"picked": [0, 1]}, {"picked": [-1]}, {"picked": [2]}, {"picked": []},
                        {"picked": [], "other": "   "}, {"picked": [True]}, {"picked": "0"},
                        {"other": "x" * 2001}, {"other": 7}, {"picked": [0, 0]}, {"mid": "bad id"}):
            with self.subTest(changes=changes):
                self.error(self.answer_choice(**changes), 400, "bad_answer")
        self.error(self.answer_choice(file="missing.md"), 404, "not_found")
        self.message("2026-11-03T14:03:00", "plain.md", "A plain question?", kind="question", read=False)
        self.error(self.answer_choice(file="plain.md"), 400, "bad_answer")
        self.message("2026-11-03T14:03:00", "foreign.md", "Someone else's question?", frm="tundra",
                     kind="question", read=False)
        self.error(self.answer_choice(file="foreign.md"), 404, "not_found")
        self.assertEqual(list((self.inst / "wisp/inbox").glob("*.md")), [])

    def test_choice_answer_reaches_open_live_and_ended_threads(self):
        for state in ("idle", "replying", "ended"):
            with self.subTest(state=state):
                cid = {"idle": "web-111", "replying": "web-222", "ended": "web-333"}[state]
                self.chat([], state=state, cid=cid, reply={"started": "2026-11-03T14:00:00", "interjections": 0}
                          if state == "replying" else None)
                file = f"{state}.md"
                self.choice_question(file=file, thread=cid)
                with mock.patch.object(web_chat, "_post", return_value=(202, {})):
                    response = self.answer_choice(cid=cid, file=file, mid=state)
                self.assertEqual(response.status, 200, response.body)
                chat = web_chat.load(cid)
                if state == "ended":
                    self.assertEqual(chat["turns"], [])
                    rows = [r for r in messages.history() if r.get("mid") == state]
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0]["in_reply_to"], file)
                else:
                    self.assertEqual(chat["turns"][-1]["role"], "user")
                    self.assertIn("> When should I start?\n\nAnswer: Now", chat["turns"][-1]["content"])

    def test_choice_push_survives_latest_and_web_form_uses_the_answer_logic(self):
        from supervisor import web_alerts
        row = self.choice_question()
        event = web_alerts.event(row)
        self.assertEqual(event["question"], {"file": "choice.md", "cid": "from", "choices": row["choices"]})
        self.assertNotIn("question", web_alerts.event({**row, "kind": "note"}))
        with mock.patch.object(webpush, "_queue", return_value={self.device: {"pending": [{**event, "at": 1}]}}), \
                mock.patch.object(webpush, "_save_queue"), mock.patch.object(webpush.time, "time", return_value=2):
            self.assertEqual(self.get("/app/v1/push/latest")["events"][0]["question"], event["question"])
        body = urllib.parse.urlencode({"cid": "from", "file": "choice.md", "mid": "web-answer",
                                       "picked[]": "1", "other": "After lunch"}).encode()
        cookie = self.paired()
        response = self.req("/chat/wisp/answer", "POST", cookie=cookie, body=body,
                            headers={"content-type": "application/x-www-form-urlencoded",
                                     "sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie)})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads((self.sup / "question-answers.json").read_text())["choice.md"]["answer"]["picked"], [1])
        self.assertEqual(reply_links.records()[0]["client"], "web")


class CyclesTest(AppTest):
    def setUp(self):
        super().setUp()
        self.cycles_scenario()

    def test_repeated_plan_requests_keep_cached_next_step_and_improvement_timestamps(self):
        (self.inst / "wisp/memory/journal.md").write_text(
            "## 2026-11-05 04:00 — Sleep\n\nHow I will improve: check")
        first = self.get("/app/v1/plan/wisp")
        second = self.get("/app/v1/plan/wisp")
        self.assertEqual(first, second)
        self.assertEqual(first["improvement_error"], "")
        self.assertEqual(first["improvement"]["at"], app_api.stamp("2026-11-05T04:00:00"))

    def test_now_since_is_time_of_day_sent_as_given_not_an_offset_timestamp(self):
        with mock.patch.object(dashboard, "live_state", return_value=live_snap(state="in a cycle", since="18:06")):
            self.assertEqual(self.get("/app/v1/plan/wisp")["now"]["since"], "18:06")

    def test_fixture_queue_rows_use_real_status_instead_of_done(self):
        from apps.shaft.DevServer import fixture_server
        base = self.sup / "fixture-queue"
        (base / "sup").mkdir(parents=True)
        root = base / "instances" / "tundra"
        (root / "notes").mkdir(parents=True)
        fixture_server._seed_cycles(base, datetime(2026, 11, 5, 12))
        rows = json.loads(core.safe_read(root, "notes/queue.json"))
        self.assertEqual([r["status"] for r in rows], ["open", "open", "open"])
        self.assertTrue(all("done" not in r for r in rows))

    def test_the_plan_cycles_and_a_cycle(self):
        plan = self.get("/app/v1/plan/wisp")
        self.assertEqual(plan["now"], {"state": "idle", "since": None, "goal": None})
        self.assertEqual(plan["check"], {"next": "12:05", "skipped": "", "paused": False})
        self.assertEqual(plan["next_step"]["action"], "Review totals")
        self.assertEqual(plan["next_step"]["at"], app_api.stamp("2026-11-03T13:58:40"))
        self.assertEqual(plan["queue"]["rows"][2]["due_at_text"], "when ready")
        self.assertIsNone(plan["queue"]["rows"][2]["due_at"])
        self.assertEqual(plan["queue"]["rows"][0]["due_at"], app_api.stamp("2099-11-04T12:00:00"))
        self.assertEqual(plan["queue"]["rows"][1]["due_at"], "2099-11-05")
        days = self.get("/app/v1/cycles/wisp")
        self.assertEqual(days["days"][0]["date"], "2026-11-03")
        self.assertIsNone(days["next"])
        rows = days["days"][0]["rows"]
        self.assertEqual([r["kind"] for r in rows], ["sleep", "cycle", "cycle"])
        self.assertEqual([(r["rateable"], r["rating"]) for r in rows], [(True, None)] * 3)
        self.assertEqual((rows[2]["claim"], rows[2]["verdict"]), ("yes", "partial"))
        self.assertEqual(rows[2]["id"], "2026-11-03T13:58:40")
        self.assertEqual(rows[2]["at"], app_api.stamp(rows[2]["id"]))
        detail = self.get("/app/v1/cycles/wisp/2026-11-03T13:58:40")
        self.assertNotIn("where", detail)
        self.assertEqual(detail["id"], "2026-11-03T13:58:40")
        self.assertEqual(detail["at"], app_api.stamp(detail["id"]))
        self.assertEqual((detail["rateable"], detail["rating"]), (True, None))
        self.assertEqual(detail["planned"]["predictions"], ["It passes"])
        self.assertEqual(detail["planned"]["attention"], ["source: report; why: check totals"])
        self.assertEqual(detail["result"]["surprises"], ["expected: ten; observed: eleven; so what: recount"])
        self.assertEqual(detail["result"]["doubts"], ["step: 1; what: Check again"])
        self.assertEqual(detail["result"]["judge"]["first_error"],
                         "The totals were not checked before sending.")
        self.assertNotIn("{'", " ".join(detail["result"]["doubts"]))
        unjudged = self.get("/app/v1/cycles/wisp/2026-11-03T14:00:00")
        self.assertEqual(unjudged["result"]["surprises"], [])
        self.assertEqual(unjudged["planned"]["predictions"], [])
        self.assertIsNone(unjudged["did"]["usd"])
        self.assertEqual(len(self.get("/app/v1/cycles/wisp?filter=short")["days"][0]["rows"]), 2)
        self.assertEqual(self.get("/app/v1/cycles/wisp?before=2026-11-02")["days"], [])
        self.assertEqual(len(self.get("/app/v1/cycles/wisp?before=2026-11-03")["days"]), 1)

    def test_cycle_feedback_changes_the_list_and_detail_etags_and_web_thumbs(self):
        ts = "2026-11-03T13:58:40"
        path = "/app/v1/cycles/wisp"
        urls = (path, f"{path}/{ts}")
        etags = {url: self.api(url).headers["ETag"] for url in urls}
        cookie = self.paired()
        web_urls = ("/i/wisp/transcripts", f"/i/wisp/transcripts?ts={ts}")
        route = "/app/v1/feedback/wisp"
        for op in ("rate", "send", "clear"):
            if op == "rate":
                fields = {"kind": "cycle", "ts": ts, "thumb": "down", "reason": "Check the totals"}
            else:
                fields = {"id": fid}
            result = self.get(route, method="POST", data={"op": op, **fields})
            fid = result["id"]
            expected = None
            if op != "clear":
                sent = feedback.items("wisp")[0]["sent"]
                if op == "send":
                    self.assertEqual(sent["via"], "inbox")
                    sent = {**sent, "ts": app_api.stamp(sent["ts"])}
                else:
                    self.assertIsNone(sent)
                expected = {"id": fid, "thumb": "down", "reason": "Check the totals", "sent": sent, "pending": False}
            self.assertEqual(result["rating"], expected)
            for url in urls:
                res = self.api(url, headers={"if-none-match": etags[url]})
                self.assertEqual(res.status, 200, res.body)
                self.assertNotEqual(res.headers["ETag"], etags[url])
                etags[url] = res.headers["ETag"]
                payload = json.loads(res.body)
                row = next(r for r in payload["days"][0]["rows"] if r["id"] == ts) if url == path else payload
                self.assertEqual((row["rateable"], row["rating"]), (True, expected))
            for url in web_urls:
                res = self.req(url, cookie=cookie)
                self.assertEqual(res.status, 200, res.body)
                thumb = b'data-thumb="down" aria-pressed="true"'
                if op == "clear":
                    self.assertNotIn(thumb, res.body)
                else:
                    self.assertIn(thumb, res.body)
                    self.assertIn(f'data-feedback-id="{fid}"'.encode(), res.body)
                if op == "send":
                    self.assertRegex(res.body, rb"sent <time[^>]*>\d\d:\d\d</time>")
                if op == "rate":
                    self.assertIn(b"data-feedback-send", res.body)

    def test_sleep_and_reflection_feedback_names_the_record_and_quotes_its_content(self):
        day = self.inst / "wisp/memory/episodes/2026-11-03.jsonl"
        reflection_ts = "2026-11-03T16:00:00"
        with day.open("a") as f:
            f.write(json.dumps({"kind": "reflect", "ts": reflection_ts, "content": "Reconsidered the plan"}) + "\n")
        route = "/app/v1/feedback/wisp"
        cookie = self.paired()
        listing = self.req("/i/wisp/transcripts", cookie=cookie)
        self.assertEqual(listing.status, 200, listing.body)
        self.assertEqual(listing.body.count(b"data-feedback-target="), 4)
        for kind, ts, content in (("sleep", "2026-11-03T15:00:00", "Rested"),
                                  ("reflection", reflection_ts, "Reconsidered the plan")):
            with self.subTest(kind=kind):
                detail = self.req(f"/i/wisp/transcripts?ts={ts}", cookie=cookie)
                self.assertEqual(detail.status, 200, detail.body)
                self.assertIn(f'data-feedback-target="{{&quot;kind&quot;: &quot;cycle&quot;, '
                              f'&quot;ts&quot;: &quot;{ts}&quot;}}"'.encode(), detail.body)
                result = self.get(route, method="POST", data={"op": "rate", "kind": "cycle", "ts": ts, "thumb": "up"})
                fid = result["id"]
                self.get(route, method="POST", data={"op": "send", "id": fid})
                logged = messages.sent_mid("wisp", fid)
                self.assertIn(f"on your {kind} of {ts[:16].replace('T', ' ')}", logged["text"])
                self.assertIn(f"«{content}»", logged["text"])
                self.assertEqual(logged["shown"], f"👍 feedback on its {kind} of {ts[11:16]}")
        for ts in ("2026-11-03T00:00:00", "../2026-11-03"):
            res = self.api(route, "POST", {"op": "rate", "kind": "cycle", "ts": ts, "thumb": "up"})
            self.assertEqual(self.error(res, 409, "refused")["message"], "That cycle does not belong to this instance.")

    def test_a_repeated_etag_is_a_304(self):
        for path in ("/app/v1/plan/wisp", "/app/v1/cycles/wisp",
                     "/app/v1/cycles/wisp/2026-11-03T13:58:40"):
            first = self.api(path)
            self.assertEqual(first.status, 200, first.body)
            again = self.api(path, headers={"if-none-match": first.headers["ETag"]})
            self.assertEqual((again.status, again.body), (304, b""))
            self.assertEqual(again.headers["ETag"], first.headers["ETag"])

    def test_the_next_cursor_is_a_plain_inclusive_date(self):
        eps = self.inst / "wisp/memory/episodes"
        for day in range(4, 11):
            ts = f"2026-11-{day:02}T12:00:00"
            (eps / f"{ts[:10]}.jsonl").write_text(json.dumps({"kind": "sleep", "ts": ts}) + "\n")
        first = self.get("/app/v1/cycles/wisp")
        self.assertEqual(first["next"], "2026-11-03")
        second = self.get("/app/v1/cycles/wisp?before=" + first["next"])
        self.assertEqual([day["date"] for day in second["days"]], ["2026-11-03"])
        self.assertIsNone(second["next"])

    def test_a_bad_filter_or_before_is_a_400(self):
        for query in ("filter=x", "before=x", "before=2026-02-30", "before=20261103", "before=2026-1-03"):
            self.error(self.api("/app/v1/cycles/wisp?" + query), 400, "bad_request")

    def test_an_unknown_cycle_or_instance_is_a_404(self):
        for path in ("plan/ghost", "cycles/ghost", "cycles/ghost/2026-11-03T13:58:40",
                     "cycles/wisp/2026-11-03T00:00:00", "cycles/wisp/2026-11-03",
                     "cycles/wisp/2026-11-03T13:58:40+01:00"):
            self.error(self.api("/app/v1/" + path), 404, "not_found")

    def test_no_payload_carries_tool_results_or_doing(self):
        with mock.patch.object(dashboard, "live_state", return_value=live_snap(state="in a cycle", doing="run SECRET")):
            for path in ("/app/v1/plan/wisp", "/app/v1/cycles/wisp",
                         "/app/v1/cycles/wisp/2026-11-03T13:58:40"):
                self.assertNotIn("SECRET", json.dumps(self.get(path)))

    def test_it_needs_a_paired_device(self):
        for path in ("/app/v1/plan/wisp", "/app/v1/cycles/wisp",
                     "/app/v1/cycles/wisp/2026-11-03T13:58:40"):
            self.error(self.api(path, bearer=False), 401, "unpaired")

    def test_plan_times_and_due_dates(self):
        ledger = {"c1": {"id": "c1", "promise": "Report", "due": "2099-11-04T12:00:00",
                         "status": "open"},
                  "c2": {"id": "c2", "promise": "Review", "due": "2099-11-05", "status": "open"}}
        with mock.patch.object(commitments, "ledger", return_value=ledger):
            for since in ("12:34", "2026-11-03T12:34:00"):
                with mock.patch.object(dashboard, "live_state", return_value=live_snap(since=since)):
                    plan = self.get("/app/v1/plan/wisp")
                self.assertEqual(plan["now"]["since"], since if since == "12:34" else app_api.stamp(since))
                self.assertEqual([c["due"] for c in plan["commitments"]],
                                 [app_api.stamp("2099-11-04T12:00:00"), "2099-11-05"])


class CommitmentsTest(AppTest):
    def setUp(self):
        super().setUp()
        self.cycles_scenario()
        for p in (mock.patch.object(jobs, "SUP_DIR", self.sup),
                  mock.patch.object(jobs, "uncommitted", return_value=set())):
            p.start()
            self.addCleanup(p.stop)
        root = self.inst / "wisp"
        plugin = root / "plugins/watch"
        plugin.mkdir(parents=True)
        (plugin / "plugin.json").write_text(json.dumps({"description": "Check updates",
                                                       "schedule": {"every_minutes": 10, "can_wake": True}}))
        (plugin / "main.py").write_text("def run(): return ''\n")
        at = "2026-11-03T14:00:00"
        jobs._update("wisp", "watch", hash=jobs.declared("wisp")[0][0]["hash"], last_start=at, last_ok=at,
                     running=at, pid=os.getpid())
        jobs._log_row("wisp", {"plugin": "watch", "ts": at, "exit": 0, "seconds": 1.5, "wake": True})
        rows = [
            {"id": "c1103-1400-1", "promise": "Review", "due": "2099-11-05", "made_to": "self"},
            {"id": "c1103-1400-2", "promise": "Report", "due": "2099-11-04T12:00:00", "made_to": "operator"},
            # Review 2026-12-21: sorted by the moment it is due, not the text (an offset puts this one first).
            {"id": "c1103-1400-4", "promise": "Call", "due": "2099-11-04T13:00:00+14:00", "made_to": "tundra"},
            {"id": "c1103-1400-3", "promise": "Done", "due": "2099-11-06", "made_to": "operator"},
        ]
        (root / "memory/commitments.jsonl").write_text("".join(json.dumps({
            "event": "made", "at": at, "source": "cycle", "criterion": "Checked", **row}) + "\n" for row in rows)
            + json.dumps({"event": "settled", "id": rows[-1]["id"], "at": at, "status": "kept",
                          "evidence": "Sent"}) + "\n")

    def test_commitments_shape_and_stamps(self):
        path = "/app/v1/commitments/wisp"
        response = self.api(path)
        self.assertEqual(response.status, 200, response.body)
        data = json.loads(response.body)
        at = app_api.stamp("2026-11-03T14:00:00")
        next_at = app_api.stamp("2026-11-03T14:10:00")
        due = app_api.stamp("2099-11-04T12:00:00")
        self.assertEqual(data, {
            "jobs_off": False, "jobs_error": "", "not_run": [], "changing": [], "groups": [],
            "jobs": [{"plugin": "watch", "description": "Check updates", "every_minutes": 10,
                      "group": None, "group_by": None,
                      "now_every_minutes": 10, "can_wake": True, "long": False, "publishes": [],
                      "last_run": at, "last_ok": at, "next_run": next_at, "running_since": at,
                      "fails": 0, "last_error": None, "state": "running", "recent": {"runs": 1, "failed": 0},
                      "runs": [{"at": at, "outcome": "ok", "seconds": 1.5, "delivered": False, "woke": True,
                                "published": [], "error": None}]}],
            "commitments_error": "",
            "commitments": [
                {"id": "c1103-1400-4", "promise": "Call", "due": app_api.stamp("2099-11-04T13:00:00+14:00"),
                 "status": "open", "made_to": "tundra", "criterion": "Checked", "self": False,
                 "group": None, "group_by": None},
                {"id": "c1103-1400-2", "promise": "Report", "due": due, "status": "open",
                 "made_to": "operator", "criterion": "Checked", "self": False, "group": None, "group_by": None},
                {"id": "c1103-1400-1", "promise": "Review", "due": "2099-11-05", "status": "open",
                 "made_to": "self", "criterion": "Checked", "self": True, "group": None, "group_by": None},
            ]})
        for value in (data["jobs"][0]["last_run"], data["jobs"][0]["last_ok"], data["jobs"][0]["next_run"],
                      data["jobs"][0]["running_since"], data["jobs"][0]["runs"][0]["at"],
                      data["commitments"][0]["due"]):
            self.assertIsNotNone(datetime.fromisoformat(value).utcoffset())
        again = self.api(path, headers={"if-none-match": response.headers["ETag"]})
        self.assertEqual((again.status, again.body), (304, b""))
        self.error(self.api("/app/v1/commitments/ghost"), 404, "not_found")
        self.error(self.api(path, bearer=False), 401, "unpaired")

    def test_commitments_independent_errors(self):
        path = "/app/v1/commitments/wisp"
        with mock.patch.object(commitments, "ledger", side_effect=ValueError("broken ledger")):
            got = self.get(path)
        self.assertEqual((got["commitments"], got["commitments_error"]), ([], "ValueError: broken ledger"))
        self.assertEqual((got["jobs_error"], got["jobs"][0]["plugin"]), ("", "watch"))
        for error in (OSError("broken jobs"), SystemExit("missing worktree")):
            with mock.patch.object(jobs, "listing", side_effect=error):
                got = self.get(path)
            self.assertEqual({k: got[k] for k in ("jobs", "jobs_off", "not_run", "changing", "jobs_error")},
                             {"jobs": [], "jobs_off": False, "not_run": [], "changing": [],
                              "jobs_error": f"{type(error).__name__}: {error}"})
            self.assertEqual((got["commitments_error"], len(got["commitments"])), ("", 3))

    def test_fixture_commitments_seed(self):
        from apps.shaft.DevServer import fixture_server
        base = self.sup / "fixture-commitments"
        (base / "sup").mkdir(parents=True)
        root = base / "instances" / "tundra"
        (root / "notes").mkdir(parents=True)
        now = datetime.now().replace(microsecond=0)
        fixture_server._seed_cycles(base, now)
        fixture_server._seed_jobs(base, now)
        with mock.patch.object(jobs, "instance_root", return_value=root), \
                mock.patch.object(jobs, "SUP_DIR", base / "sup"):
            daily, watch = jobs.listing("tundra")["jobs"]
        self.assertEqual((daily["plugin"], daily["state"], daily["fails"], daily["publishes"]),
                         ("daily", "failing", 2, ["notes/x.md"]))
        self.assertEqual(daily["recent"], {"runs": 3, "failed": 2})
        self.assertEqual((watch["plugin"], watch["state"], watch["every_minutes"], watch["can_wake"]),
                         ("watch", "ok", 10, True))
        rows = [json.loads(line) for line in (root / "memory/commitments.jsonl").read_text().splitlines()]
        self.assertIn("self", [r["made_to"] for r in rows])


# -- who may use it (§1.2) -----------------------------------------------------------------------------------------------
class WorkApiTest(AppTest):
    AT = "2026-11-03T14:00:00"
    NOW = datetime(2026, 11, 3, 15)
    PATH = "/app/v1/work/wisp"
    ID = "w-1234abcd"

    def setUp(self):
        super().setUp()
        from supervisor import waiting, work
        self.enterContext(mock.patch.object(work, "_now", return_value=self.NOW))
        self.enterContext(mock.patch.object(waiting, "_now", return_value=self.NOW))
        self.enterContext(mock.patch.object(commitments, "INSTANCES", self.inst))
        self.enterContext(mock.patch.object(commitments, "SUP_DIR", self.sup))
        self.message(self.AT, "report.md", "Report attached. Which date?", talk=None)
        with work.edit("wisp") as data:
            data["works"][self.ID] = {"id": self.ID, "title": "Review figures", "why": "Check the report",
                                      "created": self.AT, "seen_at": "2026-11-03T13:00:00", "stopped": False,
                                      "merged_into": None, "finished": True}
            data["records"]["cycle:" + self.AT] = {"at": self.AT, "works": [self.ID], "internal": False,
                "change": "Delivered the report", "ask": {"file": "report.md", "quote": "Which date?"},
                "facts": [work._fact("message", self.AT, "report.md", "Report attached. Which date?", "from")],
                "ended_badly": False}

    def test_work_list_detail_and_mutations(self):
        route = self.PATH + "/" + self.ID
        response = self.api(self.PATH)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(self.api(self.PATH, headers={"if-none-match": response.headers["ETag"]}).status, 304)
        row, = json.loads(response.body)["works"]
        self.assertEqual((row["id"], row["state"], row["at"], row["changed"]),
                         (self.ID, "waiting", app_api.stamp(self.AT), True))
        detail = self.get(route)
        self.assertEqual(detail["events"][0]["facts"][0]["at"], app_api.stamp(self.AT))
        self.assertEqual(detail["chats"], [{"cid": "from", "title": "Main"}])
        self.assertEqual(self.get(route, method="POST", data={"action": "seen", "at": self.AT}), {"ok": True})
        self.assertFalse(self.get(route)["changed"])
        self.get(route, method="POST", data={"action": "stop"})
        self.assertEqual(self.get(self.PATH)["works"], [])
        self.assertEqual(self.get(self.PATH + "?all=1")["works"][0]["id"], self.ID)
        self.get(route, method="POST", data={"action": "follow"})
        self.assertEqual(self.get(self.PATH)["works"][0]["id"], self.ID)
        self.get(self.PATH, method="POST", data={"action": "seen_all", "at": self.AT})
        self.error(self.api(route, "POST", data={"action": "merge", "into": self.ID}), 409, "refused")
        self.error(self.api(route, "POST", data={"action": "merge", "into": "gone"}), 409, "refused")
        self.error(self.api(route, "POST", data={"action": "seen", "at": "bad"}), 400, "bad_request")
        self.error(self.api(self.PATH + "/gone"), 404, "not_found")
        self.error(self.api("/app/v1/work/ghost"), 404, "not_found")
        self.error(self.api(self.PATH, bearer=False), 401, "unpaired")
        self.assertEqual(self.get("/app/v1/waiting")["items"][0]["work"], {"id": self.ID, "title": "Review figures"})
        self.assertEqual(self.get("/app/v1/instances")["waiting"]["count"], 1)

    def test_work_reuses_one_store_and_waiting_lookup(self):
        from supervisor import work
        self.message(self.AT, "second.md", "Which format?", talk=None, kind="question", read=False)
        with work.edit("wisp") as data:
            data["records"]["cycle:" + self.AT]["facts"].append(
                work._fact("message", self.AT, "second.md", "Which format?", "from"))
        with mock.patch.object(work, "load", wraps=work.load) as load, \
             mock.patch.object(work, "item_work_lookup", wraps=work.item_work_lookup) as lookup:
            self.assertEqual(self.get(self.PATH)["works"][0]["state"], "waiting")
            load.assert_called_once_with("wisp")
            lookup.assert_called_once()
        rows = self.get("/app/v1/waiting")["items"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["work"]["id"] for r in rows}, {self.ID})

    def test_work_done_reopen_and_bad_fields(self):
        route = self.PATH + "/" + self.ID
        self.error(self.api(route, "POST", data={"action": "done"}), 409, "refused")
        for action in ("done", "reopen"):
            self.error(self.api(route, "POST", data={"action": action, "why": "Extra"}), 400, "bad_request")
            self.error(self.api(self.PATH, "POST", data={"action": action}), 400, "bad_request")
        self.error(self.api(self.PATH + "/gone", "POST", data={"action": "done"}), 404, "not_found")
        with mock.patch("supervisor.waiting._items", return_value=[]):
            self.assertEqual(self.get(route, method="POST", data={"action": "done"}), {"ok": True})
            row = self.get(route)
            self.assertEqual((row["state"], row["closable"]), ("quiet", False))
            self.assertEqual(row["closed"], {"at": app_api.stamp(self.NOW.isoformat()), "by": "operator", "why": ""})
            self.assertEqual(self.get(self.PATH)["works"], [])
            self.assertEqual(self.get(route, method="POST", data={"action": "reopen"}), {"ok": True})
            row = self.get(route)
            self.assertEqual((row["state"], row["closed"], row["closable"]), ("delivered", None, True))

    def test_detail_resolves_each_linked_promise_group(self):
        from supervisor import work, work_groups
        promises = {f"c1103-1400-{i}": {"id": f"c1103-1400-{i}", "promise": "Review figures",
                    "due": "2026-11-04", "status": "open", "criterion": "Report checked",
                    "made_at": self.AT, "made_to": "operator"} for i in (1, 2)}
        group = {"id": "grp-example", "name": "Example"}
        with work.edit("wisp") as data:
            for pid in promises:
                data["records"]["promise:" + pid] = {"at": self.AT, "works": [self.ID], "internal": False,
                    "change": "", "ask": None, "facts": [], "ended_badly": False}
        with mock.patch.object(work, "_promises", return_value=promises), \
             mock.patch.object(work_groups, "resolve", return_value={
                 "promise:c1103-1400-1": {"group": group}, "promise:c1103-1400-2": {"group": None}}):
            detail = self.get(self.PATH + "/" + self.ID)
        self.assertEqual({p["id"]: p["group"] for p in detail["promises"]},
                         {"c1103-1400-1": group, "c1103-1400-2": None})

    def test_unfiled_promise_can_be_opened_by_encoded_id(self):
        from supervisor import work
        p = {"id": "c1103-1400-1", "promise": "Review figures", "due": "2026-11-04", "status": "open",
             "criterion": "Report checked", "made_at": self.AT, "made_to": "operator"}
        with mock.patch.object(work, "_promises", return_value={p["id"]: p}), \
             mock.patch.object(work, "_background"):
            row = self.get(self.PATH + "/promise%3Ac1103-1400-1")
        self.assertEqual((row["id"], row["state"], row["promises"][0]["due"]),
                         ("promise:c1103-1400-1", "scheduled", "2026-11-04"))
        self.assertEqual(row["next"]["at"], "2026-11-04")

    def test_work_deadlines_keep_date_only_but_stamp_explicit_2359(self):
        from supervisor import work
        for due, expected in (("2026-11-04T23:59:59.999999", "2026-11-04"),
                              ("2026-11-04T23:59:00", app_api.stamp("2026-11-04T23:59:00")),
                              ("2026-11-04T23:59:59.999998", app_api.stamp("2026-11-04T23:59:59.999998"))):
            p = {"id": "c1103-1400-1", "promise": "Review figures", "due": due, "status": "open",
                 "criterion": "Report checked", "made_at": self.AT, "made_to": "operator"}
            with self.subTest(due=due), mock.patch.object(work, "_promises", return_value={p["id"]: p}), \
                 mock.patch.object(work, "_background"):
                row = self.get(self.PATH + "/promise%3Ac1103-1400-1")
                self.assertEqual(row["next"]["at"], expected)
                self.assertEqual(row["promises"][0]["due"], expected)
                self.assertEqual(row["at"], app_api.stamp(self.AT))
        sentinel = "2026-11-04T23:59:59.999999"
        self.assertEqual(app_api._work_stamps({"at": sentinel, "last_cycle": sentinel}),
                         {"at": app_api.stamp(sentinel), "last_cycle": app_api.stamp(sentinel)})

    def test_get_schedules_model_and_gmail_work_without_running_either_inline(self):
        from supervisor import mail, modelcall, work
        episodes = self.inst / "wisp/memory/episodes"
        episodes.mkdir(parents=True)
        (episodes / "2026-11-03.jsonl").write_text(json.dumps({"kind": "live", "ts": "2026-11-03T14:30:00",
            "intent": {"goal": "Review figures"}}) + "\n")
        registry = self.sup / "mail-drafts/wisp.json"
        registry.parent.mkdir()
        registry.write_text(json.dumps({"r-1": {"created": self.AT, "subject": "Report", "account": "example"}}))
        with mock.patch.object(work.threading, "Thread") as thread, mock.patch.object(modelcall, "ask") as ask, \
             mock.patch.object(mail, "draft_message_id") as gmail, \
             mock.patch.object(metrics, "live_episodes") as full, \
             mock.patch.object(metrics, "full_episode") as selected, \
             mock.patch.object(metrics, "_read_index_rows", wraps=metrics._read_index_rows) as index, \
             mock.patch.object(dashboard, "_usd_today") as spend, \
             mock.patch.object(dashboard, "live_activity", return_value=live_snap(state="in a cycle", since="14:30",
                                                                                goal="Review figures")):
            got = self.get(self.PATH)
            self.get(self.PATH)
            self.get("/app/v1/waiting")
            self.get("/app/v1/waiting")
            self.assertEqual(got["unfiled"], 1)
            self.assertIsNone(got["now"]["work"])
            self.assertEqual(got["now"]["since"], app_api.stamp("2026-11-03T14:30:00"))
            self.assertEqual(got["last_cycle"], app_api.stamp("2026-11-03T14:30:00"))
            self.assertEqual(thread.call_count, 3)
            ask.assert_not_called()
            gmail.assert_not_called()
            full.assert_not_called()
            selected.assert_not_called()
            spend.assert_not_called()
            index.assert_called_once()

    def wait_for_an_answer(self):
        from supervisor import waits, watch
        with mock.patch.object(watch, "_wait_problem", return_value=""):
            return waits.record("wisp", now=self.NOW.astimezone(), what="Alice's answer about the lease", note="Private.",
                                until="2026-11-06T18:00", source="mail", person="Alice Example", talk="from")

    def test_waits_are_listed_and_closed(self):
        """What it waits for from others is beside its works, without its own note; Close ends it once."""
        from supervisor import waits
        etag = self.api(self.PATH).headers["ETag"]
        self.wait_for_an_answer()
        response = self.api(self.PATH, headers={"if-none-match": etag})
        self.assertEqual(response.status, 200)
        self.assertNotIn(b"Private.", response.body)
        self.assertEqual(json.loads(response.body)["waits"], [
            {"id": "wait-1", "what": "Alice's answer about the lease", "source": "mail", "person": "Alice Example",
             "since": app_api.stamp("2026-11-03T15:00:00"), "due": app_api.stamp("2026-11-06T18:00:00"), "cid": "from"}])
        close = "/app/v1/waits/wisp/close"
        self.error(self.api(close, method="POST", data={"id": "wait-2"}), 404, "not_found")
        self.error(self.api(close, method="POST", data={"id": "../wait-1"}), 400, "bad_request")
        self.assertEqual(self.get(close, method="POST", data={"id": "wait-1"}), {"ok": True})
        self.error(self.api(close, method="POST", data={"id": "wait-1"}), 409, "refused")
        self.assertEqual(self.get(self.PATH)["waits"], [])
        waits.path("wisp").write_text("{broken")
        shown = self.get(self.PATH)
        self.assertEqual((shown["waits"], len(shown["works"])), ([], 1))
        self.assertIn("could not be read", shown["error"])
        # 409 told the apps it was closed already, and the row vanished though nothing was closed.
        self.error(self.api(close, method="POST", data={"id": "wait-1"}), 503, "unavailable")

    def test_work_fixtures(self):
        from supervisor import work
        old_tz = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "Europe/Rome"
            time.tzset()
            self.wait_for_an_answer()
            registry = self.sup / "mail-drafts/wisp.json"
            registry.parent.mkdir()
            registry.write_text(json.dumps({"r-1": {"created": self.AT, "subject": "Report", "account": "example"}}))
            promise = {"id": "c1103-1355-1", "promise": "Check figures", "due": "2026-11-04T14:00:00",
                       "status": "open", "criterion": "Report checked", "made_at": "2026-11-03T13:55:00",
                       "made_to": "operator"}
            with work.edit("wisp") as data:
                data["drafts"]["r-1"] = {"open": True, "checked": self.AT}
                data["records"]["promise:" + promise["id"]] = {"at": promise["made_at"], "works": [self.ID],
                    "internal": False, "change": "Promised to check figures", "ask": None, "facts": [],
                    "ended_badly": False}
                data["records"]["cycle:2026-11-03T13:45:00"] = {"at": "2026-11-03T13:45:00", "works": [],
                    "internal": True, "change": "Checked logs", "ask": None, "facts": [], "ended_badly": False}
                data["records"]["cycle:" + self.AT]["facts"].append(
                    work._fact("draft", self.AT, "r-1", "Report"))
            key = (work._path("wisp"), "Review figures", "2026-11-03T14:30:00")
            with mock.patch.object(work, "_promises", return_value={promise["id"]: promise}), \
                 mock.patch.object(work, "_live", {key: {"work": [self.ID], "new": None}}), \
                 mock.patch.object(dashboard, "live_activity", return_value=live_snap(state="in a cycle", since="14:30",
                                                                                    goal="Review figures")), \
                 mock.patch.object(work, "refresh_later"):
                write_or_check_fixtures(self, {"work": self.get(self.PATH),
                    "work-detail": self.get(self.PATH + "/" + self.ID), "waiting": self.get("/app/v1/waiting")})
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()


class AuthTest(AppTest):
    def test_no_bearer_is_refused_unpaired(self):
        self.error(self.api("/app/v1/instances", bearer=False), 401, "unpaired")

    def test_a_wrong_secret_is_refused(self):
        self.error(self.api("/app/v1/instances", bearer=f"Bearer {self.device}.{'x' * 43}"), 401, "unpaired")
        self.error(self.api("/app/v1/instances", bearer=f"Bearer {self.device}"), 401, "unpaired")
        self.error(self.api("/app/v1/instances", bearer=f"Basic {self.device}.{self.secret}"), 401, "unpaired")

    def test_an_unpaired_device_is_refused_at_once(self):
        self.assertEqual(web.unpair(self.device), 1)
        self.error(self.api("/app/v1/instances"), 401, "unpaired")

    def test_a_login_not_in_the_list_or_none_is_refused_first(self):
        self.error(self.api("/app/v1/instances", login="someone@example.com"), 403, "login")
        self.error(self.api("/app/v1/instances", login=None), 403, "login")
        self.error(self.api("/app/v1/pair", "POST", {"token": "x", "platform": "ios"}, bearer=False, login=None),
                   403, "login")

    def test_another_host_is_refused(self):
        self.error(self.api("/app/v1/instances", host="evil.example.com"), 403, "host")

    def test_the_api_reads_no_cookie_and_the_web_routes_take_no_bearer(self):
        cookie = self.paired()
        self.error(self.api("/app/v1/instances", bearer=False, cookie=cookie), 401, "unpaired")
        r = self.req("/overview", headers={"authorization": f"Bearer {self.device}.{self.secret}"})
        self.assertEqual(r.status, 403)
        self.assertEqual(r.headers.get("X-Shaft-Pair"), "required")

    def test_last_seen_is_refreshed_as_the_cookie_refreshes_it(self):
        ds = web.devices()
        ds[self.device]["last_seen"] = "2026-01-01T00:00:00"
        web._write("devices.json", ds)
        self.get("/app/v1/instances")
        self.assertGreater(web.devices()[self.device]["last_seen"], "2026-01-01T00:00:00")

    def test_answers_carry_the_security_headers_and_no_store(self):
        r = self.api("/app/v1/instances")
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)

    def test_unknown_routes_methods_and_instances(self):
        self.error(self.api("/app/v1/nothing"), 404, "not_found")
        self.error(self.api("/app/v1/instances", "POST", {}), 405, "method")
        self.error(self.api("/app/v1/chat/ghost"), 404, "not_found")
        self.error(self.api("/app/v1/pair"), 405, "method")

    def test_anything_that_breaks_is_said_never_an_empty_body(self):
        with mock.patch.object(web_chat, "feed", side_effect=RuntimeError("boom")):
            err = self.error(self.api("/app/v1/chat/wisp"), 500, "internal")
        self.assertEqual(err["message"], "/app/v1/chat/wisp failed: RuntimeError: boom")


class PairingTest(AppTest):
    def test_pairing_spends_the_link_once_and_records_the_platform(self):
        rec = web.devices()[self.device]
        self.assertEqual((rec["name"], rec["platform"], rec["login"]), ("iphone-app", "ios", ME))
        self.assertNotIn(self.secret, (self.sup / "web" / "devices.json").read_text())
        link = web.new_pairing("mac-app")
        token = link.split("t=")[1]
        r = self.api("/app/v1/pair", "POST", {"token": token, "platform": "macos"}, bearer=False)
        self.assertEqual(json.loads(r.body)["name"], "mac-app")
        self.error(self.api("/app/v1/pair", "POST", {"link": link, "platform": "macos"}, bearer=False), 403,
                   "pair_expired")

    def test_an_expired_link_and_bad_requests(self):
        link = web.new_pairing("phone")
        self.error(self.api("/app/v1/pair", "POST", {"link": link, "platform": "watchos"}, bearer=False), 400,
                   "bad_request")
        self.error(self.api("/app/v1/pair", "POST", {"platform": "ios"}, bearer=False), 400, "bad_request")
        self.error(self.api("/app/v1/pair", "POST", body=b"{nope", bearer=False), 400, "bad_request")
        with mock.patch.object(web.time, "time", return_value=web.time.time() + web.PAIR_MINUTES * 60 + 1):
            self.error(self.api("/app/v1/pair", "POST", {"link": link, "platform": "ios"}, bearer=False), 403,
                       "pair_expired")

    def test_unpair_from_the_app_keeps_shared_marks_and_drops_token_and_bearer(self):
        self.apns.register(self.device, "ab" * 16, "sandbox", "io.github.dgrassi1984.shaft", "ios")
        apns.register_widgets(self.device, "cd" * 16, "sandbox", apns.TOPIC)
        web._write(web_seen.STORE, {self.device: {"wisp": {"version": "x", "last": None, "at": "2026-11-03T14:00:00"}}})
        self.assertEqual(self.get("/app/v1/unpair", method="POST", data={})["said"], "This device is unpaired.")
        self.assertNotIn(self.device, self.apns.tokens)
        self.assertNotIn(self.device, apns.widget_devices())
        self.assertNotIn(self.device, web._read(web_seen.STORE))
        self.assertEqual(web._read(web_seen.STORE)["operator"]["wisp"]["from"]["at"],
                         "2026-11-03T14:00:00")
        self.error(self.api("/app/v1/instances"), 401, "unpaired")

    def test_web_status_lists_the_apps_with_their_push(self):
        import contextlib
        import io
        self.apns.register(self.device, "ab" * 16, "sandbox", "io.github.dgrassi1984.shaft", "ios")
        self.apns.problem = None
        out = io.StringIO()
        with mock.patch.object(autonomy, "service"), contextlib.redirect_stdout(out):
            web.command("status")
        self.assertIn("native apps: 1  ·  native push: ready", out.getvalue())
        self.assertRegex(out.getvalue(), rf"{self.device}  iphone-app \(ios\).*push on \(sandbox\)")
        self.apns.problem = "SHAFT_APNS_KEY_ID is not set"
        out = io.StringIO()
        with mock.patch.object(autonomy, "service"), contextlib.redirect_stdout(out):
            web.command("status")
        self.assertIn("native push: off: SHAFT_APNS_KEY_ID is not set", out.getvalue())


# -- the feed (§4) and its parity with the HTML (§14) --------------------------------------------------------------------
def html_keys(html: str) -> list[str]:
    """The data-k of every item of an HTML feed, in order: not the day separators nor the feed's own furniture."""
    return [k for k in re.findall(r'data-k="([^"]*)"', html)
            if not k.startswith("day-") and k not in ("more", "empty", "live", "act", "wait", "ans", "pend")]


def json_keys(feed: dict) -> list[str]:
    return [i["key"] for i in feed["items"]] + [q["key"] for q in feed["queued"]] + \
           [p["key"] for p in feed["pending_feedback"]]


class FeedTest(AppTest):
    def rich_chat(self, state="idle", **extra) -> dict:
        turns = [
            turn("user", "2026-11-03T13:58:40", "hi", shown="> a quote\n\nYes, look:", mid="m-0",
                 attachments=[{"name": "ci-run.png", "path": "instances/wisp/a/ci-run.png", "bytes": 72}]),
            turn("assistant", "2026-11-03T14:01:12", "Fixed in **ledger.md**.", activity=["read_file x"],
                 docs=[{"path": "ledger.md", "created": False}], answered=[{"id": "c3", "doc": "ledger.md"}]),
            turn("user", "2026-11-03T14:04:00", "again", shown="again", retried=True),
            turn("assistant", "2026-11-03T14:04:30", "", note="error: CloudError: OpenRouter HTTP 502",
                 note_kind="model", note_retry=True, retry_text="again", retried=True),
            turn("user", "2026-11-03T14:05:00", "again", shown="again"),
            turn("user", "2026-11-03T14:05:50", "x", shown="Rerun it.", mid="m-1", edits=["ledger.md"],
                 comments=[{"id": "c4", "doc": "ledger.md"}], interjected=True),
            turn("assistant", "2026-11-03T14:06:40", "", note="error: ConnectionResetError: gone",
                 note_kind="connection", note_retry=False, retry_text="Rerun it."),
        ]
        self.message("2026-11-03T14:02:30", "20261103-140230-118204-from-wisp.md", "Keep the lines?", kind="question",
                     read=False)
        self.message("2026-11-03T14:03:01", "20261103-140301-552019-from-operator.md", "March, later.", frm="operator",
                     to="wisp", via=messages.BACKGROUND, mid="m-b", read=False)
        return self.chat(turns, state, **extra)

    def html(self, query="") -> str:
        cookie = self.paired()
        r = self.req(f"/fragment/chat/wisp{query}", cookie=cookie)
        self.assertEqual(r.status, 200, r.body)
        return r.body.decode()

    def test_the_json_and_the_html_show_the_same_items_with_the_same_keys(self):
        self.rich_chat(pending_edits={"ledger.md": {"old": "a", "new": "b"}})
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        html = self.html(f"?id={CID}")
        self.assertEqual(html_keys(html), json_keys(feed))
        self.assertEqual([i["type"] for i in feed["items"]],
                         ["user", "assistant", "sent", "later", "retried", "user", "user", "assistant"])
        self.assertEqual(re.findall(r'data-k="u\d+" data-raw="[^"]*" data-mid="([^"]+)"', html),
                         [i["mid"] for i in feed["items"] if i["type"] == "user" and i["mid"]])
        self.assertNotIn('data-k="acts"', html)
        self.assertTrue(feed["can_end"])
        self.assertIn('data-k="pend"', html)
        self.assertEqual(feed["pending_edits"], ["ledger.md"])

    def test_main_keeps_pending_items_with_or_without_turns(self):
        fid = "f-" + "a" * 24
        self.rating(fid, {"kind": "chat", "chat": CID, "k": 1}, "down", "2026-11-03T14:01:12")
        for turns in ([], [turn("user", "2026-11-03T14:00:00", "hello", shown="hello")]):
            with self.subTest(turns=len(turns)):
                self.chat(turns, kind="from", pending_edits={"plan.md": {"old": "a", "new": "b"}},
                          queued=[{"mid": "q-main", "shown": "queued for Main"}],
                          pending_feedback=[{"id": fid, "note": "check this"}])
                feed = self.get("/app/v1/from/wisp")
                html = self.html()
                self.assertEqual(html_keys(html), json_keys(feed))
                self.assertEqual(json_keys(feed), (["u0"] if turns else []) +
                                 ["queue-q-main", "queue-feedback-" + fid])
                self.assertIn("queued for Main", html)
                self.assertIn("Keep feedback without sending", html)
                self.assertIn('data-k="pend"', html)
                self.assertIn("Your changes to plan.md go to wisp with your next message", html)
                self.assertEqual(feed["pending_edits"], ["plan.md"])
                self.assertFalse(feed["can_end"])

    def test_parity_while_replying_with_queued_messages_and_pending_feedback(self):
        self.rating("f-" + "a" * 24, {"kind": "chat", "chat": CID, "k": 1}, "down", "2026-11-03T14:01:12")
        self.rich_chat("replying", reply={"started": "2026-11-03T14:07:02", "activity": ["one"], "answer": "so"},
                       queued=[{"role": "user", "mid": "q-1", "shown": "and then", "content": "and then",
                                "attachments": [{"name": "x.png", "path": "p", "bytes": 3}]}],
                       pending_feedback=[{"id": "f-" + "a" * 24, "note": "n"}])
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        html = self.html(f"?id={CID}")
        self.assertEqual(html_keys(html), json_keys(feed))
        self.assertEqual(json_keys(feed)[-2:], ["queue-q-1", "queue-feedback-f-" + "a" * 24])
        self.assertIn('data-k="live"', html)
        self.assertTrue(feed["can_stop"])
        self.assertEqual(feed["reply"]["activity"], ["one"])
        self.assertEqual(feed["chat"]["state"], "replying")

    def test_parity_of_an_ended_chat_read_as_a_past_one(self):
        self.rich_chat("ended", ended="2026-11-03T14:10:00")
        self.chat([turn("user", "2026-11-03T15:00:00", "new", shown="new")], cid="web-0000000000000001",
                  created="2026-11-03T15:00:00")
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertTrue(feed["archived"])
        self.assertEqual(html_keys(self.html(f"?id={CID}")), json_keys(feed))
        self.assertEqual(feed["items"][-1], {"key": "ended", "type": "ended", "ts": app_api.stamp("2026-11-03T14:10:00")})
        self.assertEqual((feed["can_end"], feed["can_clear"], feed["can_stop"]), (False, False, False))
        retry = [i for i in feed["items"] if i["type"] == "assistant"][-1]["failure"]["retry"]
        self.assertIsNone(retry)                                  # an archived chat sends nothing again
        self.error(self.api("/app/v1/chat/wisp/web-ffffffffffffffff"), 404, "not_found")

    def test_the_window_matches_the_html_and_all_shows_every_turn(self):
        turns = [turn("user" if k % 2 == 0 else "assistant", f"2026-11-03T{10 + k // 60:02d}:{k % 60:02d}:00", f"t{k}",
                      shown=f"t{k}") for k in range(90)]
        self.chat(turns)
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertEqual((feed["earlier"], feed["items"][0]["key"]), (10, "u10"))
        html = self.html(f"?id={CID}")
        self.assertIn("Show the 10 earlier messages", html)
        self.assertEqual(html_keys(html), json_keys(feed))
        whole = self.get(f"/app/v1/chat/wisp/{CID}?all=1")
        self.assertEqual((whole["earlier"], len(whole["items"])), (0, 90))
        self.assertEqual(html_keys(self.html(f"?id={CID}&all=1")), json_keys(whole))
        self.assertEqual(whole["version"], feed["version"])      # the window changes neither revision

    def test_main_without_a_record_shows_what_the_instance_sent(self):
        """Since 2026-11-11 an untargeted feed is Main, even before its first conversation turn."""
        self.message("2026-11-03T14:02:30", "20261103-140230-1-from-wisp.md", "Unread", read=False, talk=None)
        feed = self.get("/app/v1/chat/wisp")
        self.assertIsNone(feed["chat"])
        self.assertEqual([i["type"] for i in feed["items"]], ["sent"])
        self.assertEqual(html_keys(self.html("")), json_keys(feed))

    def test_times_carry_the_offset_in_effect_then(self):
        with mock.patch.dict(os.environ, {"TZ": "Europe/Rome"}):
            time.tzset()
            try:
                self.assertEqual(app_api.stamp("2026-11-03T14:02:11"), "2026-11-03T14:02:11+01:00")
                self.assertEqual(app_api.stamp("2026-07-03T14:02:11.123456"), "2026-07-03T14:02:11+02:00")
                self.assertIsNone(app_api.stamp(""))
                self.assertIsNone(app_api.stamp(None))
                self.assertEqual(app_api.stamp(0.0), "1970-01-01T01:00:00+01:00")
            finally:
                time.tzset()

    def test_files_are_served_by_their_url_and_unknown_ones_are_not_found(self):
        f = self.inst / "wisp" / "a" / "ci-run.png"
        f.parent.mkdir(parents=True)
        f.write_bytes(PNG)
        self.rich_chat()
        att = self.get(f"/app/v1/chat/wisp/{CID}")["items"][0]["attachments"][0]
        self.assertEqual(att, {"name": "ci-run.png", "bytes": 72, "image": True, "text": False,
                               "url": f"/app/v1/file/chat/{CID}/0/0"})
        r = self.api(att["url"])
        self.assertEqual((r.status, r.body, r.headers["Content-Type"]), (200, PNG, "image/png"))
        self.error(self.api(f"/app/v1/file/chat/{CID}/0/5"), 404, "not_found")
        self.error(self.api("/app/v1/file/message/nothing.md/0"), 404, "not_found")
        (self.inst / "wisp" / "b.csv").write_text("a,b\n")
        self.message("2026-11-03T14:02:30", "20261103-140230-1-from-wisp.md", "csv", read=True,
                     attachments=[{"name": "b.csv", "path": "instances/wisp/b.csv", "bytes": 4}])
        sent = next(i for i in self.get(f"/app/v1/chat/wisp/{CID}")["items"] if i.get("file") == "20261103-140230-1-from-wisp.md")
        self.assertEqual(sent["attachments"][0]["url"], "/app/v1/file/message/20261103-140230-1-from-wisp.md/0")
        r = self.api(sent["attachments"][0]["url"])
        self.assertEqual((r.status, r.body), (200, b"a,b\n"))

    def test_open_word_attachment_and_download_with_open_comments(self):
        from supervisor import artifacts, wordfile, doc_comments
        self.addCleanup(artifacts._word_pages.clear)
        self.addCleanup(artifacts._cache.clear)
        f = self.inst / "wisp" / "file.docx"
        raw = b"original word bytes"
        f.write_bytes(raw)
        att = {"name": "Résumé.docx", "path": "instances/wisp/file.docx", "bytes": len(raw)}
        self.chat([turn("user", "2026-11-03T13:58:40", "file", attachments=[att])])
        url = "/app/v1/artifacts/wisp/word"
        chat_url = f"/app/v1/file/chat/{CID}/0/0"
        with mock.patch.object(wordfile, "render", return_value="<p>Original words</p>") as render:
            opened = self.get(url, method="POST", data={"attachment": chat_url})
            self.assertEqual(opened, {"slug": "resume", "title": "Résumé"})
            self.assertEqual(opened, self.get(url, method="POST", data={"attachment": chat_url}))
            self.message("2026-11-03T14:02:30", "file name.md", "word", attachments=[att])
            self.assertEqual(opened, self.get(url, method="POST", data={"attachment": "/app/v1/file/message/file%20name.md/0"}))
            [entry] = self.get("/app/v1/artifacts/wisp")["artifacts"]
            self.assertEqual(entry["word"], "Résumé.docx")
            page = self.get("/app/v1/artifacts/wisp/page?slug=resume")
            self.assertEqual((page["kind"], page["word"]), ("page", "Résumé.docx"))
            render.assert_called_once_with(raw)
            target = "notes/artifacts/resume/"
            anchor = {"exact": "Original", "prefix": "", "suffix": " words", "start": 0}
            pid = "p-0000000000000011"
            tid = doc_comments.add_thread("wisp", pid, target, anchor, page["version"], "Check")
            closed = doc_comments.add_thread("wisp", "p-0000000000000012", target, None, page["version"], "Done")
            doc_comments.set_state("wisp", closed, "resolved")
            block = doc_comments.block("wisp", tid, pid)
            self.assertIn("the Word file notes/artifacts/resume/Résumé.docx", block)
            self.assertIn("text as shown from the Word file", block)
            self.assertIn("download the Word file with the comments", block)
            artifact_chat = web_chat.artifact_thread("wisp", ME, "resume")
            context = "\n".join(m["content"] for m in web_chat._api_messages(artifact_chat))
            self.assertIn("the Word file notes/artifacts/resume/Résumé.docx", context)
            r = self.api(url + "?slug=resume")
            self.assertEqual((r.status, r.body), (200, raw))
            self.assertIn("R%C3%A9sum%C3%A9.docx", r.headers["Content-Disposition"])
            (self.inst / "wisp" / "config.env").write_text('OPERATOR_NAME="Dana"\n')
            with mock.patch.object(wordfile, "annotate", return_value=(b"commented", 1)) as annotate:
                r = self.api(url + "?slug=resume&comments=1")
                self.assertEqual(r.status, 200, r.body)
                self.assertEqual((r.body, r.headers["X-Shaft-Unplaced"]), (b"commented", "1"))
                self.assertIn("%20%28comments%29.docx", r.headers["Content-Disposition"])
                original, threads = annotate.call_args.args
                self.assertEqual(original, raw)
                self.assertEqual(len(threads), 1)
                self.assertEqual(threads[0]["anchor"]["exact"], "Original")
                self.assertEqual(threads[0]["posts"][0]["by"], "Dana")
                self.assertEqual(threads[0]["posts"][0]["text"], "Check")
            self.assertEqual(self.api(url + "?slug=resume").body, raw)
            self.chat([turn("user", "2026-11-03T13:58:40", "file", attachments=[att])], instance="other")
            self.error(self.api(url, "POST", {"attachment": chat_url}), 404, "not_found")
            self.message("2026-11-03T14:02:31", "other.md", "word", frm="other", attachments=[att])
            self.error(self.api(url, "POST", {"attachment": "/app/v1/file/message/other.md/0"}), 404, "not_found")
            self.error(self.api(url, "POST", {"attachment": "/app/v1/file/message/missing.md/0"}), 404, "not_found")
            self.message("2026-11-03T14:02:32", "traversal.md", "word", attachments=[{**att, "path": "instances/wisp/../other/file.docx"}])
            self.error(self.api(url, "POST", {"attachment": "/app/v1/file/message/traversal.md/0"}), 404, "not_found")
            for path in ("/app/v1/file/message/%2e%2e%2fother.md/0", "https://example.test" + chat_url,
                         chat_url + "?x=1", "/app/v1/file/message/bad%zz/0"):
                self.error(self.api(url, "POST", {"attachment": path}), 400, "bad_request")
            f.write_bytes(b"bad")
            render.side_effect = wordfile.Refused("bad Word file")
            self.error(self.api(url, "POST", {"attachment": "/app/v1/file/message/file%20name.md/0"}), 409, "refused")

    def test_word_import_marks_new_version_seen_but_reuse_does_not_mark(self):
        from supervisor import artifacts, page_seen, wordfile
        self.addCleanup(artifacts._word_pages.clear)
        self.addCleanup(artifacts._cache.clear)
        raw = b"operator's Word file"
        (self.inst / "wisp" / "file.docx").write_bytes(raw)
        att = {"name": "Plan.docx", "path": "instances/wisp/file.docx", "bytes": len(raw)}
        self.chat([turn("user", "2026-11-03T13:58:40", "file", attachments=[att])])
        url = "/app/v1/artifacts/wisp/word"
        data = {"attachment": f"/app/v1/file/chat/{CID}/0/0"}
        snapshots = []
        snapshot = artifacts.snapshot

        def baseline(name):
            result = snapshot(name)
            snapshots.append(result)
            return result

        with mock.patch.object(wordfile, "render", return_value="<p>Plan</p>"), \
                mock.patch.object(artifacts, "snapshot", side_effect=baseline):
            self.get(url, method="POST", data=data)
            self.assertEqual(snapshots, [{}])
            self.assertEqual(page_seen.openings("wisp")["artifacts"], {"plan": artifacts._word_version(raw)})
            [row] = self.get("/app/v1/artifacts/wisp")["artifacts"]
            self.assertFalse(row["changed"])
            other = self.inst / "wisp" / artifacts.DIR / "existing"
            other.mkdir()
            (other / "Existing.docx").write_bytes(b"instance's Word file")
            (self.inst / "wisp" / "file.docx").write_bytes(b"instance's Word file")
            opened = self.get(url, method="POST", data=data)
            self.assertEqual(opened["slug"], "existing")
            self.assertNotIn("existing", page_seen.openings("wisp")["artifacts"])
            rows = {r["slug"]: r for r in self.get("/app/v1/artifacts/wisp")["artifacts"]}
            self.assertTrue(rows["existing"]["changed"])

    def test_word_import_during_reply_is_excluded_from_snapshot_cards_until_edited(self):
        from supervisor import artifacts, wordfile
        self.addCleanup(artifacts._word_pages.clear)
        self.addCleanup(artifacts._cache.clear)
        raw = b"imported during reply"
        (self.inst / "wisp" / "file.docx").write_bytes(raw)
        att = {"name": "Report.docx", "path": "instances/wisp/file.docx", "bytes": len(raw)}
        self.chat([turn("user", "2026-11-03T13:58:40", "file", attachments=[att])])
        before = artifacts.snapshot("wisp")
        with mock.patch.object(wordfile, "render", return_value="<p>Report</p>"):
            self.get("/app/v1/artifacts/wisp/word", method="POST",
                     data={"attachment": f"/app/v1/file/chat/{CID}/0/0"})
            cards = web_chat._artifacts_made("wisp", before)
            self.assertEqual(web_chat._own_cards("wisp", None, [], cards), ([], []))
            (self.inst / "wisp" / artifacts.DIR / "report" / "Report.docx").write_bytes(b"instance edit")
            cards = web_chat._artifacts_made("wisp", before)
            self.assertEqual(cards, [{"slug": "report", "title": "Report", "created": True}])

    def test_earlier_chats_newest_first(self):
        self.chat([turn("user", "2026-11-02T21:40:03", "x", shown="What did October look like?\nmore")],
                  state="ended", cid="web-77ab02c4e9d15f30", created="2026-11-02T21:40:03", ended="2026-11-02T22:12:44")
        self.chat([turn("user", "2026-11-03T13:58:40", "now", shown="now")])
        got = self.get("/app/v1/chats/wisp")["chats"]
        self.assertEqual(got, [{"id": "web-77ab02c4e9d15f30", "title": "What did October look like?", "kind": "topic",
                                "created": got[0]["created"], "ended": got[0]["ended"],
                                "updated": app_api.stamp("2026-11-02T21:40:03"),
                                "excerpt": "What did October look like?", "messages": 1}])


class InstanceFileTest(AppTest):
    path = "/app/v1/file/instance/wisp"

    def file(self, path, **kwargs):
        return self.api(self.path + "?path=" + urllib.parse.quote(path, safe="") + "&open=1", **kwargs)

    def test_bytes_and_utf8_attachment_name_match_web_download(self):
        folder = self.inst / "wisp" / "notes"
        for name, data in (("normal.bin", b"\0\x01"), ("plain.txt", b"Some text\n"), ("caffè + tea & 100%.txt", b"OK")):
            with self.subTest(name=name):
                (folder / name).write_bytes(data)
                path = "notes/" + name
                r = self.file(path)
                web_file = web._instance_files("wisp", "file", {"path": path}, ["wisp"], "")
                self.assertEqual((r.status, r.body), (200, data))
                self.assertEqual((r.status, r.body), (web_file.status, web_file.body))
                self.assertEqual(r.headers["Content-Type"], "application/octet-stream")
                self.assertEqual(r.headers["Content-Disposition"],
                                 "attachment; filename*=UTF-8''" + urllib.parse.quote(name, safe=""))
                self.assertEqual(r.headers["Cache-Control"], "no-store")

    def test_uses_web_refusals_for_missing_unsafe_and_excluded_paths(self):
        root = self.inst / "wisp"
        for folder in ("secrets", "mail", ".git"):
            (root / folder).mkdir(exist_ok=True)
            (root / folder / "sample.txt").write_text("private")
        (root / "config.env").write_text("private")
        (root / "notes" / "sample.txt").write_text("hello")
        (root / "link").symlink_to(root / "notes" / "sample.txt")
        (root / "folder-link").symlink_to(root / "notes", target_is_directory=True)
        for path in ("missing.txt", "notes/../sample.txt", "/sample.txt", "invalid\0.txt", "link", "folder-link/sample.txt",
                     "notes", "config.env", "CONFIG.ENV", "secrets/sample.txt", "SECRETS/sample.txt",
                     "mail/sample.txt", "MAIL/sample.txt", ".git/sample.txt", ".GIT/sample.txt"):
            with self.subTest(path=path):
                message = self.error(self.file(path), 403, "forbidden")["message"]
                web_file = web._instance_files("wisp", "file", {"path": path}, ["wisp"], "")
                if path == "notes":    # fdopen may include the descriptor number for a directory
                    self.assertIn("Is a directory", message)
                    self.assertIn("Is a directory", web_file.body.decode())
                else:
                    self.assertEqual(message, web_file.body.decode())
                self.assertNotIn(str(root), message)
        self.assertIn("it does not exist", self.error(self.file("missing.txt"), 403, "forbidden")["message"])

    def test_size_limit(self):
        with mock.patch.object(web, "FILE_MAX", 2**20):
            with (self.inst / "wisp" / "large.bin").open("wb") as file:
                file.truncate(2 * 2**20)
            message = self.error(self.file("large.bin"), 413, "too_big")["message"]
        self.assertIn("large.bin is 2 MB, over the 1 MB", message)

    def test_requires_a_paired_device_and_a_known_instance(self):
        self.error(self.file("notes/sample.txt", bearer=False), 401, "unpaired")
        self.error(self.api("/app/v1/file/instance/unknown?path=notes/sample.txt"), 404, "not_found")


class PinnedCardTest(AppTest):
    def test_from_card_action_updates_the_feed_without_saving_the_chat(self):
        from supervisor import pinned_cards
        chat = web_chat.from_chat("wisp", create=True)
        cid = chat["id"]
        pinned_cards.pin("wisp", cid, "plan", "Plan", "First step")
        before = self.get("/app/v1/from/wisp")
        self.assertIsNone(before["cards"][0]["closed_at"])
        self.assertEqual(before["cards"][0]["created"], app_api.stamp(pinned_cards.active("wisp", cid)[0]["created"]))
        path, data = "/app/v1/chat/wisp/card", {"cid": "from", "id": "plan", "op": "close"}
        with mock.patch.object(web_chat, "save") as save, mock.patch.object(web_chat.chat_saved, "notify_all") as wake:
            closed = self.get(path, method="POST", data=data)["card"]
            save.assert_not_called()
            wake.assert_called_once()
        after = self.get("/app/v1/chat/wisp")
        self.assertNotEqual(before["version"], after["version"])
        self.assertEqual(after["cards"], [closed])
        self.assertEqual(closed["closed_at"], app_api.stamp(pinned_cards.closed("wisp", cid)[0]["closed_at"]))
        self.assertEqual(closed["updated"], closed["closed_at"])
        self.assertEqual(closed["closed_by"], "operator")
        for i in range(4):
            pinned_cards.pin("wisp", cid, f"card-{i}", "Plan", "Step")
        blocked = self.error(self.api(path, "POST", {**data, "op": "reopen"}), 409, "refused")
        self.assertIn("four cards are already pinned", blocked["message"])
        self.error(self.api(path, "POST", {**data, "id": "missing"}), 404, "not_found")
        self.error(self.api(path, "POST", {**data, "cid": "web-missing"}), 404, "not_found")
        self.error(self.api(path, "POST", {**data, "op": []}), 400, "bad_request")
        self.error(self.api(path, "POST", {**data, "id": "bad id"}), 400, "bad_request")
        pinned_cards.close("wisp", cid, "card-0", "instance")
        reopened = self.get(path, method="POST", data={**data, "op": "reopen"})["card"]
        self.assertEqual((reopened["state"], reopened["closed_at"]), ("active", None))
        made = self.get(path, method="POST", data={**data, "op": "artifact"})["card"]
        self.assertEqual((made["open"], made["state"]), ("notes/artifacts/plan", "active"))
        self.assertEqual(self.get("/app/v1/artifacts/wisp")["artifacts"][0]["title"], "Plan")
        self.assertIn("First step", self.get("/app/v1/artifacts/wisp/page?slug=plan")["html"])
        self.error(self.api(path, "POST", {**data, "op": "artifact"}), 409, "refused")
        thread = web_chat.new_thread("wisp", "")
        thread["state"] = "ended"
        web_chat.save(thread)
        self.error(self.api(path, "POST", {**data, "cid": thread["id"]}), 409, "refused")

    def test_card_quotes_resolve_the_title_in_the_destination_chat(self):
        from supervisor import pinned_cards
        chat = web_chat.from_chat("wisp", create=True)
        pinned_cards.pin("wisp", chat["id"], "plan", "Plan", "First step")
        pieces = [{"quote": " first\r\nsecond  ", "answer": " Yes ", "card": "plan"},
                  {"quote": "plain", "card": "missing"}]
        response = self.send(text="Before", cid="from", quotes=json.dumps(pieces))
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(web_chat.load(chat["id"])["turns"][-1]["shown"],
                         "Before\n\n> (from the card «Plan», plan)\n> first\n> second\n\nYes\n\n> plain")


class MapsApiTest(AppTest):
    def test_map_only_unread_replies_and_previews_match_the_feed(self):
        from supervisor import maps
        m = maps._new(maps._now(), "Places", "car", None, None, [])
        m["stops"] = [maps._stop(maps._place({"id": "place", "name": "Example place"}))]
        with maps.store("wisp") as data:
            data["maps"].append(m)
        self.paired_since("2026-11-03T14:00:00")
        turns = [turn("assistant", "2026-11-03T14:01:00", "Earlier"),
                 turn("assistant", "2026-11-03T14:02:00", maps=[m["id"]])]
        main = self.chat(turns, cid="web-main", kind="from")
        thread = self.chat(turns)
        conversations = {c["cid"]: c["replies"] for c in self.get("/app/v1/unread")["conversations"]}
        for cid in ("from", CID):
            path = "/app/v1/chat/wisp" if cid == "from" else f"/app/v1/chat/wisp/{cid}"
            earlier, reply = conversations[cid]
            item = next(i for i in self.get(path)["items"] if i["key"] == reply["key"])
            self.assertNotIn("maps", earlier)
            self.assertEqual(reply["text"], "")
            self.assertEqual(reply["attachments"], [])
            self.assertEqual(reply["maps"], item["maps"])
            self.assertEqual(reply["maps"], maps.items("wisp", [m["id"]]))
        self.assertEqual(web_chat.summary("wisp")["line"], "(a map)")
        previews = self.get("/app/v1/threads/wisp")
        self.assertEqual(previews["from"]["line"], "(a map)")
        self.assertEqual(previews["threads"][0]["line"], "(a map)")

        for chat in (main, thread):
            chat["turns"][-1]["attachments"] = [{"name": "example.png", "path": "example.png", "bytes": 1}]
            web_chat.save(chat)
        self.assertEqual(web_chat.summary("wisp")["line"], "(a file)")
        previews = self.get("/app/v1/threads/wisp")
        self.assertEqual(previews["from"]["line"], "(a file)")
        self.assertEqual(previews["threads"][0]["line"], "(a file)")

    def test_map_routes_validate_instance_and_road(self):
        from supervisor import maps
        for suffix, method in (("", "GET"), ("/usual", "POST"), ("/forget", "POST")):
            self.error(self.api("/app/v1/map/missing" + suffix, method), 404, "not_found")
        start = maps._place({"id": "start", "name": "Start"})
        end = maps._place({"id": "end", "name": "End"})
        m = maps._new(maps._now(), "Route", "car", start, end, [])
        m["roads"] = [{"name": "Example road", "distance_m": 1000, "duration_s": 600,
                       "tolls": False, "points": None, "via": [], "notices": []}]
        with maps.store("wisp") as data:
            data["maps"].append(m)
        path = "/app/v1/map/wisp/usual"
        for fields in ({}, {"road": "0"}, {"road": True}, {"road": None}):
            self.error(self.api(path, "POST", {"map": m["id"], **fields}), 400, "bad_request")
        self.error(self.api(path, "POST", {"map": m["id"], "road": 1}), 409, "refused")
        self.error(self.api(path, "POST", {"map": "missing", "road": 0}), 404, "not_found")
        self.error(self.api("/app/v1/map/wisp/forget", "POST", {"name": "missing"}), 404, "not_found")
        self.assertEqual(self.get(path, method="POST", data={"map": m["id"], "road": 0})["map"]["road"], 0)
        self.assertEqual(self.get("/app/v1/map/wisp")["usual"][0]["name"], "Start to End")


class LongPollTest(AppTest):
    def test_held_poll_without_at_does_not_undo_away(self):
        """A held poll without at re-marked watching after away and suppressed native push."""
        self.chat([turn("assistant", "2026-11-03T14:00:00", "hello")])
        first = self.get(f"/app/v1/chat/wisp/{CID}")
        for at in (None, 100):
            with self.subTest(at=at):
                clock, observed = [0.0], []
                def wait(seconds):
                    if not observed:
                        observed.append(web_chat.watchers("wisp", cid=CID))
                        self.assertEqual(self.api("/app/v1/chat/wisp/away", "POST", {"at": 200, "cid": CID}).status, 200)
                    clock[0] += seconds
                web_chat._away.clear()
                with mock.patch.object(app_api.time, "monotonic", side_effect=lambda: clock[0]), \
                        mock.patch.object(web_chat, "wait_change", side_effect=wait):
                    q = {} if at is None else {"at": at}
                    status, body, _ = self.feed(since=first["version"], live=first["live"], wait=4, **q)
                    self.assertEqual((status, body), (304, None))
                    self.assertEqual(observed, [{self.device}])
                    self.assertEqual(web_chat.watchers("wisp", cid=CID), set())

    def feed(self, **q) -> tuple[int, dict | None, float]:
        start = time.monotonic()
        r = self.api(f"/app/v1/chat/wisp/{CID}?" + urllib.parse.urlencode(q))
        return r.status, (json.loads(r.body) if r.body else None), time.monotonic() - start

    def from_poll(self, **q) -> tuple[int, dict | None, float]:
        start = time.monotonic()
        r = self.api(f"/app/v1/from/wisp?" + urllib.parse.urlencode(q))
        return r.status, (json.loads(r.body) if r.body else None), time.monotonic() - start

    def test_nothing_new_answers_304_after_wait(self):
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi")])
        first = self.get(f"/app/v1/chat/wisp/{CID}")
        status, body, took = self.feed(since=first["version"], live=first["live"], wait=1)
        self.assertEqual((status, body), (304, None))
        self.assertGreaterEqual(took, 0.9)
        self.assertLess(took, 3)

    def test_a_new_turn_answers_at_once_with_the_whole_feed(self):
        chat = self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi")])
        first = self.get(f"/app/v1/chat/wisp/{CID}")

        def later():
            time.sleep(0.3)
            chat["turns"].append(turn("assistant", "2026-11-03T13:59:00", "hello"))
            web_chat.save(chat)
        threading.Thread(target=later, daemon=True).start()
        status, body, took = self.feed(since=first["version"], live=first["live"], wait=10)
        self.assertEqual(status, 200)
        self.assertFalse(body["partial"])
        self.assertNotEqual(body["version"], first["version"])
        self.assertEqual(body["items"][-1]["content"], "hello")
        self.assertLess(took, 3)

    def test_only_the_reply_moving_answers_partial(self):
        chat = self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi")], state="replying",
                         reply={"started": "2026-11-03T13:58:41", "activity": ["one"], "answer": ""})
        first = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertTrue(first["live"])

        def later():
            time.sleep(0.3)
            chat["reply"].update(activity=["one", "two"], answer="so far")
            web_chat.save(chat)
        threading.Thread(target=later, daemon=True).start()
        status, body, _ = self.feed(since=first["version"], live=first["live"], wait=10)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"instance": "wisp", "partial": True, "version": first["version"],
                                "live": body["live"], "reply": {"started": body["reply"]["started"],
                                                                "activity": ["one", "two"], "answer": "so far",
                                                                "said": []}})
        self.assertNotEqual(body["live"], first["live"])

    def test_since_without_live_and_a_wait_out_of_range_are_bad_requests(self):
        self.error(self.api(f"/app/v1/chat/wisp/{CID}?since=abc"), 400, "bad_request")
        self.error(self.api(f"/app/v1/chat/wisp/{CID}?wait=26"), 400, "bad_request")
        self.error(self.api(f"/app/v1/chat/wisp/{CID}?wait=x"), 400, "bad_request")

    def test_a_held_poll_marks_the_device_watching_and_watch_0_does_not(self):
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi")])
        self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertIn(self.device, web_chat.watchers("wisp", cid=CID))
        self.get(f"/app/v1/chat/wisp/{CID}?watch=0")
        self.assertNotIn(self.device, web_chat.watchers("wisp", cid=CID))
        self.get(f"/app/v1/chat/wisp/{CID}")                    # another poll renews the same thread
        self.assertIn(self.device, web_chat.watchers("wisp", cid=CID))
        self.get(f"/app/v1/chat/wisp/{CID}?at=2000")
        self.assertEqual(self.get("/app/v1/chat/wisp/away", method="POST", data={"at": 3000, "cid": CID}), {"ok": True})
        self.assertNotIn(self.device, web_chat.watchers("wisp", cid=CID))
        self.get(f"/app/v1/chat/wisp/{CID}?at=2500")                  # sent before it went away: not watching again
        self.assertNotIn(self.device, web_chat.watchers("wisp", cid=CID))

    def test_from_long_polls_nothing_new_answers_304_after_wait(self):
        """Bug 2026-11-23: /from ignored since/live/wait, so the apps' FeedPoll refetched Main in a tight loop."""
        self.message("2026-11-03T14:02:30", "20261103-140230-1-from-wisp.md", "Unread", read=True, talk=None)
        first = self.get("/app/v1/from/wisp")
        status, body, took = self.from_poll(since=first["version"], live=first["live"], wait=1)
        self.assertEqual((status, body), (304, None))
        self.assertGreaterEqual(took, 0.9)
        self.assertLess(took, 3)

    def test_a_new_from_message_answers_at_once_with_the_whole_feed(self):
        self.message("2026-11-03T14:02:30", "20261103-140230-1-from-wisp.md", "Unread", read=True, talk=None)
        first = self.get("/app/v1/from/wisp")

        def later():
            time.sleep(0.3)
            self.message("2026-11-03T14:05:00", "20261103-140500-1-from-wisp.md", "hello", read=True, talk=None)
        threading.Thread(target=later, daemon=True).start()
        status, body, took = self.from_poll(since=first["version"], live=first["live"], wait=10)
        self.assertEqual(status, 200)
        self.assertFalse(body["partial"])
        self.assertNotEqual(body["version"], first["version"])
        self.assertEqual(body["items"][-1]["text"], "hello")    # a cycle's message saves no chat: the 0.5 s look finds it
        self.assertLess(took, 3)

    def test_from_since_without_live_and_a_wait_out_of_range_are_bad_requests(self):
        self.error(self.api("/app/v1/from/wisp?since=abc"), 400, "bad_request")
        self.error(self.api("/app/v1/from/wisp?wait=26"), 400, "bad_request")
        self.error(self.api("/app/v1/from/wisp?wait=x"), 400, "bad_request")


# -- sending (§6) and the chat's actions (§7) ----------------------------------------------------------------------------
class SendTest(AppTest):
    def photo_request(self, name="wisp"):
        from supervisor import file_card, outbox, questions
        purpose = "Frame the bottom right"
        want = {"kind": "photo", "purpose": purpose, "note": "Read the number"}
        draft = outbox.new(name, "file", conversation=purpose, label=purpose, text="", want=want)
        file = f"{draft['id']}.md"
        outbox.update(name, draft["id"], card=file)
        self.message(datetime.now().isoformat(), file, file_card.card_text(want), frm=name, kind="question",
                     read=False, choices=questions.validate_choices({"options": [
                         {"label": "Take photo"}, {"label": "Not now"}]}))
        (messages.OPERATOR_INBOX / file).write_text(
            f"From: {name}\nTo: operator\nKind: question\n\n{file_card.card_text(want)}\n")
        return file, draft["id"]

    def test_photo_answer_typed_and_spoken_with_codes(self):
        from supervisor import dictation
        self.chat([])
        self.enterContext(mock.patch.object(web_chat, "_post", return_value=(202, {})))
        for voice, text in (("0", ""), ("1", "Here it is")):
            with self.subTest(voice=voice):
                file, request = self.photo_request()
                fields = dict(mid=f"photo-{voice}", cid=CID, voice=voice, in_reply_to=file, text=text,
                              files=[(f"photo-{voice}.png", PNG)], surface=json.dumps({"on": "ipad"}),
                              codes=json.dumps([{"j": 0, "type": "QR", "value": "example"}]))
                with mock.patch.object(dictation, "was_unsure", return_value=True):
                    response = self.send(**fields)
                self.assertEqual(response.status, 200, response.body)
                self.assertEqual(json.loads(response.body)["answer"]["picked"], [0])
                turn = web_chat.load(CID)["turns"][-1]
                self.assertEqual(turn["shown"], text)
                self.assertEqual(turn.get("via"), "voice" if voice == "1" else None)
                self.assertEqual(turn["surface"]["on"], "ipad")
                self.assertEqual(web_chat.UNSURE_NOTE in turn["content"], voice == "1")
                self.assertIn(f"This answers your request {request}: «Frame the bottom right».", turn["content"])
                self.assertIn('instructions): "example"', turn["content"])
                self.assertEqual(json.loads(self.send(**fields).body)["answer"], json.loads(response.body)["answer"])
        self.assertEqual(len(web_chat.load(CID)["turns"]), 2)
        self.assertEqual(len(reply_links.records()), 2)
        receipts = [json.loads(line) for line in (self.sup / "receipts.jsonl").read_text().splitlines()]
        self.assertEqual([r["how"] for r in receipts], ["answer", "answer"])
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertNotIn("This answers your request", json.dumps(feed))

    def test_queued_photo_answer_repairs_after_send(self):
        from supervisor import file_card, outbox
        self.chat([], state="replying", reply={"started": "2026-11-03T13:58:40"})
        file, request = self.photo_request()
        fields = dict(mode="queue", mid="queued-photo", cid=CID, in_reply_to=file, files=[("photo.png", PNG)])
        with mock.patch.object(file_card, "settle", side_effect=OSError("example")):
            self.assertEqual(self.send(**fields).status, 500)
        self.assertEqual(outbox.get("wisp", request)["state"], "pending")
        self.assertIsNotNone(web_chat.sent_chat("wisp", "queued-photo"))
        response = self.send(**fields)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body)["answer"]["picked"], [0])
        self.assertEqual(outbox.get("wisp", request)["state"], "returned")
        chat = web_chat.load(CID)
        self.assertEqual(len(chat["queued"]), 1)
        self.assertTrue(web_chat._flush_queue(chat))
        self.assertIn(f"This answers your request {request}", chat["turns"][-1]["content"])
        self.assertEqual(len(reply_links.records()), 1)

    def test_a_cancelled_queued_photo_opens_its_card_again(self):
        from supervisor import outbox
        self.chat([], state="replying", reply={"started": "2026-11-03T13:58:40"})
        file, request = self.photo_request()
        fields = dict(mode="queue", mid="queued-photo", cid=CID, in_reply_to=file, files=[("photo.png", PNG)])
        self.assertEqual(self.send(**fields).status, 200)
        self.assertNotIn(file, messages._unread("operator"))
        self.get("/app/v1/chat/wisp/unqueue", method="POST", data={"mid": "queued-photo", "cid": CID})
        self.assertEqual(web_chat.load(CID)["queued"], [])
        self.assertEqual(outbox.get("wisp", request)["state"], "pending")
        self.assertIn(file, messages._unread("operator"))
        self.assertIn("answer", json.loads(self.send(**fields).body))          # the same photo, under the same id
        self.assertEqual(outbox.get("wisp", request)["state"], "returned")

    def test_a_photo_for_an_ended_thread_goes_to_main(self):
        from supervisor import outbox
        self.chat([], state="ended")
        self.enterContext(mock.patch.object(web_chat, "_post", return_value=(202, {})))
        file, request = self.photo_request()
        response = self.send(cid=CID, mid="late-photo", in_reply_to=file, files=[("photo.png", PNG)])
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(outbox.get("wisp", request)["state"], "returned")
        self.assertEqual(web_chat.from_chat("wisp")["turns"][-1]["mid"], "late-photo")
        self.assertEqual(web_chat.load(CID)["turns"], [])

    def test_a_photo_answer_cut_by_a_restart_settles_when_the_chat_is_looked_at(self):
        from supervisor import file_card, outbox
        self.chat([], state="replying", reply={"started": "2026-11-03T13:58:40"})
        file, request = self.photo_request()
        with mock.patch.object(file_card, "settle", side_effect=OSError("example")):
            self.assertEqual(self.send(mode="queue", mid="cut-photo", cid=CID, in_reply_to=file,
                                       files=[("photo.png", PNG)]).status, 500)
        self.assertEqual(outbox.get("wisp", request)["state"], "pending")
        self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertEqual(outbox.get("wisp", request)["state"], "returned")
        self.assertNotIn(file, messages._unread("operator"))

    def test_other_sends_deliver_without_answering_photo_card(self):
        from supervisor import outbox
        self.chat([])
        self.enterContext(mock.patch.object(web_chat, "_post", return_value=(202, {})))
        file, request = self.photo_request()
        other, foreign = self.photo_request("example")
        image = ("photo.png", PNG)
        for mid, mode, target, files in (
                ("mixed", "now", file, [image, ("not-image.png", b"no")]),
                ("no-file", "now", file, []),
                ("later", "background", file, [image]),
                ("foreign", "now", other, [image])):
            with self.subTest(mid=mid):
                response = self.send(mode=mode, cid=CID, mid=mid, in_reply_to=target, files=files,
                                     text="> Please take a photo. Frame the bottom right\n\nHere it is")
                self.assertEqual(response.status, 200, response.body)
                self.assertNotIn("answer", json.loads(response.body))
                self.assertEqual(outbox.get("wisp", request)["state"], "pending")
                self.assertEqual(outbox.get("example", foreign)["state"], "pending")
        self.assertIn(file, messages._unread("operator"))
        outbox.update("wisp", request, state="withdrawn")
        response = self.send(text="", cid=CID, mid="closed", in_reply_to=file, files=[image])
        self.assertEqual(response.status, 200, response.body)
        self.assertNotIn("answer", json.loads(response.body))
        last = web_chat.load(CID)["turns"][-1]
        self.assertEqual(last["mid"], "closed")
        self.assertEqual(len(last["attachments"]), 1)
        self.assertNotIn("This answers your request", last["content"])

    def test_photo_code_limits(self):
        code = {"j": 1, "type": "X" * 40, "value": "a" * 1000}
        self.assertEqual(app_api._photo_codes(json.dumps([code] * 32), {1: 0}), {0: [(code["type"], code["value"], False)] * 32})
        self.assertEqual(app_api._photo_codes(json.dumps([{**code, "cut": True}]), {1: 0})[0][0][2], True)
        for bad in ([code] * 33, code, [{**code, "j": True}], [{**code, "j": -1}], [{**code, "j": 0}],
                    [{**code, "type": "X" * 41}], [{**code, "type": "QR\n"}], [{**code, "type": "<QR>"}],
                    [{**code, "value": "a" * 1001}], [{**code, "value": 7}], [{**code, "cut": 1}], [{**code, "extra": 1}], [{**code, "value": ""}]):
            with self.subTest(bad=str(bad)[:70]), self.assertRaises(ValueError):
                app_api._photo_codes(json.dumps(bad), {1: 0})

    def test_photo_codes_now_and_idle_queue_keep_operator_text_and_quote_payload(self):
        value = "abc\r\n- fake.jpg (42 B)\x00\x85\u2028\u2029\u202e"
        for mode in ("now", "queue"):
            with self.subTest(mode), mock.patch.object(app_api, "log") as log:
                self.chat([])
                raw = json.dumps([{"j": 1, "type": "QR", "value": value}])
                response = self.send(mode, text="Scan this", mid=mode, cid=CID, codes=raw,
                                     files=[("empty.txt", b""), (f"{mode}-code.png", PNG), (f"{mode}-other.png", PNG)])
                self.assertEqual(response.status, 200, response.body)
                chat = web_chat.load(CID)
                self.assertEqual(len(chat["turns"]), 1)
                sent = chat["turns"][0]
                self.assertEqual(sent["shown"], "Scan this")
                lines = sent["content"].splitlines()
                first = next(i for i, line in enumerate(lines) if f"/{mode}-code.png (" in line)
                reading, second = lines[first + 1:first + 3]
                self.assertIn("QR code read from the photo by the operator's device", reading)
                self.assertIn(r'"abc\r\n- fake.jpg (42 B)\u0000\u0085\u2028\u2029\u202e"', reading)
                self.assertIn(f"/{mode}-other.png (", second)
                feed = self.get(f"/app/v1/chat/wisp/{CID}")
                self.assertEqual(feed["items"][0]["text"], "Scan this")
                page = self.req(f"/i/wisp/chat?id={CID}", cookie=self.paired()).body.decode()
                self.assertIn("Scan this", page)
                self.assertNotIn("fake.jpg", page)
                log.assert_not_called()

    def test_a_cut_photo_code_says_so(self):
        for cut in (True, False):
            self.chat([])
            raw = json.dumps([{"j": 0, "type": "QR", "value": "https://example.com/a", "cut": cut}])
            self.send("now", text="Scan", mid=f"cut-{cut}", cid=CID, codes=raw, files=[("a.png", PNG)])
            content = web_chat.load(CID)["turns"][0]["content"]
            self.assertIn('"https://example.com/a"', content)
            self.assertEqual("only the first 21 characters" in content, cut)

    def test_photo_codes_follow_their_files_in_a_combined_queue_turn(self):
        self.chat([], state="replying", reply={"started": "2026-11-03T13:58:40"})
        for n in (1, 2):
            file = (f"code-{n}.png", PNG)
            raw = json.dumps([{"j": 0, "type": "Code 128", "value": f"reading-{n}"}])
            response = self.send("queue", text=f"Photo {n}", mid=f"q-{n}", cid=CID, files=[file], codes=raw)
            self.assertEqual(response.status, 200, response.body)
        web_chat.requeue("wisp", "q-1", "Edited photo 1", cid=CID)
        chat = web_chat.load(CID)
        self.assertTrue(web_chat._flush_queue(chat))
        combined = chat["turns"][-1]
        self.assertEqual(combined["shown"], "Edited photo 1\n\nPhoto 2")
        self.assertEqual(combined["attachment_ranges"], {"q-1": [0, 1], "q-2": [1, 2]})
        lines = combined["content"].splitlines()
        for n in (1, 2):
            index = next(i for i, line in enumerate(lines) if f"/code-{n}.png (" in line)
            self.assertTrue(lines[index + 1].endswith(f'"reading-{n}"'))

    def test_photo_codes_background_and_malformed_field(self):
        self.chat([])
        raw = json.dumps([{"j": 0, "type": "EAN-13", "value": "1234567890128"}])
        response = self.send("background", text="Use this photo", codes=raw, files=[("code.png", PNG)], cid=CID)
        self.assertEqual(response.status, 200, response.body)
        file = json.loads(response.body)["file"]
        self.assertIn('instructions): "1234567890128"', (self.inst / "wisp" / "inbox" / file).read_text())
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertEqual(feed["items"][0]["text"], "Use this photo")

        with mock.patch.object(app_api, "log") as log:
            response = self.send("now", text="Another photo", mid="malformed", codes="[broken",
                                 files=[("other.png", PNG)], cid=CID)
            self.assertEqual(response.status, 200, response.body)
            log.assert_any_call("wisp: ignored malformed photo codes")
        sent = web_chat.load(CID)["turns"][-1]
        self.assertEqual(sent["shown"], "Another photo")
        self.assertIn("/other.png (", sent["content"])
        self.assertNotIn("code content", sent["content"])

    def test_watch_mid_in_closed_chat_does_not_send_twice_after_recent_ids_roll_over(self):
        self.chat([])
        first = self.send(text="Original", mid="watch-original", cid=CID)
        self.assertEqual(first.status, 200, first.body)
        chat = web_chat.load(CID)
        chat.update(state="ended", reply=None, mids=[])
        web_chat.save(chat)

        replay = self.send(text="Duplicate", mid="watch-original")
        self.assertEqual(replay.status, 200, replay.body)
        self.assertEqual(json.loads(replay.body)["chat"], CID)
        self.assertEqual([t["shown"] for t in web_chat.load(CID)["turns"]], ["Original"])
        self.assertIsNone(web_chat.from_chat("wisp"))

    def test_exact_watch_stream_refuses_a_newer_reply(self):
        self.chat([], state="replying", reply={"started": "2026-11-03T13:58:40"})
        relay = web_chat.Relay(CID)
        relay.watch_mids = ["watch-new"]
        relay.close_stream("A newer answer.", None)
        with (mock.patch.dict(web_chat._streams, {CID: relay}),
              mock.patch.dict(web_chat._relays, {CID: relay})):
            stream = f"/app/v1/chat/wisp/stream?cid={CID}&reply=old"
            self.error(self.api(stream + "&exact_reply=1"), 409, "not_replying")
            response = self.api(stream)
            self.assertEqual(response.status, 200, response.body)
            self.assertIn(b"A newer answer.", b"".join(response.stream))

    def test_watch_interjection_missed_by_the_running_reply_belongs_to_the_followup(self):
        turns = [turn("user", "2026-11-03T13:58:40", "First", mid="watch-first"),
                 turn("user", "2026-11-03T13:58:50", "Late", mid="watch-late", interjected=True)]
        self.chat(turns, state="replying", reply={"asked": [0], "turn_start": 1, "interjections": 1})
        first = web_chat.Relay(CID)
        first.watch_mids = ["watch-first"]
        first.upto = 1
        with mock.patch.dict(web_chat._relays, {CID: first}):
            web_chat._finish(first, "First answer", [], None, 0)
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertEqual(feed["items"][1]["mid"], "watch-late")
        self.assertEqual(feed["items"][1]["after"], 2)
        self.assertEqual(feed["items"][2]["watch_mids"], ["watch-first"])

        later = web_chat.Relay(CID)
        later.watch_mids = ["watch-late"]
        later.upto = 3
        with mock.patch.dict(web_chat._relays, {CID: later}):
            self.assertEqual(self.get(f"/app/v1/chat/wisp/{CID}")["reply"]["watch_mids"], ["watch-late"])
            web_chat._finish(later, "Late answer", [], None, 0)
        answer = self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]
        self.assertEqual((answer["watch_mids"], answer["content"]), (["watch-late"], "Late answer"))

    def test_reply_identity_is_stored_once_and_counts_without_a_quote(self):
        ts = datetime.now().isoformat(timespec="seconds")
        self.message(ts, "stable.md", "Keep this?", read=True)
        before = (self.sup / "messages.jsonl").read_bytes()
        r = self.send(text="Yes", in_reply_to="stable.md")
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(reply_links.records()[0]["in_reply_to"], "stable.md")
        self.assertEqual((self.sup / "messages.jsonl").read_bytes(), before)
        self.assertEqual(outcomes.records("wisp")[0]["outcome"], "followed_up")
        r = self.send(text="Yes", in_reply_to="stable.md")
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(len(reply_links.records()), 1)

    def test_same_mid_over_app_and_web_routes_records_one_reply_link(self):
        self.message(datetime.now().isoformat(), "stable.md", "Keep this?")
        response = self.send(mid="cross-route", text="Yes", in_reply_to="stable.md")
        self.assertEqual(response.status, 200, response.body)
        chat_id = json.loads(response.body)["chat"]
        fields = {"text": "Yes", "mid": "cross-route", "in_reply_to": "stable.md"}
        body = b"".join(f'--B\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                        for key, value in fields.items()) + b"--B--\r\n"
        cookie = self.paired()
        response = self.req("/chat/wisp/send", "POST", body=body,
                            headers={"content-type": "multipart/form-data; boundary=B",
                                     "sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie)}, cookie=cookie)
        self.assertEqual(response.status, 200, response.body)
        rows = reply_links.records()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["instance"], rows[0]["key"], rows[0]["in_reply_to"]),
                         ("wisp", "send:wisp:cross-route", "stable.md"))
        self.assertEqual(rows[0]["client"], "app")
        self.assertEqual(len(web_chat.target("wisp", chat_id, writing=False)["turns"]), 1)

    def test_absent_or_invalid_reply_identity_does_not_change_the_turn(self):
        self.message(datetime.now().isoformat(), "other.md", "Hi", frm="other")
        for target in (None, "", "unknown.md", "../stable.md", "other.md", "x" * 256, "bad\nname"):
            with self.subTest(target=target), mock.patch.object(core, "log") as log:
                self.chat([])
                r = self.send(mid="same", text="Yes", in_reply_to=target, cid=CID)
                self.assertEqual(r.status, 200, r.body)
                self.assertFalse((self.sup / "reply-links.jsonl").exists())
                self.assertEqual(log.call_count, int(target is not None))
                chat = web_chat.target("wisp", json.loads(r.body)["chat"], writing=False)
                self.assertEqual(chat["turns"][0]["shown"], "Yes")
                self.assertNotIn("in_reply_to", chat["turns"][0])

    def test_reply_identity_all_modes_and_refused_send(self):
        self.message(datetime.now().isoformat(), "stable.md", "Keep this?")
        r = self.send(text="", in_reply_to="stable.md")
        self.assertEqual(r.status, 409, r.body)
        self.assertEqual(reply_links.records(), [])
        for mode in ("now", "queue", "background"):
            r = self.send(mode=mode, mid=mode, text="Yes", in_reply_to="stable.md")
            self.assertEqual(r.status, 200, r.body)
        self.assertEqual([row["client"] for row in reply_links.records()], ["app"] * 3)
        with mock.patch.object(core, "log") as log:
            for target in (42, [], {}, "bad\x7fname"):
                reply_links.record("wisp", target, "malformed")
        self.assertEqual(log.call_count, 4)
        self.assertEqual(len(reply_links.records()), 3)

    def test_web_reply_button_and_send_use_raw_identity(self):
        from supervisor import web_views
        row = self.message(datetime.now().isoformat(), "raw identity.md", "Hi")
        item = web_chat.message_item("wisp", row, {})
        self.assertIsInstance(item["read"], bool)      # released apps refuse the feed without it
        self.assertNotIn("receipt", item)
        self.assertEqual(item["kind"], "message")
        self.assertEqual(item["file"], "raw identity.md")
        html = str(web_views._message_item("wisp", item, False))
        self.assertIn('data-reply-message="raw identity.md"', html)
        body = b'--B\r\nContent-Disposition: form-data; name="text"\r\n\r\nYes\r\n'
        body += b'--B\r\nContent-Disposition: form-data; name="in_reply_to"\r\n\r\nraw identity.md\r\n--B--\r\n'
        # Exercise the authenticated HTML route with the same fields as its composer.
        cookie = self.paired()
        response = self.req("/chat/wisp/send", "POST", body=body,
                            headers={"content-type": "multipart/form-data; boundary=B",
                                     "sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie)}, cookie=cookie)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(reply_links.records()[0]["in_reply_to"], "raw identity.md")
        self.assertEqual(reply_links.records()[0]["client"], "web")

    def test_reply_identity_optional_store_failure_does_not_refuse(self):
        self.message(datetime.now().isoformat(), "stable.md", "Keep this?")
        original = Path.open
        def opening(path, *args, **kwargs):
            if path.name == "reply-links.jsonl":
                raise PermissionError("test denial")
            return original(path, *args, **kwargs)
        with mock.patch.object(Path, "open", opening), mock.patch.object(core, "log") as log:
            r = self.send(text="Yes", in_reply_to="stable.md")
        self.assertEqual(r.status, 200, r.body)
        log.assert_called_once_with("reply link: could not store optional evidence")

    def test_the_same_mid_is_sent_once_whatever_the_mode(self):
        r = self.send(text="hello", mid="m-1")
        got = json.loads(r.body)
        self.assertEqual((r.status, got["said"], got["file"]), (200, "sent to wisp", None))
        chat = web_chat.target("wisp", got["chat"], writing=False)
        for mode in ("now", "queue", "background"):
            again = json.loads(self.send(mode, text="hello", mid="m-1").body)
            self.assertIn("already sent to wisp", again["said"])
        self.assertEqual([t["shown"] for t in web_chat.load(chat["id"])["turns"]], ["hello"])
        self.assertEqual(list((self.inst / "wisp" / "inbox").iterdir()), [])
        self.assertIn("m-1", self.get("/app/v1/chat/wisp")["mids"])

    def test_next_cycle_goes_to_its_inbox_and_appears_in_main(self):
        """Since 2026-11-11 the untargeted feed is Main and includes next-cycle messages."""
        got = json.loads(self.send("background", text="later please", mid="m-2").body)
        self.assertEqual((got["said"], got["chat"]), (NEXT, None))
        self.assertTrue((self.inst / "wisp" / "inbox" / got["file"]).is_file())
        self.assertEqual([i["file"] for i in self.get("/app/v1/chat/wisp")["items"] if i["type"] == "later"],
                         [got["file"]])
        later = [i for i in web_chat.from_feed("wisp")["items"] if i["type"] == "later"]
        self.assertEqual([(i["file"], i["mid"], i["text"]) for i in later], [(got["file"], "m-2", "later please")])

    def test_quotes_become_the_text_as_the_web_composer_writes_it(self):
        q = app_api.quote_text
        self.assertEqual(q("Rerun it", []), "Rerun it")
        self.assertEqual(q(" and also ", [{"quote": " one\r\ntwo  \n", "answer": "", "doc": ""}]),
                         "> one\n> two\n\nand also")
        self.assertEqual(q("first", [{"quote": "a\n\nb", "answer": " yes ", "doc": "plan.md"},
                                     {"quote": "c", "answer": "", "doc": ""}]),
                         "first\n\n> (from notes/docs/plan.md)\n> a\n>\n> b\n\nyes\n\n> c")
        self.assertEqual(q("", [{"quote": "only", "answer": "", "doc": ""}]), "> only")
        r = self.send(text="Rerun it", mid="m-3",
                      quotes=json.dumps([{"quote": "Keep the lines?", "answer": "Yes", "doc": ""}]))
        self.assertEqual(r.status, 200, r.body)
        chat = web_chat.target("wisp", json.loads(r.body)["chat"], writing=False)
        self.assertEqual(chat["turns"][-1]["shown"], "Rerun it\n\n> Keep the lines?\n\nYes")

    def test_bad_sends_are_refused(self):
        self.error(self.send(mid=""), 400, "bad_request")
        self.error(self.send(mid="no spaces"), 400, "bad_request")
        self.error(self.send(mode="later"), 400, "bad_request")
        self.error(self.send(quotes="{}"), 400, "bad_request")
        self.error(self.send(quotes='[{"answer": "x"}]'), 400, "bad_request")
        self.error(self.send("queue", retry_of="3"), 400, "bad_request")
        self.error(self.send(text="  ", mid="m-9"), 409, "refused")
        r = self.api("/app/v1/chat/wisp/send", "POST", {"text": "json"})
        self.error(r, 400, "bad_request")

    def test_retry_of_folds_the_failed_try(self):
        self.chat([turn("user", "2026-11-03T13:58:40", "ask", shown="ask"),
                   turn("assistant", "2026-11-03T13:59:00", "", note="error: CloudError: OpenRouter HTTP 502",
                        note_kind="model", note_retry=True, retry_text="ask")])
        failure = self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]["failure"]
        self.assertEqual(failure["retry"], {"text": "ask", "retry_of": 1, "confirm": None})
        r = self.send(text=failure["retry"]["text"], mid="m-4", retry_of=str(failure["retry"]["retry_of"]), cid=CID)
        self.assertEqual(r.status, 200, r.body)
        types = [i["type"] for i in self.get(f"/app/v1/chat/wisp/{CID}")["items"]]
        self.assertEqual(types, ["retried", "user"])

    def test_web_thread_actions_and_composer_keep_the_named_thread(self):
        cookie = self.paired()
        headers = {"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(cookie)}
        response = self.req("/chat/wisp/new", "POST", body=b"title=Ledger", headers=headers, cookie=cookie)
        self.assertEqual(response.status, 200, response.body)
        a = web_chat.threads("wisp")[0]["id"]
        self.assertIn(f'data-cid="{a}"'.encode(), response.body)
        self.assertNotIn("HX-Redirect", response.headers)
        b = web_chat.new_thread("wisp", "operator")
        b["created"] = "2099-01-01T00:00:00"
        web_chat.save(b)
        self.assertIsNone(web_chat.target("wisp", "", writing=False))
        self.assertEqual(web_chat.target("wisp", b["id"], writing=False)["id"], b["id"])
        page = self.req(f"/i/wisp/chat?id={a}", cookie=cookie).body.decode()
        composer = page.split('<form class="composer"', 1)[1].split("</form>", 1)[0]
        self.assertIn(f'name="cid" value="{a}"', composer)
        response = self.req("/chat/wisp/rename", "POST", body=f"cid={a}&title=Mail".encode(),
                            headers=headers, cookie=cookie)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(web_chat.title(web_chat.load(a)), "Mail")
        response = self.req("/chat/wisp/rename", "POST", body=f"cid={a}&title=".encode(),
                            headers=headers, cookie=cookie)
        self.assertEqual(response.status, 409)
        response = self.req("/chat/missing/new", "POST", headers=headers, cookie=cookie)
        self.assertEqual(response.status, 404)

    def test_new_and_rename_threads(self):
        a = self.get("/app/v1/chat/wisp/new", method="POST", data={})
        b = self.get("/app/v1/chat/wisp/new", method="POST", data={"title": "  October\nclose  "})
        self.assertEqual(a["chat"]["title"], "New thread")
        self.assertEqual(b["chat"]["title"], "October close")
        self.assertTrue(a["said"])
        self.assertEqual({c["id"] for c in web_chat.threads("wisp")}, {a["chat"]["id"], b["chat"]["id"]})
        cid = a["chat"]["id"]
        got = self.get("/app/v1/chat/wisp/rename", method="POST", data={"cid": cid, "title": " Ledger "})
        self.assertEqual(got, {"said": "thread renamed"})
        self.assertEqual(self.get(f"/app/v1/chat/wisp/{cid}")["chat"]["title"], "Ledger")
        self.error(self.api("/app/v1/chat/wisp/rename", "POST", {"cid": cid, "title": " "}), 409, "refused")
        self.error(self.api("/app/v1/chat/wisp/rename", "POST", {"cid": "web-missing", "title": "x"}),
                   404, "not_found")
        self.error(self.api("/app/v1/chat/missing/new", "POST", {}), 404, "not_found")
        self.error(self.api("/app/v1/chat/wisp/new", "POST", {"title": 3}), 400, "bad_request")
        chat = web_chat.load(cid)
        chat["state"] = "ended"
        web_chat.save(chat)
        self.error(self.api("/app/v1/chat/wisp/rename", "POST", {"cid": cid, "title": "x"}), 409, "refused")

    def test_thread_list_cowork_day(self):
        day = date(2026, 12, 25)
        cowork = web_chat.cowork_thread("wisp", ME, today=day)
        ordinary = web_chat.new_thread("wisp", ME, cowork["title"])
        listed = self.get("/app/v1/threads/wisp")
        instance = self.get("/app/v1/instances")["instances"][0]
        rows = {row["id"]: row for row in listed["threads"]}
        self.assertEqual(rows[cowork["id"]]["cowork"], day.isoformat())
        self.assertTrue(rows[cowork["id"]]["empty"])
        self.assertFalse(rows[cowork["id"]]["unread"])
        self.assertEqual(instance["unread_threads"], 0)
        self.assertNotIn("cowork", rows[ordinary["id"]])

        cowork["cowork"] = (day + timedelta(days=1)).isoformat()
        web_chat.save(cowork)
        updated = self.get("/app/v1/threads/wisp")
        self.assertNotEqual(updated["threads_rev"], listed["threads_rev"])
        self.assertNotEqual(self.get("/app/v1/instances")["instances"][0]["threads_rev"], instance["threads_rev"])

    def test_cowork_reuses_an_earlier_open_empty_thread(self):
        day = date(2026, 12, 14)
        with mock.patch.object(web_chat, "_now", return_value="2026-12-14T09:00:00"):
            first = web_chat.cowork_thread("wisp", ME, today=day)
        with mock.patch.object(web_chat, "_now", return_value="2026-12-15T09:00:00"):
            second = web_chat.cowork_thread("wisp", ME, today=day + timedelta(days=1))
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["created"], "2026-12-15T09:00:00")
        self.assertEqual(second["title"], f"Co-work 15 {day:%b}")
        rows = [r for r in self.get("/app/v1/threads/wisp")["threads"] if r.get("cowork")]
        self.assertEqual([(r["id"], r["cowork"], r["title"]) for r in rows],
                         [(first["id"], "2026-12-15", second["title"])])

    def test_cowork_starts_fresh_after_a_turn_or_archive(self):
        day = date(2026, 12, 14)
        used = web_chat.cowork_thread("wisp", ME, today=day)
        self.assertEqual(self.send("now", "hello", cid=used["id"]).status, 200)
        archived = web_chat.cowork_thread("wisp", ME, today=day + timedelta(days=1))
        self.assertNotEqual(archived["id"], used["id"])
        with mock.patch.object(web_chat, "_end_at_api", return_value=(202, {})):
            web_chat.end(archived["id"], if_empty=True)
        self.assertNotIn(archived["id"], [r["id"] for r in self.get("/app/v1/chats/wisp")["chats"]])
        fresh = web_chat.cowork_thread("wisp", ME, today=day + timedelta(days=2))
        self.assertNotIn(fresh["id"], {used["id"], archived["id"]})
        self.assertEqual(web_chat.load(used["id"])["cowork"], "2026-12-14")
        self.assertEqual(web_chat.load(archived["id"])["cowork"], "2026-12-15")

    def test_send_queue_and_unqueue_target_the_named_thread(self):
        a = self.get("/app/v1/chat/wisp/new", method="POST", data={})["chat"]["id"]
        b = self.get("/app/v1/chat/wisp/new", method="POST", data={})["chat"]["id"]
        response = self.send(text="alpha", cid=a)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body)["chat"], a)
        self.assertEqual(web_chat.load(a)["turns"][0]["shown"], "alpha")
        self.assertEqual(web_chat.load(b)["turns"], [])
        response = self.send(mode="queue", text="after", mid="queued", cid=a)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual([t["mid"] for t in web_chat.load(a)["queued"]], ["queued"])
        self.get("/app/v1/chat/wisp/unqueue", method="POST", data={"cid": a, "mid": "queued"})
        self.assertEqual(web_chat.load(a)["queued"], [])
        self.error(self.send(cid="web-missing", mid="missing"), 409, "refused")

    def test_the_actions(self):
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi"),
                   turn("assistant", "2026-11-03T13:59:00", "hello")], state="replying",
                  reply={"started": "2026-11-03T13:59:01", "activity": [], "answer": ""},
                  queued=[{"role": "user", "mid": "q-1", "shown": "x", "content": "x", "attachments": []}])
        self.assertEqual(self.get("/app/v1/chat/wisp/unqueue", method="POST", data={"mid": "q-1", "cid": CID})["said"],
                         "queued message cancelled")
        self.assertEqual(web_chat.load(CID)["queued"], [])
        self.error(self.api("/app/v1/chat/wisp/stop", "POST", {"cid": CID}), 409, "refused")       # no relay runs
        self.error(self.api("/app/v1/chat/wisp/end", "POST", {"cid": CID}), 409, "refused")        # still replying
        self.error(self.api("/app/v1/chat/wisp/clear", "POST", {"cid": CID}), 409, "refused")
        self.error(self.api("/app/v1/chat/wisp/end", "POST", {"cid": "web-ffffffffffffffff"}), 404, "not_found")
        self.error(self.api("/app/v1/chat/wisp/stop", "POST", {}), 400, "bad_request")
        self.error(self.api("/app/v1/chat/wisp/stop", "POST", body=b"[1]"), 400, "bad_request")

    def test_a_send_too_large_is_refused_in_json_before_it_is_read(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        heads = {}
        for path, size in (("/app/v1/chat/wisp/send", messages.ATTACH_MAX_TOTAL + 2_000_000),
                           ("/app/v1/chat/wisp/marked", messages.ATTACH_MAX_TOTAL + 2_000_000),
                           ("/app/v1/chat/wisp/seen", 2_000_000)):
            with socket.create_connection(server.server_address, timeout=5) as s:
                s.sendall(f"POST {path} HTTP/1.1\r\nHost: {HOST}\r\nContent-Length: {size}\r\n\r\n".encode())
                raw = b""
                while chunk := s.recv(65536):
                    raw += chunk
            head, _, body = raw.partition(b"\r\n\r\n")
            self.assertIn(b" 413 ", head.split(b"\r\n")[0])
            self.assertIn(b"Content-Type: application/json; charset=utf-8", head)
            heads[path] = json.loads(body)["error"]
        self.assertEqual(heads["/app/v1/chat/wisp/send"],
                         {"code": "too_large", "message": "Too large: at most 53 MB can be sent at once."})
        self.assertEqual(heads["/app/v1/chat/wisp/marked"], heads["/app/v1/chat/wisp/send"])
        self.assertEqual(heads["/app/v1/chat/wisp/seen"]["message"], "Too large: at most 1 MB can be sent at once.")

    def test_spoken_manner_send_quotes_switch_malformed_and_typed_refusal(self):
        """Spoken manner is validated against text before quotes, dropped on switch off or bad input without losing
        the message or logging content, refused on typed sends, and kept out of feed history."""
        from supervisor import voices
        cid = self.get("/app/v1/chat/wisp/new", method="POST", data={})["chat"]["id"]
        good = json.dumps({"phrases": [
            {"text": "va bene", "pause_before_s": 1.2, "ending": "rising", "ending_st": 4.1,
             "stressed": ["bene"], "pace": "slower", "reads_as": "question", "reads_as_confidence": "medium",
             "confidence": "high"},
            {"text": "quoted words", "pace": "faster", "confidence": "high"},
        ]})
        # Typed message with manner is refused (400).
        self.error(self.send(text="va bene", mid="m-typed", cid=cid, manner=good), 400, "bad_request")
        self.error(self.send(text="va bene", mid="m-typed-0", cid=cid, voice="0", manner=good), 400, "bad_request")
        self.assertEqual(web_chat.load(cid)["turns"], [])

        # Spoken send parses against operator's text before quotes (phrase only in quote is dropped).
        r = self.send(text="va bene", mid="m-spoken-1", cid=cid, voice="1", manner=good,
                      quotes=json.dumps([{"quote": "quoted words", "answer": "", "doc": ""}]))
        self.assertEqual(r.status, 200, r.body)
        chat = web_chat.load(cid)
        self.assertEqual(len(chat["turns"]), 1)
        t = chat["turns"][0]
        self.assertEqual(t["shown"], "> quoted words\n\nva bene")
        self.assertEqual(t["via"], "voice")
        self.assertEqual([p["text"] for p in t["manner"]["phrases"]], ["va bene"])
        self.assertNotIn("semitones", t["content"])
        self.assertNotIn("semitones", t["shown"])

        # Duplicate mid does not add another turn or duplicate manner.
        r_dup = self.send(text="va bene", mid="m-spoken-1", cid=cid, voice="1", manner=good)
        self.assertEqual(r_dup.status, 200, r_dup.body)
        self.assertEqual(len(web_chat.load(cid)["turns"]), 1)

        # Feed / history JSON does not expose manner.
        feed_json = json.dumps(self.get(f"/app/v1/chat/wisp/{cid}"))
        self.assertNotIn("manner", feed_json)
        self.assertNotIn("pause_before_s", feed_json)

        # Malformed manner still sends the message, drops manner, and logs reason only (never content).
        secret_content = "PRIVATE_SPOKEN_SECRET_123"
        bad = json.dumps({"phrases": [{"text": secret_content, "ending": "sideways", "confidence": "high"}]})
        chat = web_chat.load(cid)
        chat["state"], chat["reply"] = "idle", None
        web_chat.save(chat)
        with mock.patch.object(app_api, "log") as logged:
            r_bad = self.send(text=secret_content, mid="m-spoken-bad", cid=cid, voice="1", manner=bad)
        self.assertEqual(r_bad.status, 200, r_bad.body)
        t_bad = web_chat.load(cid)["turns"][-1]
        self.assertEqual(t_bad["shown"], secret_content)
        self.assertNotIn("manner", t_bad)
        self.assertTrue(logged.called)
        for call in logged.call_args_list:
            self.assertNotIn(secret_content, str(call))

        # Queue passes manner when switch is on (including turn-only payloads).
        r_q = self.send(mode="queue", text="va bene", mid="m-spoken-q", cid=cid, voice="1", manner=good)
        self.assertEqual(r_q.status, 200, r_q.body)
        self.assertEqual([p["text"] for p in web_chat.load(cid)["queued"][-1]["manner"]["phrases"]], ["va bene"])
        turn_only = json.dumps({"phrases": [], "turn": {"pace": "slower", "pace_pct": -20}})
        r_turn = self.send(mode="queue", text="piano", mid="m-spoken-turn", cid=cid, voice="1", manner=turn_only)
        self.assertEqual(r_turn.status, 200, r_turn.body)
        self.assertEqual(web_chat.load(cid)["queued"][-1]["manner"],
                         {"phrases": [], "turn": {"pace": "slower", "pace_pct": -20.0}})

        # Voices route reads and toggles hears_manner; switch off drops incoming manner.
        self.assertIs(self.get("/app/v1/voices/wisp")["hears_manner"], True)
        self.assertIs(self.get("/app/v1/voices/wisp", method="POST", data={"hears_manner": False})["hears_manner"],
                      False)
        self.error(self.api("/app/v1/voices/wisp", "POST", {"hears_manner": "no"}), 400, "bad_request")
        self.error(self.api("/app/v1/voices/wisp", "POST", {"hears_manner": True, "emotion": True}), 400, "bad_request")
        self.assertFalse(voices.hears_manner("wisp"))
        r_off = self.send(mode="queue", text="va bene", mid="m-spoken-off", cid=cid, voice="1", manner=good)
        self.assertEqual(r_off.status, 200, r_off.body)
        self.assertNotIn("manner", web_chat.load(cid)["queued"][-1])


# -- unread marks and the badge (§12) ------------------------------------------------------------------------------------
class SeenTest(AppTest):
    def test_same_second_instance_items_make_seen_chat_unread(self):
        """Unread was lost when an assistant turn or operator-directed message shared the seen last stamp."""
        for kind in ("assistant", "message", "message"):
            feed = self.get("/app/v1/chat/wisp")
            self.assertEqual(self.get("/app/v1/chat/wisp/seen", method="POST", data={"version": feed["version"]}),
                             {"unread": False, "badge": 0})
            if kind == "assistant":
                self.c["turns"].append(turn("assistant", "2026-11-03T14:00:00", "another answer"))
                web_chat.save(self.c)
            else:
                self.message("2026-11-03T14:00:00", f"same-second-{len(messages.history())}.md", "another message", talk=None)
            self.assertEqual(self.rail(), (True, 1))
            self.assertEqual(web_seen.badge(self.device), 1)
            self.assertEqual(web_chat.feed("wisp")["last"], web_chat.summary("wisp", messages.history())["last"])
        # Old seen.json entries still use their stamp; a later second remains unread.
        web._write(web_seen.STORE, {self.device: {"wisp": {"last": "2026-11-03T14:00:00"}}})
        self.assertEqual(self.rail(), (False, 0))
        self.message("2026-11-03T14:00:01", "later.md", "later", talk=None)
        self.assertEqual(self.rail(), (True, 1))

    def setUp(self):
        super().setUp()
        self.paired_since("2026-11-03T12:00:00")
        self.c = self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi"),
                            turn("assistant", "2026-11-03T14:00:00", "hello")], kind="from")

    def rail(self) -> tuple[bool, int]:
        got = self.get("/app/v1/instances")
        return got["instances"][0]["unread"], got["badge"]

    def test_unread_follows_the_instances_own_last_and_seen_clears_it(self):
        self.assertEqual(self.rail(), (True, 1))
        self.assertEqual(web_seen.badge(self.device), 1)
        feed = self.get("/app/v1/chat/wisp")
        self.assertEqual(self.get("/app/v1/chat/wisp/seen", method="POST", data={"version": feed["version"]}),
                         {"unread": False, "badge": 0})
        self.assertEqual(self.rail(), (False, 0))
        self.c["turns"].append(turn("user", "2026-11-03T14:05:00", "thanks", shown="thanks"))     # the operator's own
        web_chat.save(self.c)
        self.assertEqual(self.rail(), (False, 0))
        self.message("2026-11-03T14:06:00", "20261103-140600-1-from-wisp.md", "One more thing", talk=None)     # the instance's
        self.assertEqual(self.rail(), (True, 1))

    def test_a_stale_version_is_refused_with_the_current_one(self):
        feed = self.get("/app/v1/chat/wisp")
        self.c["turns"].append(turn("assistant", "2026-11-03T14:01:00", "and more"))
        web_chat.save(self.c)
        err = self.error(self.api("/app/v1/chat/wisp/seen", "POST", {"version": feed["version"]}), 409,
                         "stale_version")
        self.assertEqual(err["version"], self.get("/app/v1/chat/wisp")["version"])
        self.assertEqual(self.rail(), (True, 1))

    def test_what_came_before_pairing_is_not_unread(self):
        self.paired_since("2026-11-03T15:00:00")
        self.assertEqual(self.rail(), (False, 0))

    def test_the_rail_and_the_feed_take_last_from_one_helper(self):
        self.message("2026-11-03T14:03:00", "20261103-140300-1-from-wisp.md", "a message after the answer", talk=None)
        self.message("2026-11-03T14:04:00", "20261103-140400-1-from-operator.md", "mine, for its next cycle",
                     frm="operator", to="wisp", via=messages.BACKGROUND)
        last = web_chat.summary("wisp", messages.history())["last"]
        self.assertEqual(last, "2026-11-03T14:03:00")
        self.assertEqual(web_chat.feed("wisp")["last"], last)
        self.assertEqual(self.get("/app/v1/instances")["instances"][0]["last"], app_api.stamp(last))


# -- feedback (§9) ---------------------------------------------------------------------------------------------------------
class FeedbackTest(AppTest):
    def test_delivery_feedback_wire_and_feed_version(self):
        """Issue #486: a delivery rating keeps its about field and changes the feed version."""
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi"),
                   turn("assistant", "2026-11-03T14:00:00", "hello")])
        route, feed = "/app/v1/feedback/wisp", f"/app/v1/chat/wisp/{CID}"
        fields = {"op": "rate", "kind": "chat", "cid": CID, "k": 1, "thumb": "down"}
        self.get(route, method="POST", data=fields)
        first = self.get(feed)
        self.assertNotIn("about", first["items"][-1]["rating"])
        for invalid in ("other", True):
            self.error(self.api(route, "POST", {**fields, "about": invalid}), 409, "refused")
        got = self.get(route, method="POST", data={**fields, "about": "delivery", "reason": "ignored"})
        second = self.get(feed)
        self.assertNotEqual(first["version"], second["version"])
        self.assertEqual(second["items"][-1]["rating"], {
            "id": got["id"], "thumb": "down", "about": "delivery", "reason": "Notification not needed",
            "sent": None, "pending": False})
        sent = self.get(route, method="POST", data={"op": "send", "id": got["id"], "reason": "ignored again"})
        self.assertEqual(sent, {"said": "Feedback delivered to its inbox.", "id": got["id"]})
        third = self.get(feed)
        self.assertEqual(third["pending_feedback"], [])
        self.assertEqual(next(i["rating"] for i in third["items"] if i["type"] == "assistant")["sent"]["via"], "inbox")

    def test_rate_send_and_clear(self):
        self.chat([turn("user", "2026-11-03T13:58:40", "hi", shown="hi"),
                   turn("assistant", "2026-11-03T14:00:00", "hello")])
        got = self.get("/app/v1/feedback/wisp", method="POST",
                       data={"op": "rate", "kind": "chat", "cid": CID, "k": 1, "thumb": "down", "reason": "wrong"})
        fid = got["id"]
        rating = self.get(f"/app/v1/chat/wisp/{CID}")["items"][-1]["rating"]
        self.assertEqual(rating, {"id": fid, "thumb": "down", "reason": "wrong", "sent": None, "pending": False})
        got = self.get("/app/v1/feedback/wisp", method="POST", data={"op": "send", "id": fid})
        self.assertEqual(got, {"said": "Feedback goes with your next message.", "id": fid})
        feed = self.get(f"/app/v1/chat/wisp/{CID}")
        self.assertTrue(feed["items"][-1]["rating"]["pending"])
        self.assertEqual([p["id"] for p in feed["pending_feedback"]], [fid])
        self.assertEqual(self.get("/app/v1/feedback/wisp", method="POST", data={"op": "clear", "id": fid}),
                         {"said": "Feedback cleared.", "id": None})
        self.error(self.api("/app/v1/feedback/wisp", "POST", {"op": "rate", "kind": "chat", "cid": CID, "k": 0,
                                                              "thumb": "up"}), 409, "refused")
        self.error(self.api("/app/v1/feedback/wisp", "POST", {"op": "like"}), 400, "bad_request")


# -- documents and comments (§10) ----------------------------------------------------------------------------------------
class DocsTest(AppTest):
    def doc(self, path: str, text: str, mtime: float = 1793710800.0) -> str:
        p = self.inst / "wisp" / "notes" / "docs" / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        os.utime(p, (mtime, mtime))
        return docs.sha(text.encode())

    def test_list_read_and_download(self):
        sha = self.doc("ledger.md", "# Ledger\n")
        self.doc("big.md", "x" * (docs.MAX_BYTES + 1))
        self.chat([turn("assistant", "2026-11-03T14:01:12", "made", docs=[{"path": "ledger.md", "created": True}])])
        listing = self.get(f"/app/v1/docs/wisp?cid={CID}")
        self.assertEqual((listing["dir"], listing["max_bytes"]), ("notes/docs", 262144))
        rows = {d["path"]: d for d in listing["docs"]}
        self.assertEqual((rows["ledger.md"]["sha"], rows["ledger.md"]["in_chat"], rows["ledger.md"]["too_big"]),
                         (sha, True, False))
        self.assertEqual((rows["big.md"]["sha"], rows["big.md"]["too_big"]), ("too-big", True))
        doc = self.get("/app/v1/docs/wisp/doc?path=ledger.md")
        self.assertEqual((doc["text"], doc["sha"], doc["threads"], doc["overwritten"]), ("# Ledger\n", sha, [], None))
        self.error(self.api("/app/v1/docs/wisp/doc?path=big.md"), 409, "too_big")
        self.error(self.api("/app/v1/docs/wisp/doc?path=gone.md"), 404, "not_found")
        self.error(self.api("/app/v1/docs/wisp/doc?path=../x.md"), 409, "refused")
        self.error(self.api("/app/v1/docs/wisp/doc"), 400, "bad_request")
        r = self.api("/app/v1/docs/wisp/raw?path=big.md")
        self.assertEqual((r.status, len(r.body), r.headers["Content-Type"]), (200, docs.MAX_BYTES + 1,
                                                                             "text/markdown; charset=utf-8"))
        self.assertIn("attachment; filename*=UTF-8''big.md", r.headers["Content-Disposition"])

    def rename(self, title, path="plan.md"):
        return self.api("/app/v1/docs/wisp/rename", "POST", {"path": path, "title": title})

    def test_operator_renames_a_document_everywhere_and_the_name_outlives_a_rewrite(self):
        from supervisor import deck_history, display_names, web_views
        sha = self.doc("plan.md", "one")
        url = "/app/v1/docs/wisp"
        self.get(url + "/pin", method="POST", data={"path": "plan.md"})
        self.get(url + "/favorite", method="POST", data={"path": "plan.md"})
        original = self.get(url)
        self.assertIs(original["can_rename"], True)
        [before] = original["docs"]
        self.assertEqual(before["title"], "plan.md")
        r = self.rename("  Q4   <plan> ")
        self.assertEqual(r.status, 200, r.body)
        answer = json.loads(r.body)
        self.assertEqual((answer["said"], answer["path"], answer["title"]),
                         ("Renamed to Q4 <plan>.", "plan.md", "Q4 <plan>"))
        self.assertEqual(answer["pins"], [])
        self.assertEqual([p["title"] for p in answer["sidebar_pins"]], ["Q4 <plan>"])
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"], answer["sidebar_pins"])
        [row] = self.get(url)["docs"]
        self.assertEqual(row, {**before, "title": "Q4 <plan>"})
        detail = self.get(url + "/doc?path=plan.md")
        self.assertEqual((detail["title"], detail["sha"]), ("Q4 <plan>", sha))
        listing = docs.listing("wisp")
        html = str(web_views.docs_panel("wisp", listing, "", None, "none", set()))
        self.assertIn('<span title="plan.md">Q4 &lt;plan&gt;', html)
        self.doc("plan.md", "instance rewrite")
        self.assertEqual(self.get(url + "/doc?path=plan.md")["title"], "Q4 <plan>")
        self.assertEqual(deck_history.take_notices("wisp")[0], [
            '[The operator renamed the document notes/docs/plan.md: "plan.md" → "Q4 <plan>". Every device shows '
            'it by that name now; its file and path did not change. Call it that when you talk about it.]'])
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))
        self.assertEqual(json.loads(self.rename("").body)["title"], "plan.md")
        self.assertEqual(self.get(url + "/doc?path=plan.md")["title"], "plan.md")
        self.assertEqual(display_names.names(), {})

    def test_rename_refuses_bad_titles_and_missing_documents(self):
        self.doc("plan.md", "one")
        url = "/app/v1/docs/wisp/rename"
        self.error(self.api(url, "POST", {"path": "plan.md", "title": "x"}, bearer=False), 401, "unpaired")
        for title in ("two\nlines", "bell\x07", "x" * 121, 3, None):
            with self.subTest(title=title):
                self.error(self.rename(title), 400, "bad_request")
        for data in ({}, {"path": "", "title": "x"}, {"path": [], "title": "x"}, {"path": "plan.md"}):
            self.error(self.api(url, "POST", data), 400, "bad_request")
        self.error(self.rename("Ghost", path="gone.md"), 404, "not_found")
        self.error(self.rename("Escape", path="../x.md"), 409, "refused")

    def test_rename_large_and_nested_documents(self):
        self.doc("big.md", "x" * (docs.MAX_BYTES + 1))
        self.doc("plan.md", "one")
        self.doc("notes/docs/plan.md", "two")
        url = "/app/v1/docs/wisp"
        self.assertEqual(self.rename("Big", path="big.md").status, 200)
        self.get(url + "/pin", method="POST", data={"path": "notes/docs/plan.md"})
        self.assertEqual(self.rename("Nested", path="notes/docs/plan.md").status, 200)
        self.assertEqual({d["path"]: d["title"] for d in self.get(url)["docs"]},
                         {"big.md": "Big", "plan.md": "plan.md", "notes/docs/plan.md": "Nested"})
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"][0]["title"], "Nested")

    def test_prefixed_document_path_still_opens_the_document_with_its_given_title(self):
        self.doc("plan.md", "one")
        self.assertEqual(self.rename("Plan").status, 200)
        detail = self.get("/app/v1/docs/wisp/doc?path=notes/docs/plan.md")
        self.assertEqual((detail["path"], detail["title"], detail["text"]), ("plan.md", "Plan", "one"))

    def test_rename_notices_merge_put_back_and_go_with_deletion(self):
        from supervisor import deck_history, display_names
        sha = self.doc("plan.md", "one")
        self.assertEqual(self.rename("Other").status, 200)
        self.assertEqual(self.rename("plan.md").status, 200)
        self.assertEqual(display_names.names(), {})
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))
        self.assertEqual(self.rename("First").status, 200)
        _, taken = deck_history.take_notices("wisp")
        self.assertEqual(taken, {"doc:plan.md": ["plan.md", "First"]})
        self.assertEqual(self.rename("Last").status, 200)
        deck_history.put_back_notices("wisp", taken)
        notices, taken = deck_history.take_notices("wisp")
        self.assertEqual(taken, {"doc:plan.md": ["plan.md", "Last"]})
        self.assertIn('"plan.md" → "Last"', notices[0])
        deck_history.put_back_notices("wisp", taken)
        self.get("/app/v1/docs/wisp/delete", method="POST", data={"path": "plan.md", "sha": sha})
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))
        deck_history.put_back_notices("wisp", taken)
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))
        self.assertEqual(display_names.names(), {})
        self.doc("plan.md", "again")
        self.assertEqual(self.get("/app/v1/docs/wisp/doc?path=plan.md")["title"], "plan.md")
        deck_history.put_back_notices("wisp", taken)
        self.assertEqual(deck_history.take_notices("wisp"), ([], {}))

    def test_ignore_overwritten_until_a_later_save(self):
        url = "/app/v1/docs/wisp"
        path = {"path": "plan.md"}
        self.get(url + "/save", method="POST", data={**path, "text": "first edit\n", "sha": "none"})
        original = self.get(url + "/doc?path=plan.md")
        self.assertIsNone(original["overwritten"])
        sha = self.doc("plan.md", "instance edit\n")
        notice = self.get(url + "/doc?path=plan.md")["overwritten"]
        self.assertEqual((notice["lines"], notice["text"]), (1, "first edit\n"))

        self.error(self.api(url + "/overwritten", "POST", {"path": "../x.md"}), 409, "refused")
        self.error(self.api(url + "/overwritten", "POST", {}), 400, "bad_request")
        for _ in range(2):
            self.assertEqual(self.get(url + "/overwritten", method="POST", data=path), {"said": "ignored"})
            current = self.get(url + "/doc?path=plan.md")
            self.assertEqual((current["text"], current["sha"], current["overwritten"]), ("instance edit\n", sha, None))

        self.get(url + "/save", method="POST", data={**path, "text": "second edit\n", "sha": sha})
        self.doc("plan.md", "later instance edit\n")
        notice = self.get(url + "/doc?path=plan.md")["overwritten"]
        self.assertEqual((notice["lines"], notice["text"]), (1, "second edit\n"))

    def test_save_from_a_thread_is_kept_in_that_thread(self):
        """Bug: /app/v1/docs/<n>/save dropped the app's cid, so a save from a named conversation was recorded under
        Main: the overwritten-lines notice showed in Main and never in the conversation that saved."""
        url, other = "/app/v1/docs/wisp", "web-0a1b2c3d4e5f6071"
        self.chat([])
        self.chat([], cid=other, created="2026-11-03T14:10:00")
        self.get(url + "/save", method="POST", data={"path": "plan.md", "text": "thread edit\n", "sha": "none",
                                                     "cid": other})
        self.doc("plan.md", "instance edit\n")
        notice = self.get(f"{url}/doc?path=plan.md&cid={other}")["overwritten"]
        self.assertIsNotNone(notice)
        self.assertEqual(notice["text"], "thread edit\n")
        self.assertIsNone(self.get(f"{url}/doc?path=plan.md&cid={CID}")["overwritten"])

    def test_save_create_and_a_stale_save(self):
        got = self.get("/app/v1/docs/wisp/save", method="POST", data={"path": "plan", "text": "one\n", "sha": "none"})
        self.assertEqual((got["path"], got["sha"]), ("plan.md", docs.sha(b"one\n")))
        self.assertIn("wisp gets the change with your next message", got["said"])
        err = self.error(self.api("/app/v1/docs/wisp/save", "POST", {"path": "plan.md", "text": "two\n", "sha": "old"}),
                         409, "stale")
        self.assertEqual(err["sha"], docs.sha(b"one\n"))
        self.assertIn("+one", err["diff"])
        err = self.error(self.api("/app/v1/docs/wisp/save", "POST", {"path": "plan.md", "text": "x", "sha": "none"}),
                         409, "stale")
        self.assertEqual((err["sha"], err["diff"]), (None, None))
        self.error(self.api("/app/v1/docs/wisp/save", "POST", {"path": "../x", "text": "x", "sha": "none"}), 409,
                   "refused")
        self.assertEqual(self.get("/app/v1/docs/wisp/save", method="POST",
                                  data={"path": "plan.md", "text": "two\n", "sha": err["sha"] or got["sha"]})["sha"],
                         docs.sha(b"two\n"))

    def test_autosave_merges_a_concurrent_instance_write(self):
        from supervisor import actions
        url = "/app/v1/docs/wisp"
        base = "first\nsecond\nthird\n"
        initial_sha = self.doc("plan.md", "instance first\nsecond\nthird\n")
        run = actions.run_now.side_effect

        def concurrent_write(args, **kw):
            if not self.ran:
                self.doc("plan.md", "instance first\ninstance second\nthird\n")
            return run(args, **kw)

        with mock.patch.object(actions, "run_now", side_effect=concurrent_write):
            got = self.get(url + "/save", method="POST",
                           data={"path": "plan", "base": base, "text": "first\nsecond\noperator third\n", "sha": "none"})
        expected = "instance first\ninstance second\noperator third\n"
        self.assertEqual((got["path"], got["text"], got["sha"], got["conflicts"], got["dropped"]),
                         ("plan.md", expected, docs.sha(expected.encode()), 0, []))
        self.assertEqual([args[-1] for args in self.ran],
                         [initial_sha, docs.sha(b"instance first\ninstance second\nthird\n")])
        self.assertEqual(docs.read("wisp", "plan.md"), (expected, got["sha"]))

    def test_autosave_noop_returns_the_current_document_without_notification(self):
        sha = self.doc("plan.md", "instance update\n")
        with mock.patch.object(web_chat, "doc_saved") as tell:
            got = self.get("/app/v1/docs/wisp/save", method="POST",
                           data={"path": "plan.md", "base": "old\r\n", "text": "old\r\n", "sha": "old"})
        tell.assert_not_called()
        self.assertEqual(self.ran, [])
        self.assertEqual(got, {"said": "saved", "path": "plan.md", "sha": sha, "text": "instance update\n",
                               "conflicts": 0, "dropped": []})

    def test_an_autosave_sent_again_is_not_merged_twice(self):
        """Its answer was lost. Sent again it is in already, also once the instance has written on; the same words typed
        again, after the instance took them out, are a save of their own."""
        url = "/app/v1/docs/wisp/save"
        base, instance, mine = "mint dill\n", "mint\n", "dill dill\n"
        self.assertNotEqual(docs.merge3(base, docs.merge3(base, instance, mine)[0], mine)[0],
                            docs.merge3(base, instance, mine)[0])
        self.doc("plan.md", instance)
        form = {"path": "plan.md", "base": base, "text": mine, "save_id": "one"}
        first = self.get(url, method="POST", data=form)
        self.assertEqual(first["text"], "dill\n")
        again = self.get(url, method="POST", data=form)
        self.assertEqual({**again, "said": ""}, {**first, "said": ""})
        self.assertEqual(len(self.ran), 1)
        self.doc("plan.md", first["text"] + "instance\n")
        self.assertEqual(self.get(url, method="POST", data=form)["text"], first["text"] + "instance\n")
        self.doc("plan.md", base)
        self.assertEqual(self.get(url, method="POST", data={**form, "save_id": "two"})["text"], mine)
        # Another save since, or a restart (nothing is kept in memory), and it is still known.
        self.assertEqual(self.get(url, method="POST", data=form)["text"], mine)
        self.assertEqual(len(self.ran), 2)
        # One that found its text there already is known too, once the document is put back.
        same = {**form, "save_id": "three"}
        self.get(url, method="POST", data=same)
        self.doc("plan.md", base)
        self.assertEqual(self.get(url, method="POST", data=same)["text"], base)
        # A broken record stops no save.
        from supervisor import web
        web._autosaved_path("wisp").write_text('{"plan.md": [["one"], null, ["two", 3]]}')
        self.assertEqual(self.get(url, method="POST", data={**form, "save_id": "four"})["text"], mine)

    def test_a_save_asked_about_is_in_or_never_goes_in(self):
        """The bug: a change undone before its lost save was sent again still went in, over what the instance wrote."""
        url = "/app/v1/docs/wisp/save"
        self.doc("plan.md", "red\n")
        form = {"path": "plan.md", "base": "red\n", "text": "blue\n", "save_id": "one"}
        asks = {**form, "text": "red\n"}
        self.doc("plan.md", "green\n")
        for _ in range(2):                          # its own answer may be lost too
            got = self.get(url, method="POST", data=asks)
            self.assertEqual((got["known"], got["text"]), (False, "green\n"))
        self.assertEqual(self.get(url, method="POST", data=form)["text"], "green\n")   # late, after all
        self.assertEqual(self.ran, [])
        self.doc("plan.md", "red\n")
        self.assertNotIn("known", self.get(url, method="POST", data={**form, "save_id": "two"}))
        got = self.get(url, method="POST", data={**asks, "save_id": "two"})
        self.assertEqual((got["known"], got["text"]), (True, "blue\n"))

    def test_a_save_that_cannot_be_kept_out_is_not_said_to_be(self):
        from supervisor import order, web
        self.doc("plan.md", "green\n")
        form = {"path": "plan.md", "base": "red\n", "text": "red\n", "save_id": "one"}
        with mock.patch.object(order, "_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            web.autosave_doc("wisp", "", form)

    def test_autosave_reports_conflicts_and_refuses_to_create(self):
        url = "/app/v1/docs/wisp/save"
        form = {"path": "plan.md", "base": "red\n", "text": "green\n"}
        self.error(self.api(url, "POST", form), 409, "refused")
        self.assertEqual(self.ran, [])
        self.doc("plan.md", "blue\n")
        got = self.get(url, method="POST", data=form)
        self.assertEqual((got["text"], got["conflicts"], got["dropped"]), ("green\n", 1, ["blue"]))

    def test_delete(self):
        sha = self.doc("plan.md", "one")
        err = self.error(self.api("/app/v1/docs/wisp/delete", "POST", {"path": "plan.md", "sha": "old"}), 409, "stale")
        self.assertEqual((err["sha"], err["diff"]), (sha, None))
        self.assertIn("deleted", self.get("/app/v1/docs/wisp/delete", method="POST",
                                          data={"path": "plan.md", "sha": sha})["said"])
        self.error(self.api("/app/v1/docs/wisp/delete", "POST", {"path": "plan.md", "sha": sha}), 409, "refused")

    def test_the_archive_keeps_a_document_past_its_file(self):
        """§10.15: in, listed on both sides, read with its versions, trashed and deleted; its refusals."""
        from supervisor import archive
        archive._taken.clear()
        post = lambda path, data: self.get(f"/app/v1/archive/{path}", method="POST", data=data)
        refused = lambda path, data, status, code: self.error(
            self.api(f"/app/v1/archive/{path}", method="POST", data=data), status, code)
        self.doc("plan.md", "# Plan\n")
        self.doc("q4/notes.md", "notes\n")
        self.assertEqual(self.get("/app/v1/archive")["documents"], [])
        self.assertEqual(self.get("/app/v1/docs/wisp")["archive"], {"docs": {}, "folders": [], "readers": [], "by_itself": False, "left_out": []})
        doc = post("add", {"instance": "wisp", "path": "plan.md"})["id"]
        self.assertEqual(self.get("/app/v1/docs/wisp")["archive"]["docs"], {"plan.md": doc})
        text = self.get("/app/v1/docs/wisp/doc?path=plan.md")["text"]
        (self.inst / "wisp/notes/docs/plan.md").unlink()
        [listed] = self.get("/app/v1/archive")["documents"]
        self.assertEqual((listed["file"], listed["path"], listed["versions"]), ("gone", "plan.md", 1))
        self.assertEqual(self.get(f"/app/v1/archive/doc?id={doc}")["text"], text)
        [v] = self.get(f"/app/v1/archive/versions?id={doc}")["versions"]
        self.assertEqual(self.get(f"/app/v1/archive/version?id={doc}&n={v['id']}")["text"], text)
        kept = post("folder", {"instance": "wisp", "folder": "q4", "keep": True})
        self.assertEqual(kept, {"added": 1, "folders": ["", "q4"]})
        refused("change", {"id": doc, "action": "delete"}, 409, "refused")
        post("change", {"id": doc, "action": "trash"})
        post("change", {"id": doc, "action": "delete"})
        self.error(self.api(f"/app/v1/archive/doc?id={doc}"), 404, "not_found")
        refused("add", {"instance": "nobody", "path": "plan.md"}, 404, "no_instance")
        refused("change", {"id": doc, "action": "burn"}, 400, "bad_request")
        archive._path().write_bytes(b"broken" * 999)
        self.error(self.api("/app/v1/archive"), 503, "archive_unavailable")
        self.assertIsNone(self.get("/app/v1/docs/wisp")["archive"])

    def test_what_enters_by_itself_is_told_and_left_out(self):
        """§10.15: the intake's progress and reasons, leaving out and letting in, and the same on the documents' own page."""
        from supervisor import archive, archive_intake
        for made in (archive._taken, archive_intake._next):
            made.clear()
        url = "/app/v1/archive/intake"
        out = lambda **more: self.get(url, method="POST", data={"instance": "wisp", "kind": "document", "path": "plan.md", "out": True, **more})
        mine = lambda state: next(one for one in state["instances"] if one["instance"] == "wisp")
        self.doc("plan.md", "# Plan\n")
        self.doc("q4/notes.md", "notes\n")
        before = self.get(url)
        self.assertEqual((before["on"], mine(before)["documents"], mine(before)["archived"], mine(before)["enters"]), (False, 2, 0, True))
        state = out()
        self.assertEqual((state["on"], state["trashed"]), (True, 0))
        self.assertEqual(mine(state)["out"], [{"path": "plan.md", "title": "plan.md", "why": "left_out", "text": None, "of": None}])
        self.assertEqual(mine(state)["left_out"], [{"kind": "document", "path": "plan.md"}])
        page = self.get("/app/v1/docs/wisp")["archive"]
        self.assertEqual((page["by_itself"], page["left_out"]), (True, [{"kind": "document", "path": "plan.md"}]))
        self.assertEqual(mine(out(out=False))["left_out"], [])
        doc = self.get("/app/v1/archive/add", method="POST", data={"instance": "wisp", "path": "plan.md"})["id"]
        self.assertEqual(out(kind="folder", path="", trash=True)["trashed"], 1)
        self.assertEqual([d["id"] for d in self.get("/app/v1/archive")["documents"] if d["trashed"]], [doc])
        for data, status, code in (({"out": "yes"}, 400, "bad_request"), ({"trash": 1}, 400, "bad_request"),
                                   ({"kind": "label"}, 409, "refused"), ({"path": "../x.md"}, 409, "refused"),
                                   ({"instance": "nobody"}, 404, "no_instance")):
            self.error(self.api(url, "POST", {"instance": "wisp", "kind": "document", "path": "plan.md", "out": True, **data}), status, code)

    def test_labels_links_and_citations_of_the_archive(self):
        from supervisor import archive, archive_about
        archive._taken.clear()
        archive_about.forget()
        post = lambda path, data, status=200, code="": (
            self.error(self.api(f"/app/v1/archive/{path}", "POST", data), status, code) if code else
            self.get(f"/app/v1/archive/{path}", method="POST", data=data))
        for name, text in (("plan.md", "one\n"), ("house.md", "the roof is red\n")):
            path = self.inst / "wisp/notes/docs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        a, b = (post("add", {"instance": "wisp", "path": p})["id"] for p in ("plan.md", "house.md"))
        self.assertTrue(self.get("/app/v1/archive")["can_label"])
        tag = {"kind": "tag", "name": "Home"}
        self.assertEqual(post("label", {"id": a, "add": [tag]}), {"labels": [{**tag, "by": "operator"}]})
        self.assertEqual({d["id"]: d["labels"] for d in self.get("/app/v1/archive")["documents"]}, {a: [{**tag, "by": "operator"}], b: []})
        self.assertEqual(post("label/rename", {**tag, "to": "House"}), {"changed": 1})
        post("label/rename", tag, 400, "bad_request")
        self.assertEqual(post("label/rename", {"kind": "tag", "name": "house", "to": None}), {"changed": 1})
        post("label", {"id": a, "add": [{"kind": "x", "name": "y"}]}, 409, "refused")
        post("label", {"id": a, "add": [{"kind": "tag"}]}, 400, "bad_request")
        post("label", {"id": "doc_x", "add": [tag]}, 404, "not_found")
        post("label", {"id": a, "add": [{"kind": "topic", "name": "Home"}]})
        self.assertEqual(post("label", {"id": a, "add": [{"kind": "topic", "name": "Travel"}]}),
                         {"labels": [{"kind": "topic", "name": "Travel", "by": "operator"}]})
        post("working", {"id": a, "working": True})
        post("working", {"id": a, "working": "yes"}, 400, "bad_request")
        post("working", {"id": "doc_x", "working": True}, 404, "not_found")
        for shown in (self.get(f"/app/v1/archive/doc?id={a}"), next(d for d in self.get("/app/v1/archive")["documents"] if d["id"] == a)):
            self.assertEqual([shown[k] for k in ("shown_title", "about", "working", "sorted")], ["Plan", None, True, False])
        self.assertEqual(set(self.get("/app/v1/archive/intake")["sorting"]), {"documents", "waiting", "minutes", "held"})
        sha = self.get(f"/app/v1/archive/doc?id={b}")["sha"]
        quote = {"exact": "roof is red", "prefix": "the ", "suffix": "", "start": 4}
        cite = {"id": a, "to": b, "kind": "cites", "anchor": quote}
        post("link", cite, 400, "bad_request")
        post("link", {**cite, "sha": "0" * 64}, 409, "changed")
        post("link", {**cite, "sha": sha, "anchor": {"exact": "blue"}}, 409, "refused")
        link = post("link", {**cite, "sha": sha})["id"]
        [row] = self.get(f"/app/v1/archive/doc?id={a}")["links"]
        self.assertEqual({k: row[k] for k in ("id", "kind", "way", "document", "deleted", "trashed", "by", "version", "words")},
                         {"id": link, "kind": "cites", "way": "out", "document": b, "deleted": False, "trashed": False, "by": "operator",
                          "version": 1, "words": "roof is red"})
        seen = self.get(f"/app/v1/archive/citation?link={link}")
        self.assertEqual((seen["text"], seen["anchor"]["exact"], seen["changed"], seen["now"]),
                         ("the roof is red\n", "roof is red", False, {"how": "same", "exact": "roof is red"}))
        self.assertEqual([r["id"] for r in self.get("/app/v1/archive/find?q=ROOF")["results"]], [b])
        self.error(self.api("/app/v1/archive/find?q="), 400, "bad_request")
        post("link/remove", {"link": link})
        post("link/remove", {"link": link}, 404, "not_found")
        post("link/remove", {"link": "\ud800"}, 400, "bad_request")
        self.error(self.api(f"/app/v1/archive/citation?link={link}"), 404, "not_found")
        archive._path().write_bytes(b"broken" * 999)
        post("label", {"id": a, "add": [tag]}, 503, "archive_unavailable")

    def test_who_sees_which_section_of_the_archive(self):
        """§10.15 and §18.6: sections, who sees them, a move only as it was shown, a text another instance proposes."""
        from supervisor import archive, archive_access
        archive._taken.clear()
        post = lambda path, data: self.get(f"/app/v1/{path}", method="POST", data=data)
        give = lambda **data: self.api("/app/v1/access/wisp", "POST", {"grant": "archive", "action": "grant", **data})
        self.doc("plan.md", "one\n")
        doc = post("archive/add", {"instance": "wisp", "path": "plan.md"})["id"]
        first = self.get("/app/v1/archive")
        [own] = first["sections"]
        self.assertEqual((first["can_share"], first["readers"], own["readers"], own["own"]), (True, [], [], False))
        there = post("archive/section", {"title": "House"})["id"]
        self.error(self.api("/app/v1/archive/section", "POST", {"title": "house"}), 409, "refused")
        self.assertEqual(post("archive/section", {"id": there, "title": "Home"}), {"id": there})
        for bad in ({}, {"what": there}, {"what": there, "level": "own"}, {"what": there, "all": True, "level": "read"},
                    {"what": "--off", "level": "read"}, {"what": there, "level": "read", "action": "revoke"}, {"what": there, "level": "read", "everything": True}):
            self.error(give(**bad), 400, "bad_request")
        for args in self.ran_archive(give, there):
            self.assertEqual(args, ["archive", "access", "wisp", there, "read"])
        archive_access.change_access("wisp", there, "read")
        archive_access.change_access("wisp", "*", "propose")
        seen = self.get("/app/v1/archive")
        self.assertEqual(seen["readers"], [{"instance": "wisp", "level": "propose", "everything": True}])
        self.assertEqual({s["title"]: s["readers"] for s in seen["sections"]},
                         {t: [{"instance": "wisp", "level": "propose", "via": "all"}] for t in ("Home", "wisp")})
        access = self.get("/app/v1/access/wisp")["archive"]
        self.assertEqual((access["all"], {s["title"]: s["level"] for s in access["sections"]}), ("propose", {"Home": "read", "wisp": None}))
        shown = self.get(f"/app/v1/archive/move?id={doc}&section={there}")
        self.assertEqual((shown["to"], shown["gains"], shown["loses"], shown["keeps_file"]), ("Home", [], [], "wisp"))
        archive_access.change_access("wisp", "*", None)
        self.error(self.api("/app/v1/archive/move", "POST", {"id": doc, "section": there, "token": shown["token"]}), 409, "changed")
        shown = self.get(f"/app/v1/archive/move?id={doc}&section={there}")
        self.assertEqual(shown["gains"], [{"instance": "wisp", "level": "read"}])
        post("archive/move", {"id": doc, "section": there, "token": shown["token"]})
        self.error(self.api("/app/v1/archive/section", "POST", {"id": there, "delete": True}), 409, "refused")
        post("archive/section", {"id": own["id"], "delete": True})
        self.assertEqual([s["id"] for s in self.get("/app/v1/archive")["sections"]], [there])
        self.error(self.api(f"/app/v1/archive/move?id={doc}&section=sec_x"), 404, "not_found")
        archive_access.change_access("wisp", there, "propose")
        mark = archive_access.read("wisp", doc).split("version ")[1].split()[0]
        archive_access.save("wisp", doc, mark, [{"old": "one", "new": "two"}])
        [waits] = self.get("/app/v1/archive")["documents"][0]["waiting"]
        self.assertEqual((waits["by"], self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")["by"]), ("wisp", "wisp"))
        # A writer that lost the right is said on the card; of its own document it never does
        sees = lambda owner: archive_access.may_read(archive_access.everyone(), "wisp", owner, there, False)
        self.assertEqual((waits["by_can_read"], sees("moth")), (True, True))
        archive_access.change_access("wisp", there, None)
        self.assertEqual((sees("moth"), sees("wisp")), (False, True))
        for shown in (self.get("/app/v1/archive")["documents"][0], self.get(f"/app/v1/archive/doc?id={doc}")):
            self.assertEqual([w["by_can_read"] for w in shown["waiting"]], [sees(shown["instance"])])
        archive._path().write_bytes(b"broken" * 999)
        self.assertIsNone(self.get("/app/v1/access/wisp")["archive"])

    def ran_archive(self, give, there):
        from supervisor import actions
        ran = []
        with mock.patch.object(actions, "run_now", lambda args, *a, **k: (ran.append(args) or (True, ""))):
            self.assertEqual(give(what=there, level="read").status, 200)
        self.assertEqual(len(ran), 1)
        return ran

    def test_a_document_whose_version_in_the_archive_counts(self):
        """§10.15: lead, a text of the instance that waits, taken and discarded, and back to the file."""
        from supervisor import archive, doc_lead, docs
        archive._taken.clear()
        post = lambda data: self.get("/app/v1/archive/change", method="POST", data=data)["said"]
        self.doc("plan.md", "one\n")
        path = self.inst / "wisp/notes/docs/plan.md"
        doc = self.get("/app/v1/archive/add", method="POST", data={"instance": "wisp", "path": "plan.md"})["id"]
        listed = lambda: self.get("/app/v1/archive")["documents"][0]
        self.assertIs(self.get("/app/v1/archive")["can_lead"], True)
        self.assertEqual((listed()["leads"], listed()["waiting"]), (False, []))
        act = lambda data: self.api("/app/v1/archive/change", "POST", {"id": doc, **data})
        self.error(act({"action": "lead"}), 400, "bad_request")
        self.error(act({"action": "lead", "sha": "0" * 64}), 409, "changed")
        post({"id": doc, "action": "lead", "sha": listed()["sha"]})
        for text, action in (("hers\n", "discard"), ("hers too\n", "accept")):
            writer = doc_lead.Writer("wisp")
            writer.begin()
            path.write_text(text)
            self.assertEqual(self.get("/app/v1/docs/wisp/doc?path=plan.md")["text"], "one\n")
            writer.end(False)
            self.assertEqual(path.read_text(), "one\n")
            detail = self.get(f"/app/v1/archive/doc?id={doc}")
            [waits] = detail["waiting"]
            self.assertEqual((detail["leads"], detail["can_lead"], listed()["waiting"]), (True, True, [waits]))
            one = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
            self.assertEqual((one["text"], one["now"], one["at"]), (text, "one\n", waits["at"]))
            self.assertEqual((one["reason"], waits["reason"], one["cut"], one["can_accept"]), ("stopped", "stopped", False, True))
            if action == "accept":
                self.error(act({"action": action, "waiting": waits["id"]}), 400, "bad_request")
                self.error(act({"action": action, "waiting": waits["id"], "sha": "0" * 64}), 409, "changed")
            post({"id": doc, "action": action, "waiting": waits["id"], "sha": one["sha"]})
            self.error(self.api("/app/v1/archive/change", "POST", {"id": doc, "action": action, "waiting": waits["id"]}),
                       404, "not_found")
        self.error(self.api(f"/app/v1/archive/waiting?id={doc}&waiting=x"), 404, "not_found")
        save = lambda text: docs.write("wisp", "plan.md", text, docs.read("wisp", "plan.md")[1])
        save("a\n\nb\n\nc\n")
        writer = doc_lead.Writer("wisp")
        writer.begin()
        path.write_text("hers\n\nb\n\nc\n")
        save("a\n\nb\n\nc\n\nmine\n")
        writer.end(False)
        [waits] = listed()["waiting"]
        one = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
        self.assertEqual(one["taken"], "hers\n\nb\n\nc\n\nmine\n")          # what is shown before it is taken is what it makes
        with mock.patch.object(doc_lead, "MERGE_S", -1):            # past the limit it is read or discarded only
            late = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
            self.assertEqual((late["can_accept"], late["taken"], late["text"]), (False, None, one["text"]))
            self.error(act({"action": "accept", "waiting": waits["id"], "sha": late["sha"]}), 409, "refused")
        post({"id": doc, "action": "accept", "waiting": waits["id"], "sha": one["sha"]})
        self.assertEqual(self.get("/app/v1/docs/wisp/doc?path=plan.md")["text"], one["taken"])
        long = "x" * (docs.MAX_BYTES * 2 // 3) + "\n"
        save("a\n\nb\n\nc\n")
        writer = doc_lead.Writer("wisp")
        writer.begin()
        path.write_text(long + "\nb\n\nc\n")
        save("a\n\nb\n\n" + long)
        writer.end(True)
        [waits] = listed()["waiting"]                              # each fits, the two together do not
        one = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
        self.assertEqual((one["cut"], one["can_accept"], one["taken"]), (False, False, None))
        post({"id": doc, "action": "discard", "waiting": waits["id"]})
        save("hers too\n")
        writer = doc_lead.Writer("wisp")
        writer.begin()
        path.write_bytes(b"\xff" + b"x" * docs.MAX_BYTES)
        writer.end(True)
        [waits] = listed()["waiting"]
        one = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
        self.assertEqual((waits["reason"], one["cut"], one["can_accept"], one["taken"], len(one["text"])),
                         ("long", True, False, None, docs.MAX_BYTES))
        self.error(act({"action": "accept", "waiting": waits["id"], "sha": one["sha"]}), 409, "refused")
        with mock.patch.object(docs, "read", side_effect=docs.Refused("too big to show")):      # it can be discarded all the same
            one = self.get(f"/app/v1/archive/waiting?id={doc}&waiting={waits['id']}")
            self.assertEqual((one["can_accept"], one["now"], one["taken"]), (False, "", None))
        post({"id": doc, "action": "discard", "waiting": waits["id"]})
        self.assertEqual((self.get("/app/v1/docs/wisp/doc?path=plan.md")["text"], path.read_text()), ("hers too\n",) * 2)
        writer = doc_lead.Writer("wisp")
        writer.begin()
        self.error(self.api("/app/v1/archive/change", "POST", {"id": doc, "action": "release"}), 409, "refused")
        writer.end(True)
        post({"id": doc, "action": "release"})
        self.assertEqual((listed()["leads"], listed()["waiting"]), (False, []))

    def archive_export_staging(self):
        from supervisor import archive
        self.enterContext(mock.patch.object(archive, "KEEP_FREE", 0))
        return archive._root() / "download"

    def check_archive_zip(self, body, filename, documents):
        staging = Path(self.enterContext(tempfile.TemporaryDirectory()))
        zipped = staging / filename
        zipped.write_bytes(body)
        unpacked = staging / "unpacked"
        subprocess.run(["/usr/bin/ditto", "-x", "-k", str(zipped), str(unpacked)], check=True)
        [folder] = unpacked.iterdir()
        self.assertEqual(folder.name, zipped.stem)
        from supervisor import archive
        self.assertEqual(archive.check_folder(folder)["documents"], documents)

    def test_archive_export_streams_a_checked_zip_with_one_content_length(self):
        staging = self.archive_export_staging()
        path = "/app/v1/archive/export"
        self.doc("plan.md", "# Plan\n")
        self.get("/app/v1/archive/add", method="POST", data={"instance": "wisp", "path": "plan.md"})
        response = self.api(path)
        self.assertEqual(response.status, 200, response.body)
        self.addCleanup(response.stream.close)
        [zipped] = staging.iterdir()
        self.assertRegex(zipped.name, r"^SHAFT archive \d{4}-\d{2}-\d{2}\.zip$")
        self.assertEqual(stat.S_IMODE(staging.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(zipped.stat().st_mode), 0o600)

        handler = web.Handler.__new__(web.Handler)
        handler.path, handler.command = path, "GET"
        handler.requestline, handler.request_version = f"GET {path} HTTP/1.1", "HTTP/1.1"
        handler.headers, handler.wfile, handler.connection = {"Accept-Encoding": "gzip"}, io.BytesIO(), mock.Mock()
        with (mock.patch.object(web, "respond", return_value=response),
              mock.patch.object(web, "_client_gone", return_value=False)):
            handler._serve("GET")
        handler.connection.settimeout.assert_called_once_with(120)
        head, _, body = handler.wfile.getvalue().partition(b"\r\n\r\n")
        self.assertEqual([line for line in head.splitlines() if line.startswith(b"Content-Length:")],
                         [f"Content-Length: {len(body)}".encode()])
        self.assertIn(b"Content-Type: application/zip\r\n", head + b"\r\n")
        self.assertIn(f'Content-Disposition: attachment; filename="{zipped.name}"'.encode(), head)
        self.assertFalse(staging.exists())
        self.check_archive_zip(body, zipped.name, 1)

    def test_archive_export_of_an_unused_archive_is_valid(self):
        from supervisor import archive
        staging = self.archive_export_staging()
        self.assertFalse(archive._started())
        response = self.api("/app/v1/archive/export")
        self.assertEqual(response.status, 200, response.body)
        self.addCleanup(response.stream.close)
        body = b"".join(response.stream)
        filename = response.headers["Content-Disposition"].split('"')[1]
        self.assertFalse(staging.exists())
        self.assertFalse(archive._started())
        self.check_archive_zip(body, filename, 0)

    def test_archive_export_closes_and_unlocks_on_abandonment_or_failure(self):
        from supervisor import archive
        staging = self.archive_export_staging()
        path = "/app/v1/archive/export"
        self.error(self.api(path, method="HEAD"), 405, "method")
        self.error(self.api(path, bearer=False), 401, "unpaired")
        for start_reading in (False, True):
            with self.subTest(start_reading=start_reading):
                response = self.api(path)
                self.assertEqual(response.status, 200, response.body)
                self.addCleanup(response.stream.close)
                if start_reading:
                    self.assertTrue(next(response.stream))
                self.error(self.api(path), 409, "busy")
                response.stream.close()
                self.assertFalse(staging.exists())

        with mock.patch.object(archive, "_fill", side_effect=archive.Unavailable("The archive could not be exported.")):
            self.error(self.api(path), 503, "archive_unavailable")
        self.assertFalse(staging.exists())
        response = self.api(path)
        self.assertEqual(response.status, 200, response.body)
        self.addCleanup(response.stream.close)
        handler = mock.Mock()
        handler.wfile.write.side_effect = BrokenPipeError
        web.Handler._pour(handler, response.stream)
        self.assertFalse(staging.exists())

    def test_favorites_star_list_and_go_with_a_deletion(self):
        """A star on a document: listed as `favorite` on every list, idempotent both ways, only on a document that is
        there, and gone with the document when the operator deletes it (a document made again starts unstarred)."""
        sha = self.doc("plan.md", "one")
        self.doc("q4/notes.md", "two")
        self.assertEqual({d["path"]: d["favorite"] for d in self.get("/app/v1/docs/wisp")["docs"]},
                         {"plan.md": False, "q4/notes.md": False})
        for _ in range(2):
            self.assertEqual(self.get("/app/v1/docs/wisp/favorite", method="POST",
                                      data={"path": "q4/notes.md", "favorite": True}),
                             {"path": "q4/notes.md", "favorite": True})
        self.get("/app/v1/docs/wisp/favorite", method="POST", data={"path": "plan.md"})       # true by default
        self.assertEqual({d["path"]: d["favorite"] for d in self.get("/app/v1/docs/wisp")["docs"]},
                         {"plan.md": True, "q4/notes.md": True})
        self.assertEqual(self.get("/app/v1/docs/wisp/favorite", method="POST",
                                  data={"path": "q4/notes.md", "favorite": False})["favorite"], False)
        self.error(self.api("/app/v1/docs/wisp/favorite", "POST", {"path": "gone.md"}), 404, "not_found")
        self.error(self.api("/app/v1/docs/wisp/favorite", "POST", {"path": "../x.md"}), 409, "refused")
        self.error(self.api("/app/v1/docs/wisp/favorite", "POST", {"path": "plan.md", "favorite": "yes"}),
                   400, "bad_request")
        self.get("/app/v1/docs/wisp/delete", method="POST", data={"path": "plan.md", "sha": sha})
        self.doc("plan.md", "again")
        self.assertEqual({d["path"]: d["favorite"] for d in self.get("/app/v1/docs/wisp")["docs"]},
                         {"plan.md": False, "q4/notes.md": False})

    def test_comments_threads_and_their_state(self):
        sha = self.doc("plan.md", "Net totals are rounded once.\n")
        anchor = {"exact": "rounded once", "prefix": "Net totals are ", "suffix": ".", "start": 15}
        got = self.get("/app/v1/docs/wisp/comment", method="POST",
                       data={"pid": "p-0123456789abcdef", "doc": "plan.md", "anchor": anchor, "sha": sha,
                             "text": "Per account?", "send": ""})
        self.assertEqual(got["thread"], "c1")
        self.assertIsNone(got["chat"])
        self.assertIn("kept, not sent", got["said"])
        again = self.get("/app/v1/docs/wisp/comment", method="POST",
                         data={"pid": "p-0123456789abcdef", "doc": "plan.md", "anchor": anchor, "sha": sha,
                               "text": "Per account?", "send": ""})
        self.assertEqual(again["thread"], "c1")                  # the same pid again: the thread that holds it
        self.get("/app/v1/docs/wisp/comment", method="POST",
                 data={"pid": "p-1111111111111111", "thread": "c1", "text": "Or overall?", "send": ""})
        def listed():
            return next(d for d in self.get("/app/v1/docs/wisp")["docs"] if d["path"] == "plan.md")
        before = listed()
        self.get("/app/v1/docs/wisp/comment/edit", method="POST", data={"pid": "p-1111111111111111", "text": "Overall?"})
        after = listed()                                         # the open count stands still, the revision moves
        self.assertEqual(before["open_comments"], after["open_comments"])
        self.assertTrue(before["comments_rev"])
        self.assertNotEqual(before["comments_rev"], after["comments_rev"])
        self.get("/app/v1/docs/wisp/comment/state", method="POST", data={"thread": "c1", "state": "resolved"})
        thread = self.get("/app/v1/docs/wisp/doc?path=plan.md")["threads"][0]
        self.assertEqual((thread["state"], thread["anchor"], thread["doc_changed"]), ("resolved", anchor, False))
        self.assertEqual([(p["text"], p["unsent"]) for p in thread["posts"]], [("Per account?", True), ("Overall?", True)])
        self.get("/app/v1/docs/wisp/comment/delete", method="POST", data={"pid": "p-1111111111111111"})
        self.assertEqual(len(self.get("/app/v1/docs/wisp/doc?path=plan.md")["threads"][0]["posts"]), 1)
        self.error(self.api("/app/v1/docs/wisp/comment", "POST", {"pid": "p-2222222222222222", "doc": "plan.md",
                                                                  "anchor": "text", "sha": sha, "text": "x"}),
                   400, "bad_request")
        self.error(self.api("/app/v1/docs/wisp/comment/send", "POST", {"pid": "p-0123456789abcdef", "when": "soon"}),
                   400, "bad_request")
        self.error(self.api("/app/v1/docs/wisp/comment/send", "POST",
                            {"pid": "p-0123456789abcdef", "when": "now", "cid": 42}), 400, "bad_request")
        self.error(self.api("/app/v1/docs/wisp/comment", "POST", {"pid": "bad", "doc": "plan.md", "anchor": None,
                                                                  "sha": sha, "text": "x"}), 409, "refused")

    def test_versions_and_restore(self):
        sha = self.doc("plan.md", "first\n")
        saved = self.get("/app/v1/docs/wisp/save", method="POST", data={"path": "plan.md", "text": "second\n", "sha": sha})
        rows = self.get("/app/v1/docs/wisp/versions?path=plan.md")["versions"]
        self.assertEqual([r["by"] for r in rows], ["operator", "wisp"])
        old = self.get(f"/app/v1/docs/wisp/version?path=plan.md&id={rows[1]['id']}")
        self.assertEqual((old["text"], old["first"]), ("first\n", True))
        self.assertIn("-first", self.get(f"/app/v1/docs/wisp/version?path=plan.md&id={rows[0]['id']}")["changes"])
        body = {"path": "plan.md", "id": rows[1]["id"], "sha": sha}
        self.error(self.api("/app/v1/docs/wisp/restore", "POST", body), 409, "stale")
        self.get("/app/v1/docs/wisp/restore", method="POST", data={**body, "sha": saved["sha"]})
        doc = self.get("/app/v1/docs/wisp/doc?path=plan.md")
        self.assertEqual((doc["text"], doc["history"]), ("first\n", True))
        self.assertEqual(len(self.get("/app/v1/docs/wisp/versions?path=plan.md")["versions"]), 3)
        self.error(self.api("/app/v1/docs/wisp/version?path=plan.md&id=99"), 409, "refused")
        self.error(self.api("/app/v1/docs/wisp/version?path=plan.md&id=x"), 400, "bad_request")
        self.error(self.api("/app/v1/docs/wisp/restore", "POST", {**body, "id": "1"}), 400, "bad_request")

    def test_a_suggestion_is_accepted_into_the_document_as_it_is_now(self):
        self.doc("plan.md", "Alpha beta.\n\nGamma.\n")
        fence = "```suggestion\n<<<<<<<\n{}\n=======\n{}\n>>>>>>>\n```\n"
        doc_comments.parse_answer("wisp", '### comment on notes/docs/plan.md: "Alpha"\nShorter.\n'
                                  + fence.format("Alpha beta.", "Alpha.") + fence.format("Gamma.", "Delta."), [], None)
        [thread] = self.get("/app/v1/docs/wisp/doc?path=plan.md")["threads"]
        [post] = thread["posts"]
        self.assertEqual((post["text"], [s["applies"] for s in post["suggestions"]]), ("Shorter.", [True, True]))
        self.doc("plan.md", "Alpha beta.\n\nGamma.\n\nIts later line.\n")
        route, item = "/app/v1/docs/wisp/suggestion", {"pid": post["pid"], "n": 0}
        got = self.get(route, method="POST", data={"doc": "plan.md", "items": [item], "action": "accept", "cid": CID})
        self.assertEqual(got["threads"], [thread["id"]])
        self.get(route, method="POST", data={"doc": "plan.md", "items": [item], "action": "accept"})      # a retry
        self.get(route, method="POST", data={"doc": "plan.md", "items": [{**item, "n": 1}], "action": "reject"})
        doc = self.get("/app/v1/docs/wisp/doc?path=plan.md")
        self.assertEqual(doc["text"], "Alpha.\n\nGamma.\n\nIts later line.\n")
        self.assertEqual(doc["threads"][0]["state"], "resolved")
        self.assertEqual([s["state"] for s in doc["threads"][0]["posts"][0]["suggestions"]], ["accepted", "rejected"])
        self.error(self.api(route, "POST", {"doc": "plan.md", "items": [{**item, "n": 1}], "action": "accept"}), 409, "refused")
        self.error(self.api(route, "POST", {"doc": "plan.md", "items": [], "action": "accept"}), 409, "refused")
        self.error(self.api(route, "POST", {"doc": "plan.md", "items": [item], "action": "maybe"}), 409, "refused")

    def test_operator_can_submit_and_decide_their_own_suggestions(self):
        path = "plan.md"
        sha = self.doc(path, "Alpha\nBeta")
        route = "/app/v1/docs/wisp/suggest"
        body = {"path": path, "sha": sha, "cid": CID, "suggestions": [
            {"old": "Alpha", "new": "First", "anchor": None},
            {"old": "Beta", "new": "Second", "anchor": None},
        ]}
        self.error(self.api(route, "POST", {**body, "sha": "old"}), 409, "stale")
        self.error(self.api(route, "POST", {**body, "suggestions": [{"old": 1, "new": "one"}]}), 400, "bad_request")
        got = self.get(route, method="POST", data=body)
        self.assertIn("kept, not sent", got["said"])
        doc_route = f"/app/v1/docs/wisp/doc?path={path}"
        shown = self.get(doc_route)
        self.assertEqual(shown["text"], "Alpha\nBeta")
        self.assertEqual(got["threads"], [thread["id"] for thread in shown["threads"]])
        for thread, decision in zip(shown["threads"], ("accept", "reject")):
            [post] = thread["posts"]
            self.assertTrue(post["unsent"])
            self.assertEqual(post["by"], "operator")
            decided = self.get("/app/v1/docs/wisp/suggestion", method="POST", data={
                "doc": path, "items": [{"pid": post["pid"], "n": 0}], "action": decision, "cid": CID,
            })
            self.assertEqual(decided["threads"], [thread["id"]])
        final = self.get(doc_route)
        self.assertEqual(final["text"], "First\nBeta")
        self.assertEqual([t["state"] for t in final["threads"]], ["resolved", "resolved"])
        self.assertEqual([t["posts"][0]["suggestions"][0]["state"] for t in final["threads"]], ["accepted", "rejected"])

    def test_sent_comments_follow_the_open_conversation_instead_of_main(self):
        doc = {"doc": "plan.md", "sha": self.doc("plan.md", "A plan")}
        route = "/app/v1/docs/wisp/comment"
        kept = self.get(route, method="POST",
                        data={**doc, "pid": "p-0000000000000000", "text": "Kept"})["thread"]
        main_cid = "web-0123456789abcdef"
        cases = [(kind, when, CID) for kind in ("new", "reply", "stored") for when in ("now", "cycle")]
        cases += [("new", "now", ""), ("new", "cycle", "")]
        for i, (kind, when, cid) in enumerate(cases, 1):
            with self.subTest(kind=kind, when=when, cid=cid):
                self.chat([])
                self.chat([], cid=main_cid, kind=web_chat.FROM)
                pid = f"p-{i:016x}"
                post = {"pid": pid, "text": "Clarify the plan"}
                destination = {"cid": cid} if cid else {}
                if kind == "stored":
                    self.get(route, method="POST", data={**doc, **post})
                    got = self.get(route + "/send", method="POST", data={"pid": pid, "when": when, **destination})
                else:
                    subject = {"thread": kept} if kind == "reply" else doc
                    got = self.get(route, method="POST", data={**subject, **post, "send": when, **destination})
                self.assertNotIn("not sent", got["said"])
                target = cid or main_cid
                self.assertEqual(got["chat"], cid or "from")
                other = main_cid if cid else CID
                self.assertEqual(web_chat.load(other)["turns"], [])
                if when == "now":
                    [sent] = web_chat.load(target)["turns"]
                    self.assertEqual(sent["mid"], pid)
                else:
                    self.assertEqual(web_chat.load(target)["turns"], [])
                    [note] = [row for row in messages.history() if row.get("mid") == pid]
                    self.assertEqual(note["thread"], target)
                    inbox = self.inst / "wisp" / "inbox" / note["file"]
                    self.assertIn(f"Conversation: {target} (", inbox.read_text())

    def test_artifact_comments_create_reuse_and_replace_a_dedicated_thread(self):
        artifact = self.inst / "wisp" / "notes/artifacts/plan"
        artifact.mkdir(parents=True)
        (artifact / "index.html").write_text("<html><head><title>Quarterly plan</title></head><body>Plan</body></html>")
        self.chat([])
        route = "/app/v1/docs/wisp/comment"

        def send(i, cid, when="now"):
            return self.get(route, method="POST",
                            data={"pid": f"p-{i:016x}", "doc": "notes/artifacts/plan/",
                                  "text": "Clarify the plan", "send": when, "cid": cid})

        first = send(1, "from")
        cid = first["chat"]
        chat = web_chat.load(cid)
        self.assertEqual((chat["artifact"], chat["title"], chat["turns"][0]["mid"]),
                         ("plan", "Quarterly plan", "p-0000000000000001"))
        prompt = [m["content"] for m in web_chat._api_messages(chat) if m["role"] == "system"]
        self.assertTrue(any("notes/artifacts/plan/ («Quarterly plan»)" in line and "comments" in line for line in prompt))
        self.assertIsNone(web_chat.from_chat("wisp"))
        with mock.patch.object(web_chat, "_post", return_value=(202, {})):
            self.assertEqual(send(2, CID)["chat"], cid)
        self.assertEqual(web_chat.load(cid)["turns"][-1]["mid"], "p-0000000000000002")
        self.assertEqual(web_chat.load(CID)["turns"], [])

        rows = self.get("/app/v1/threads/wisp")
        self.assertEqual({row["id"]: (row["kind"], row["artifact"]) for row in rows["threads"]},
                         {cid: ("topic", "plan"), CID: ("topic", None)})
        chat = web_chat.load(cid)
        chat.pop("artifact")
        web_chat.save(chat)
        self.assertNotEqual(self.get("/app/v1/threads/wisp")["threads_rev"], rows["threads_rev"])
        web_chat.save({**chat, "artifact": "plan", "state": "idle", "reply": None})
        with mock.patch.object(web_chat, "_end_at_api", return_value=(202, {})):
            web_chat.end(cid)

        replacement = send(3, cid)["chat"]
        self.assertNotEqual(replacement, cid)
        self.assertEqual(web_chat.load(replacement)["artifact"], "plan")
        later = send(4, "", "cycle")
        self.assertEqual(later["chat"], replacement)
        note = messages.sent_mid("wisp", "p-0000000000000004")
        self.assertEqual(note["thread"], replacement)
        inbox = self.inst / "wisp" / "inbox" / note["file"]
        self.assertIn(f"Conversation: {replacement} («Quarterly plan»)", inbox.read_text())

    def _artifact(self, slug="plan"):
        artifact = self.inst / "wisp" / "notes/artifacts" / slug
        artifact.mkdir(parents=True)
        (artifact / "index.html").write_text("<html><head><title>Quarterly plan</title></head><body>Plan</body></html>")
        return artifact

    def _artifact_threads(self):
        return [c for c in web_chat._all_chats("wisp") if c.get("artifact")]

    def test_artifact_comment_retried_after_a_lost_mark_sent_is_not_sent_twice(self):
        """Review of artifact threads: a comment sent now whose mark_sent failed, retried for the next cycle after its
        artifact thread was closed, must not make a replacement thread holding it a second time (and the reverse)."""
        self._artifact()
        self.chat([])
        route = "/app/v1/docs/wisp/comment"
        with mock.patch.object(doc_comments, "mark_sent", side_effect=OSError("disk full")):
            got = self.get(route, method="POST", data={"pid": "p-00000000000000a1", "doc": "notes/artifacts/plan/",
                                                        "text": "Clarify", "send": "now"})
        self.assertIn("not sent", got["said"])
        [first] = self._artifact_threads()
        self.assertEqual(first["turns"][0]["mid"], "p-00000000000000a1")
        web_chat.save({**web_chat.load(first["id"]), "state": "idle", "reply": None})
        with mock.patch.object(web_chat, "_end_at_api", return_value=(202, {})):
            web_chat.end(first["id"])
        again = self.get(f"{route}/send", method="POST", data={"pid": "p-00000000000000a1", "when": "cycle"})
        self.assertIn("already sent", again["said"])
        self.assertEqual([c["id"] for c in self._artifact_threads()], [first["id"]])
        self.assertIsNone(messages.sent_mid("wisp", "p-00000000000000a1"))

        # the reverse: delivered for the next cycle, mark_sent lost, retried now
        with mock.patch.object(doc_comments, "mark_sent", side_effect=OSError("disk full")):
            self.get(route, method="POST", data={"pid": "p-00000000000000a2", "doc": "notes/artifacts/plan/",
                                                  "text": "And this", "send": "cycle"})
        threads = self._artifact_threads()
        again = self.get(f"{route}/send", method="POST", data={"pid": "p-00000000000000a2", "when": "now"})
        self.assertIn("already sent", again["said"])
        self.assertEqual(len(self._artifact_threads()), len(threads))
        self.assertTrue(all(t.get("mid") != "p-00000000000000a2" for c in self._artifact_threads() for t in c["turns"]))

    def test_comment_on_a_deleted_artifact_makes_no_thread(self):
        """Review of artifact threads: a kept comment sent after its artifact was deleted starts no work on it."""
        artifact = self._artifact()
        self.chat([])
        route = "/app/v1/docs/wisp/comment"
        self.get(route, method="POST", data={"pid": "p-00000000000000b1", "doc": "notes/artifacts/plan/",
                                              "text": "Later", "send": ""})
        shutil.rmtree(artifact)
        r = self.api(f"{route}/send", method="POST", data={"pid": "p-00000000000000b1", "when": "now"})
        self.assertEqual((r.status, json.loads(r.body)["error"]["message"]), (409, "refused: the artifact plan is gone"))
        self.assertEqual(self._artifact_threads(), [])


# -- push (§11) ------------------------------------------------------------------------------------------------------------
class PushTest(AppTest):
    def test_register_status_and_unregister(self):
        data = {"token": "ab" * 32, "env": "sandbox", "topic": "io.github.dgrassi1984.shaft", "platform": "ios"}
        self.assertEqual(self.get("/app/v1/push/register", method="POST", data=data),
                         {"push": {"on": True, "env": "sandbox", "reason": "", "time_sensitive": "unknown"}})
        self.assertEqual(self.get("/app/v1/push/status"), {"on": True, "env": "sandbox", "reason": "", "problem": None, "time_sensitive": "unknown"})
        self.error(self.api("/app/v1/push/register", "POST", {**data, "token": "not hex"}), 400, "bad_request")
        self.assertEqual(self.get("/app/v1/push/register", method="DELETE"), {"removed": True})
        self.assertEqual(self.get("/app/v1/push/register", method="DELETE"), {"removed": False})
        self.apns.problem = "SHAFT_APNS_KEY_ID is not set (key: .supervisor/web/apns/AuthKey_<id>.p8)"
        err = self.error(self.api("/app/v1/push/register", "POST", data), 503, "push_off")
        self.assertEqual(err["message"], self.apns.problem)
        self.assertEqual(self.get("/app/v1/push/status")["problem"], self.apns.problem)

    def test_time_sensitive_registration_and_alert_cancel(self):
        import io
        from contextlib import redirect_stdout
        from supervisor import __main__ as cli
        from supervisor import urgent_alerts

        data = {"token": "ab" * 32, "env": "sandbox", "topic": apns.TOPIC, "platform": "ios"}
        path = "/app/v1/push/register"
        self.error(self.api(path, "POST", {**data, "time_sensitive": "unknown"}), 400, "bad_request")
        for state in ("disabled", "enabled", "unsupported"):
            self.assertEqual(self.get(path, method="POST", data={**data, "time_sensitive": state})
                             ["push"]["time_sensitive"], state)
        urgent_alerts.add("wisp", "Parcel arrives", ["parcel arrives"],
                          (urgent_alerts.now_at() + timedelta(days=1)).isoformat(), "Tell me at once", "api-example")

        def run_json(args, **kw):
            with redirect_stdout(io.StringIO()) as out:
                code = cli.main(args)
            return code, [json.loads(line) for line in out.getvalue().splitlines()]

        route = "/app/v1/urgent-alerts/wisp"
        with mock.patch("supervisor.actions.run_json", side_effect=run_json), \
                mock.patch.object(cli, "instance_root", return_value=self.inst / "wisp"):
            before = self.get(route)
            self.assertEqual(before["alerts"][0]["id"], "u1")
            self.assertEqual(before["devices"][0]["time_sensitive"], "unsupported")
            self.error(self.api(route + "/cancel", "POST", {"id": "bad"}), 400, "bad_request")
            self.error(self.api(route + "/cancel", "POST", {"id": "u9"}), 404, "not_found")
            after = self.get(route + "/cancel", method="POST", data={"id": "u1"})
            self.assertEqual(after["alerts"], [])
            self.assertEqual(after["ended"][0]["ended_by"], "operator")
            self.error(self.api(route + "/cancel", "POST", {"id": "u1"}), 409, "refused")

    def test_widget_registration_routes_and_refusals(self):
        path = "/app/v1/push/widgets"
        data = {"token": "ab" * 32, "env": "sandbox", "topic": apns.TOPIC}
        self.error(self.api(path, "POST", data, bearer=False), 401, "unpaired")
        self.error(self.api(path, "DELETE", bearer=False), 401, "unpaired")
        for change in ({"token": "bad"}, {"env": "dev"}, {"topic": "other"}, {"token": None}):
            self.error(self.api(path, "POST", {**data, **change}), 400, "bad_request")
        self.apns.problem = "push disabled"
        self.error(self.api(path, "POST", data), 503, "push_off")
        self.apns.problem = None
        self.assertEqual(self.get(path, method="POST", data=data), {"on": True})
        self.assertEqual(apns.widget_devices()[self.device]["token"], data["token"])
        self.assertEqual(self.apns.devices(), {})
        self.assertEqual(self.get(path, method="DELETE"), {"removed": True})
        self.assertEqual(self.get(path, method="DELETE"), {"removed": False})

    def test_operator_reminder_actions_refresh_widgets(self):
        path = "/app/v1/reminders"
        row = self.get(path, method="POST", data={"title": "Review"})["reminder"]
        apns.refresh_widgets.assert_called_once_with()
        for action, data in (("update", {"title": "Read"}), ("snooze", {"preset": "15m"}),
                             ("complete", {}), ("reopen", {}), ("cancel", {})):
            apns.refresh_widgets.reset_mock()
            self.get(f"{path}/{row['id']}/{action}", method="POST", data=data)
            apns.refresh_widgets.assert_called_once_with()

    def test_ignored_question_refreshes_widgets_and_a_read_mark_does_not(self):
        self.message("2026-11-03T14:02:00", "choice.md", "When should I start?", kind="question", read=False,
                     talk=None)
        self.assertEqual(self.get("/app/v1/waiting/ignore", method="POST", data={"questions": ["schoice.md"]})
                         ["ignored"], 1)
        apns.refresh_widgets.assert_called_once_with()
        apns.refresh_widgets.reset_mock()
        self.chat([turn("assistant", "2026-11-03T14:10:00", "Reply")])
        self.assertEqual(self.get("/app/v1/unread/read", method="POST", data={"conversations": [
            {"instance": "wisp", "cid": CID, "last": "2026-11-03T14:10:00"}]})["marked"], 1)
        apns.refresh_widgets.assert_not_called()

    def test_latest_takes_this_devices_events_with_the_chat_to_open(self):
        webpush._save_queue({self.device: {"pending": [
            {"title": "wisp replied", "body": "Done.", "url": "/i/wisp/chat", "tag": "wisp", "at": time.time()}]}})
        got = self.get("/app/v1/push/latest")
        self.assertEqual(got["events"], [{"title": "wisp replied", "body": "Done.", "url": "/i/wisp/chat", "tag": "wisp",
                                          "instance": "wisp", "cid": None}])
        self.assertEqual(got["badge"], 0)
        self.assertEqual(self.get("/app/v1/push/latest")["events"][0]["title"], "wisp replied")   # shown again
        self.assertEqual(self.get("/app/v1/push/latest", method="GET")["events"][0]["instance"], "wisp")
        webpush._save_queue({})
        self.assertEqual(self.get("/app/v1/push/latest")["events"], [{**webpush.NOTHING, "instance": None}])

    def test_latest_by_event_takes_only_that_pushs_message(self):
        event = {"title": "wisp says", "url": "/i/wisp/chat", "tag": "t", "at": time.time()}
        webpush._save_queue({self.device: {"pending": [{**event, "body": "one", "event": "a" * 16},
                                                       {**event, "body": "two", "event": "b" * 16}]}})
        path = "/app/v1/push/latest?instance=wisp&event="
        for ident, body in (("b", "two"), ("a", "one"), ("b", "two")):
            events = self.get(path + ident * 16)["events"]
            self.assertEqual([(e["body"], e["event"], e["instance"]) for e in events], [(body, ident * 16, "wisp")])
        self.assertEqual(self.get(path + "c" * 16)["events"], [])
        self.error(self.api(path + "../x"), 400, "bad_request")

    def approval(self, instance="wisp", hours=24, action=False):
        request = {"body": {"summary": "Example event", "attendees": [{"email": "guest@example.com"}]}}
        if action:
            request.update(action="example-action", action_class="staged")
        with mock.patch.object(calendar_proposals, "_notify"), \
             mock.patch.object(calendar_proposals, "PROPOSAL_HOURS", hours):
            return calendar_proposals.create(instance, "calendar_create",
                    {"account": "home", "calendar": "primary"}, "home/primary", request,
                    "Create: Example event", ["guest@example.com"], {})["id"]

    def test_approvals_list_soonest_first_with_etag_and_counts(self):
        later, sooner = self.approval(), self.approval("tundra", hours=1)
        expired = self.approval(hours=-1)
        with mock.patch.object(calendar_proposals, "_outcome"):
            path = "/app/v1/approvals"
            first = self.api(path)
        self.assertEqual(first.status, 200, first.body)
        data = json.loads(first.body)
        self.assertEqual(data["pending"], 2)
        self.assertEqual([(r["id"], r["state"]) for r in data["approvals"]],
                         [(sooner, "pending"), (later, "pending"), (expired, "expired")])
        self.assertEqual(self.api(path, headers={"if-none-match": first.headers["ETag"]}).status, 304)
        self.assertEqual(self.get("/app/v1/instances")["approvals"],
                         {"pending": 2, "by_instance": {"wisp": 1, "tundra": 1}})

    def test_approval_list_caps_recent_decisions_by_decision_time(self):
        self.approval()
        journal = self.sup / "calendar/proposals.jsonl"
        example = json.loads(journal.read_text())
        now = datetime.now().astimezone()
        past = [{**example, "id": f"{n:032x}", "state": "approved",
                 "created_at": (now - timedelta(hours=n + 2)).isoformat(),
                 "decided_at": (now - timedelta(minutes=31 - n)).isoformat(),
                 "outcome": {"raw": "Google answer"}} for n in range(32)]
        journal.write_text("".join(json.dumps(row) + "\n" for row in past))
        data = self.get("/app/v1/approvals")
        self.assertEqual(data["pending"], 0)
        self.assertEqual([(row["id"], row["result"]) for row in data["approvals"]],
                         [(f"{n:032x}", "Approved.") for n in range(31, 1, -1)])

    def test_decide_approvals_and_refuse_double_expired_and_unknown(self):
        approved, declined, overreach, failed, expired = (
            self.approval(), self.approval(), self.approval(action=True), self.approval(), self.approval(hours=-1))
        def post(pid, act):
            return self.api(f"/app/v1/approvals/{pid}/{act}", "POST", {})
        with mock.patch.object(calendar_proposals, "_outcome"), \
             mock.patch("supervisor.actions.overreach") as reject, \
             mock.patch.object(calendar_proposals, "_submit", side_effect=[
                 {"internal": "raw Google answer"}, RuntimeError("calendar unavailable")]) as submit:
            for pid, act, state in [(approved, "approve", "approved"), (declined, "decline", "declined"),
                                    (overreach, "overreach", "declined"), (failed, "approve", "failed")]:
                response = post(pid, act)
                self.assertEqual(response.status, 200, response.body)
                self.assertNotIn(b"raw Google answer", response.body)
                row = json.loads(response.body)["approval"]
                self.assertEqual((row["id"], row["state"]), (pid, state))
                if state == "failed":
                    self.assertIn("calendar unavailable", row["result"])
            self.error(post(approved, "approve"), 409, "refused")
            self.error(post(expired, "decline"), 409, "refused")
            self.error(post("a" * 32, "approve"), 404, "not_found")
        reject.assert_called_once_with("wisp", "example-action")
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(apns.refresh_widgets.call_count, 4)

    def test_latest_by_approval_and_apns_payload_keep_other_pushes_queued(self):
        pid = "b" * 32
        event = {"title": "wisp: approval needed", "body": "Create event",
                 "url": f"/calendar/proposals?proposal={pid}", "at": time.time()}
        webpush._save_queue({self.device: {"pending": [event, {**event, "url": "/i/wisp/chat"}]}})
        self.assertEqual(webpush.apns_payload(event, 0)["approval"], pid)
        path = f"/app/v1/push/latest?approval={pid}"
        for _ in range(2):
            events = self.get(path)["events"]
            self.assertEqual([e["approval"] for e in events], [pid])
        self.assertEqual([e["url"] for e in self.get("/app/v1/push/latest")["events"]], ["/i/wisp/chat"])
        self.error(self.api("/app/v1/push/latest?approval=../x"), 400, "bad_request")

    def test_latest_names_the_meeting_a_meeting_push_opens(self):
        webpush._save_queue({self.device: {"pending": [
            {"title": "Meeting ready: Example", "body": "Example Person", "url": webpush.meeting_url("m-20260101-1200-abcd"),
             "tag": "meeting-m-20260101-1200-abcd", "cid": None, "at": time.time()}]}})
        event = self.get("/app/v1/push/latest?meeting=m-20260101-1200-abcd")["events"][0]
        self.assertEqual((event["meeting"], event["instance"]), ("m-20260101-1200-abcd", None))
        self.error(self.api("/app/v1/push/latest?meeting=../x"), 400, "bad_request")

    def test_latest_takes_only_the_requested_instance_and_keeps_its_own_fallback(self):
        webpush._save_queue({self.device: {"pending": [
            {"title": "wisp replied", "body": "Done.", "url": "/i/wisp/chat", "tag": "wisp", "at": time.time()},
            {"title": "tundra asks", "body": "Which one?", "url": "/i/tundra/chat", "tag": "tundra-message",
             "at": time.time()}]}})
        self.assertEqual(self.get("/app/v1/push/latest?instance=wisp")["events"][0]["body"], "Done.")
        self.assertEqual(self.get("/app/v1/push/latest?instance=tundra")["events"][0]["body"], "Which one?")
        self.assertEqual(self.get("/app/v1/push/latest?instance=wisp")["events"][0]["body"], "Done.")
        self.assertEqual(self.get("/app/v1/push/latest?instance=ghost")["events"],
                         [{**webpush.NOTHING, "instance": None}])

    def test_latest_rejects_an_invalid_instance_before_taking_events(self):
        queued = {self.device: {"pending": [
            {"title": "wisp replied", "body": "Done.", "url": "/i/wisp/chat", "tag": "wisp", "at": time.time()}]}}
        webpush._save_queue(queued)
        for name in ("", "../wisp", "wisp/chat", "wisp space", "Wisp", "wisp_name", "a" * 32):
            self.error(self.api("/app/v1/push/latest?" + urllib.parse.urlencode({"instance": name})),
                       400, "bad_request")
        self.assertEqual(webpush._queue(), queued)


class MailboxTest(AppTest):
    path = "/app/v1/mailbox/key"

    status_path = "/app/v1/mailbox"

    def test_android_pairs_but_cannot_read_the_enabled_mailbox_key(self):
        device, secret = self.pair_app("desk-app", platform="android")
        self.assertEqual(web.devices()[device]["platform"], "android")
        self.get(self.status_path, method="POST", data={"on": True})
        self.error(self.api(self.path, bearer=f"Bearer {device}.{secret}"), 401, "unpaired")

    def test_off_by_default_and_can_switch_on_and_off(self):
        stored = self.sup / "web" / mailbox.FILENAME
        self.assertEqual(self.get(self.status_path), {"on": False})
        self.error(self.api(self.path), 404, "off")
        self.assertFalse(stored.exists())
        self.error(self.api(self.status_path, method="POST", data={"on": 1}), 400, "bad_request")
        self.assertEqual(self.get(self.status_path, method="POST", data={"on": True}), {"on": True})
        self.assertEqual(self.get(self.status_path), {"on": True})
        key = self.get(self.path)
        self.assertEqual(self.get(self.status_path, method="POST", data={"on": False}), {"on": False})
        self.assertFalse(stored.exists())
        self.error(self.api(self.path), 404, "off")
        self.get(self.status_path, method="POST", data={"on": True})
        self.assertNotEqual(self.get(self.path)["key"], key["key"])

    def test_courier_send_refuses_a_disabled_or_rotated_key_without_affecting_ordinary_send(self):
        self.get(self.status_path, method="POST", data={"on": True})
        old = self.get(self.path)["id"]
        self.get(self.status_path, method="POST", data={"on": False})
        self.error(self.send(mid="watch-off", mailbox_key_id=old), 409, "off")
        self.assertIsNone(web_chat.from_chat("wisp"))

        self.get(self.status_path, method="POST", data={"on": True})
        key = self.get(self.path)["id"]
        self.error(self.send(mid="watch-rotated", mailbox_key_id=old), 409, "off")
        self.assertIsNone(web_chat.from_chat("wisp"))

        self.assertEqual(self.send(mid="watch-current", mailbox_key_id=key).status, 200)
        # Disabling the mailbox does not affect a send through the ordinary iPhone road.
        self.get(self.status_path, method="POST", data={"on": False})
        self.chat([])
        self.assertEqual(self.send(mid="watch-iphone", cid=CID).status, 200)

    def test_concurrent_enables_share_one_private_key_and_redact_it(self):
        stored = self.sup / "web" / mailbox.FILENAME
        self.assertFalse(stored.exists())
        ready = threading.Barrier(2)

        def request():
            ready.wait(timeout=5)
            return self.api(self.status_path, method="POST", data={"on": True})

        with (mock.patch.object(mailbox, "_replace_key", wraps=mailbox._replace_key) as replace_key,
              ThreadPoolExecutor(max_workers=2) as pool):
            first, second = list(pool.map(lambda _: request(), range(2)))
            replace_key.assert_called_once_with(stored)
        for response in (first, second):
            self.assertEqual(json.loads(response.body), {"on": True})
        first = self.api(self.path)
        self.assertEqual(first.status, 200)
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        key = json.loads(first.body)
        self.assertEqual(set(key), {"id", "key"})
        self.assertRegex(key["id"], r"^[0-9a-f]{8}$")
        self.assertEqual(len(base64.b64decode(key["key"], validate=True)), 32)
        self.assertEqual(json.loads(stored.read_text()), key)
        self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
        self.assertEqual(redact.scrub(first.body.decode(), redact.secret_values(env={})),
                         (json.dumps({"id": key["id"], "key": "[redacted:SHAFT_MAILBOX_KEY]"}), 1))

    def test_requires_native_bearer(self):
        cookie = self.paired()
        for path, method in ((self.path, "GET"), (self.status_path, "GET"), (self.status_path, "POST")):
            data = {"on": True} if method == "POST" else None
            self.error(self.api(path, method=method, data=data, bearer=False), 401, "unpaired")
            self.error(self.api(path, method=method, data=data, bearer=False, cookie=cookie), 401, "unpaired")
            self.error(self.api(path, method=method, data=data, bearer=f"Bearer {cookie.partition('=')[2]}"),
                       401, "unpaired")
        self.assertFalse((self.sup / "web" / mailbox.FILENAME).exists())

    def test_unpair_leaves_the_mailbox_off(self):
        dev, secret = self.pair_app("mac-app", "macos")
        self.get("/app/v1/unpair", method="POST")
        other = f"Bearer {dev}.{secret}"
        self.assertEqual(self.get(self.status_path, bearer=other), {"on": False})
        self.error(self.api(self.path, bearer=other), 404, "off")

    def test_unpair_replaces_the_key_and_refuses_the_removed_device(self):
        dev, secret = self.pair_app("mac-app", "macos")
        other = f"Bearer {dev}.{secret}"
        self.get(self.status_path, method="POST", data={"on": True})
        old = self.get(self.path)
        self.get("/app/v1/unpair", method="POST")
        self.error(self.api(self.path), 401, "unpaired")
        new = self.get(self.path, bearer=other)
        self.assertNotEqual(old["id"], new["id"])
        self.assertNotEqual(old["key"], new["key"])
        self.assertEqual(web.unpair("unknown-device"), 0)
        self.assertEqual(self.get(self.path, bearer=other), new)
        browser = web.device_from_cookie(self.paired())[0]
        self.assertEqual(web.unpair(browser), 1)
        self.assertNotEqual(self.get(self.path, bearer=other)["id"], new["id"])

    def test_a_device_removed_after_bearer_validation_cannot_read_the_replacement(self):
        self.get(self.status_path, method="POST", data={"on": True})
        check_bearer = app_api.device

        def unpair_after_check(req):
            dev = check_bearer(req)
            web.unpair(dev)
            return dev

        with mock.patch.object(app_api, "device", side_effect=unpair_after_check):
            self.error(self.api(self.path), 401, "unpaired")


# -- the fixtures the Swift side decodes (§13.5) -------------------------------------------------------------------------
class FixturesTest(AppTest):
    """Representative answers, serialised by the server itself: SHAFTKit's tests decode every one. A checked-in
    fixture that differs fails here; SHAFT_UPDATE_FIXTURES=1 rewrites them (then the Swift tests must decode them)."""

    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Rome"
        time.tzset()
        self.addCleanup(self._restore_tz)
        super().setUp()
        self.paired_since("2026-11-03T12:00:00")
        self.out: dict[str, object] = {}

    def _restore_tz(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def keep(self, name: str, value) -> None:
        self.out[name] = value

    def scenario(self) -> None:
        """The contract's own example chat (docs/app-api.md §4.9), with a few more of each kind."""
        self.message("2026-11-03T14:02:30", "20261103-140230-118204-from-wisp.md",
                     "Should the nightly report keep the per-account lines?", kind="question", read=False)
        self.message("2026-11-03T14:03:01", "20261103-140301-552019-from-operator.md",
                     "Look at the March reconciliation when you have time.", frm="operator", to="wisp",
                     via=messages.BACKGROUND, mid="5e2d9c1b-7a3f-4e60-8b2d-1c9f0a7e3d54", read=False)
        self.rating("f-6a0c2e4b8d1f3a5c7e9b0d2f", {"kind": "chat", "chat": CID, "k": 1}, "up", "2026-11-03T14:01:12")

    def base_turns(self) -> list[dict]:
        return [
            turn("user", "2026-11-03T13:58:40", "...", shown=app_api.quote_text(
                "Yes, once the tests pass. This is the failing run:",
                [{"quote": "Ship the ledger fix today?", "answer": "", "doc": ""}]),
                 mid="0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b",
                 attachments=[{"name": "ci-run.png", "path": "instances/wisp/attachments/from-operator/x/ci-run.png",
                               "bytes": 48213}]),
            turn("assistant", "2026-11-03T14:01:12",
                 "The failure is the rounding in `net_daily`. Fixed and pushed; the summary is in **ledger.md**.",
                 activity=["read_file notes/docs/ledger.md", "run tests: 412 passed"],
                 docs=[{"path": "ledger.md", "created": False}], answered=[{"id": "c3", "doc": "ledger.md"}]),
            turn("user", "2026-11-03T14:05:50", "Rerun the report for October.", shown="Rerun the report for October.",
                 mid="a41c7e09-3b2d-4f8e-9c61-0d5b7a2e4f13", via="voice"),          # spoken (via)
        ]

    def test_write_or_check_the_fixtures(self):
        self.scenario()
        turns = self.base_turns()
        mids = ["0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b", "a41c7e09-3b2d-4f8e-9c61-0d5b7a2e4f13"]
        # idle: a plain answered chat
        idle = self.chat(turns + [turn("assistant", "2026-11-03T14:06:40", "October is done: 214 accounts.",
                                       activity=["run report --month 2026-10"])], mids=mids)
        from supervisor import pinned_cards
        with mock.patch.object(web_chat, "_now", return_value="2026-11-03T14:06:40"):
            pinned_cards.pin("wisp", CID, "example", "Example", "## Current step")
            pinned_cards.pin("wisp", CID, "old", "Earlier step", "Done.")
            pinned_cards.close("wisp", CID, "old", "operator")
        self.keep("idle", self.get(f"/app/v1/chat/wisp/{CID}"))
        # The other scenarios reuse the thread id and describe independent conversations.
        (self.sup / "web" / "cards" / f"{CID}.json").unlink()
        # failed: the contract's failed reply with a safe Retry, a stopped one and an unsafe one
        failed = turns + [
            turn("assistant", "2026-11-03T14:06:40", "", note="error: CloudError: OpenRouter HTTP 502 (tools_ran=false)",
                 note_kind="model", note_retry=True, retry_text="Rerun the report for October."),
            turn("user", "2026-11-03T14:07:00", "Try the summary.", shown="Try the summary."),
            turn("assistant", "2026-11-03T14:07:30", "Half an answer", note="error: ConnectionResetError: reset",
                 note_kind="connection", note_retry=False, retry_text="Try the summary."),
            turn("user", "2026-11-03T14:08:00", "Long job.", shown="Long job."),
            turn("assistant", "2026-11-03T14:08:20", "", note="stopped by you", note_kind="stopped"),
        ]
        self.chat(failed, mids=mids)
        self.keep("failed", self.get(f"/app/v1/chat/wisp/{CID}"))
        # live, then a partial when only the reply moved; queued while it runs
        live = self.chat(turns, state="replying", mids=mids,
                         reply={"started": "2026-11-03T14:07:02", "activity": ["read_file notes/docs/ledger.md",
                                                                                 "run report --month 2026-10"],
                                "answer": "October's report is running; so far",
                                "said": ["I'll look at the ledger, then run October's report."]})
        first = self.get(f"/app/v1/chat/wisp/{CID}")
        self.keep("live", first)
        live["reply"].update(activity=live["reply"]["activity"] + ["write notes/docs/october.md"],
                             answer="October's report is running; so far 214 accounts reconciled.")
        web_chat.save(live)
        self.keep("live-partial", self.get(f"/app/v1/chat/wisp/{CID}?since={first['version']}&live={first['live']}&wait=0"))
        live["queued"] = [{"role": "user", "content": "And send me the totals.", "shown": "And send me the totals.",
                           "mid": "9d3e0f2a-6b1c-4a7d-8e5f-3c2b1a0d9e8f", "attachments": [
                               {"name": "totals.csv", "path": "instances/wisp/attachments/from-operator/y/totals.csv",
                                "bytes": 1200}]}]
        live["mids"] = mids + ["9d3e0f2a-6b1c-4a7d-8e5f-3c2b1a0d9e8f"]
        web_chat.save(live)
        self.keep("queued", self.get(f"/app/v1/chat/wisp/{CID}"))
        # quotes: several Reply cards, one from a document, made into the text on the server
        self.chat([turn("user", "2026-11-03T14:10:00", "...", mid="c1a2b3c4-0000-4000-8000-000000000001",
                        shown=app_api.quote_text("Thanks.", [
                            {"quote": "Should the nightly report keep the per-account lines?", "answer": "Yes.",
                             "doc": ""},
                            {"quote": "Net daily totals are rounded once,\nat the end.", "answer": "Per account.",
                             "doc": "ledger.md"}]))])
        self.keep("quotes", self.get(f"/app/v1/chat/wisp/{CID}"))
        # attachments both ways
        self.message("2026-11-03T14:11:00", "20261103-141100-000001-from-wisp.md", "The chart and the data.",
                     attachments=[{"name": "chart.png", "path": "instances/wisp/out/chart.png", "bytes": 20480},
                                  {"name": "data.csv", "path": "instances/wisp/out/data.csv", "bytes": 512},
                                  {"name": "report.pdf", "path": "instances/wisp/out/report.pdf", "bytes": 90000}])
        self.chat([turn("user", "2026-11-03T14:10:30", "...", shown="Two files.", mid="c1a2b3c4-0000-4000-8000-000000000002",
                        attachments=[{"name": "ci-run.png", "path": "instances/wisp/a/ci-run.png", "bytes": 48213},
                                     {"name": "notes.md", "path": "instances/wisp/a/notes.md", "bytes": 300}])])
        self.keep("attachments", self.get(f"/app/v1/chat/wisp/{CID}"))
        # sent: what it sent (a message, an answered question), what was left for its next cycle
        self.message("2026-11-03T14:12:00", "20261103-141200-000001-from-wisp.md", "Answered question?",
                      kind="question", read=True)
        # ... and its cycle's answer to work queued in this thread (send_message's conversation): part of the thread
        self.message("2026-11-03T14:13:00", "20261103-141300-000001-from-wisp.md", "March reconciles: 3 lines moved.",
                     talk=None, thread=CID)
        self.chat([turn("user", "2026-11-03T14:01:00", "hi", shown="hi")])
        self.keep("sent", self.get(f"/app/v1/chat/wisp/{CID}"))
        # from: an answer for a thread that had ended shows in From, linked to it (re)
        self.chat([turn("user", "2026-11-03T09:00:00", "Check the fees", shown="Check the fees")],
                  state="ended", cid="web-00000000000000e1", created="2026-11-03T09:00:00", title="Fees",
                  ended="2026-11-03T09:30:00")                       # web_chat.end always stamps it
        self.message("2026-11-03T14:14:00", "20261103-141400-000001-from-wisp.md", "The fees match the contract.",
                     talk=None, re="web-00000000000000e1")
        self.keep("from", self.get("/app/v1/from/wisp"))
        # feedback: a rating sent, one pending with the next message, one on a message; a turn that carried one
        self.rating("f-111111111111111111111111", {"kind": "chat", "chat": CID, "k": 3}, "down", "2026-11-03T14:06:40",
                    reason="Wrong month")
        self.rating("f-222222222222222222222222", {"kind": "message", "file": "20261103-140230-118204-from-wisp.md"},
                    "up", "2026-11-03T14:02:30", reason="Good question", sent="2026-11-03T14:09:00")
        self.chat(turns + [turn("assistant", "2026-11-03T14:06:40", "September's report."),
                           turn("user", "2026-11-03T14:20:00", "...", shown="", feedback=["f-333333333333333333333333"])],
                  mids=mids, pending_feedback=[{"id": "f-111111111111111111111111", "note": "n"}])
        self.keep("feedback", self.get(f"/app/v1/chat/wisp/{CID}"))
        # Since 2026-11-11 every ended thread is archived, including the last active one; it cannot be cleared.
        # ended, and earlier: a long chat's window
        self.chat(turns + [turn("assistant", "2026-11-03T14:06:40", "Done.")], state="ended", ended="2026-11-03T14:30:00",
                  mids=mids)
        self.keep("ended", self.get(f"/app/v1/chat/wisp/{CID}"))
        self.keep("chats", self.get("/app/v1/chats/wisp"))
        # cleared: the thread started fresh at its clear (web_chat.clear): a "cleared" line, then what came after
        self.chat(turns + [turn("assistant", "2026-11-03T14:06:40", "Done."),
                           turn("user", "2026-11-03T14:20:00", "New topic.", shown="New topic."),
                           turn("assistant", "2026-11-03T14:20:30", "Fresh answer.")],
                  mids=mids, clears=[{"at": "2026-11-03T14:10:00", "turn": len(turns) + 1}])
        self.keep("cleared", self.get(f"/app/v1/chat/wisp/{CID}"))
        many = [turn("user" if k % 2 == 0 else "assistant", f"2026-11-02T{9 + k // 60:02d}:{k % 60:02d}:00",
                     f"Answer {k}." if k % 2 else "", shown=f"Message {k}.") for k in range(84)]
        self.chat(many, cid="web-0000000000000084", created="2026-11-02T09:00:00")
        self.keep("earlier", self.get("/app/v1/chat/wisp/web-0000000000000084"))
        # the chat list, documents and comments, push
        self.chat(turns + [turn("assistant", "2026-11-03T14:06:40", "Done.")], mids=mids,
                  saved_docs={"ledger.md": {"sha": "old", "text": "# Ledger\n\nRounded per account.\n",
                                            "ts": "2026-11-03T13:40:00", "added": ["Rounded per account."]}})
        from supervisor import questions
        # The feed fixtures above show this question open. The sidebar fixture shows it after an answer.
        with mock.patch.object(questions, "answers", return_value={
            "20261103-140230-118204-from-wisp.md": {"answer": {"picked": [], "other": "Yes."}},
        }):
            self.keep("instances", self.get("/app/v1/instances"))
        # a thread pinned to the top (§3.1): the answer is the instance's threads, pinned first, the rest by last update
        self.keep("threads", self.get("/app/v1/threads/wisp/pin", method="POST", data={"id": CID, "pinned": True}))
        ledger = "# Ledger\n\nNet daily totals are rounded once, at the end.\n"
        for path, text in (("ledger.md", ledger), ("reports/october.md", "# October\n")):
            p = self.inst / "wisp" / "notes" / "docs" / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            os.utime(p, (1793710800.0, 1793710800.0))
        store = {"next": 4, "notices": [], "threads": {
            "c3": {"doc": "ledger.md", "by": "operator", "state": "open", "sha": "0" * 64,
                   "anchor": {"exact": "rounded once, at the end", "prefix": "Net daily totals are ", "suffix": ".",
                              "start": 30},
                   "created": "2026-11-03T13:50:12", "unsectioned": [], "posts": [
                       {"pid": "p-1e2d3c4b5a697887", "by": "operator", "text": "Per account or overall?",
                        "ts": "2026-11-03T13:50:12", "sent": None, "seen": f"{CID}#1"},
                       {"pid": "p-9a8b7c6d5e4f3021", "by": "wisp", "text": "Per account, then summed.",
                        "ts": "2026-11-03T14:01:12", "sent": None, "turn": f"{CID}#1", "suggestions": [
                            {"old": "rounded once, at the end", "new": "summed per account, then rounded once",
                             "state": "open"},
                            {"old": "# Ledger (old)", "new": "# Ledger", "state": "rejected"}]}]},
            "c2": {"doc": "ledger.md", "by": "wisp", "state": "resolved", "sha": docs.sha(ledger.encode()),
                   "anchor": None, "created": "2026-11-03T13:00:00", "unsectioned": [f"{CID}#1"], "posts": [
                       {"pid": "p-0000000000000002", "by": "wisp", "text": "Is this the right place?",
                        "ts": "2026-11-03T13:00:00", "sent": None, "turn": "message:20261103-130000-1-from-wisp.md"}]},
            "c1": {"doc": "reports/october.md", "by": "operator", "state": "open", "sha": "1" * 64, "anchor": None,
                   "created": "2026-11-03T12:30:00", "unsectioned": [], "posts": [
                       {"pid": "p-0000000000000001", "by": "operator", "text": "Add the totals.",
                        "ts": "2026-11-03T12:30:00", "sent": "inbox/20261103-123000-1-from-operator.md"}]}}}
        (self.sup / "web" / "comments").mkdir(parents=True, exist_ok=True)
        (self.sup / "web" / "comments" / "wisp.json").write_text(json.dumps(store))
        self.get("/app/v1/docs/wisp/favorite", method="POST", data={"path": "ledger.md", "favorite": True})  # §10.5.1
        self.get("/app/v1/docs/wisp/pin", method="POST", data={"path": "reports/october.md", "pinned": True})  # §10.5.2
        self.keep("docs", self.get(f"/app/v1/docs/wisp?cid={CID}"))
        self.keep("doc-comments", self.get(f"/app/v1/docs/wisp/doc?path=ledger.md&cid={CID}"))
        shutil.rmtree(self.sup / "web" / "doc-history")      # what reading it just kept: these two versions instead
        with doc_history.lock("wisp", "ledger.md"):
            doc_history.record("wisp", "ledger.md", "# Ledger\n\nNet totals are rounded.\n", docs.sha(b"first"), "wisp")
            doc_history.record("wisp", "ledger.md", ledger, docs.sha(ledger.encode()), "operator")
        index, = (self.sup / "web" / "doc-history" / "wisp").glob("*/index.jsonl")
        rows = [{**json.loads(line), "at": f"2026-11-03T13:0{i}:00+00:00"}
                for i, line in enumerate(index.read_text().splitlines())]
        index.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.keep("doc-versions", self.get("/app/v1/docs/wisp/versions?path=ledger.md"))
        self.keep("doc-version", self.get("/app/v1/docs/wisp/version?path=ledger.md&id=2"))
        art = self.inst / "wisp" / "notes" / "artifacts" / "ledger-board"
        art.mkdir(parents=True)
        (art / "index.html").write_text('<!doctype html><html><head><title>Ledger board</title>'
                                        '<script src="draw.js"></script></head><body><svg id="c"></svg></body></html>')
        (art / "draw.js").write_text("document.title += ' · ' + window.SHAFT_DATA.total;")
        (art / "data.json").write_text('{"total": 1234.5, "days": [["2026-11-02", 600], ["2026-11-03", 634.5]]}')
        for f in art.iterdir():
            os.utime(f, (1793710800.0, 1793710800.0))
        self.keep("pin", self.get("/app/v1/artifacts/wisp/pin", method="POST",
                                  data={"slug": "ledger-board", "pinned": True}))
        self.keep("artifacts", self.get("/app/v1/artifacts/wisp"))
        self.keep("artifact-page", self.get("/app/v1/artifacts/wisp/page?slug=ledger-board"))
        webpush._save_queue({self.device: {"pending": [
            {"title": "wisp replied", "body": "Done.", "url": "/i/wisp/chat", "tag": "wisp", "at": time.time()},
            {"title": "wisp asks", "body": "Should the nightly report keep the per-account lines?",
             "url": "/i/wisp/chat", "tag": "wisp-ask", "at": time.time()}]}})
        self.keep("push-latest", self.get("/app/v1/push/latest"))
        self.keep("errors", self.errors(first))
        link = web.new_pairing("fixture-app")
        with mock.patch.object(web.secrets, "token_hex", return_value="0123456789abcdef"), \
                mock.patch.object(web.secrets, "token_urlsafe", return_value="fixture-secret"):
            self.keep("pair", self.get("/app/v1/pair", method="POST", bearer=False,
                                       data={"link": link, "platform": "ios"}))
        with (mock.patch.object(mailbox.secrets, "token_hex", return_value="01234567"),
              mock.patch.object(mailbox.secrets, "token_bytes", return_value=bytes(32))):
            self.get("/app/v1/mailbox", method="POST", data={"on": True})
            self.keep("mailbox-key", self.get("/app/v1/mailbox/key"))
        self.keep("send", json.loads(self.send(text="Fixture message.", cid=CID).body))
        with mock.patch.object(feedback.secrets, "token_hex", return_value="0" * 24):
            self.keep("feedback-response", self.get("/app/v1/feedback/wisp", method="POST",
                      data={"op": "rate", "kind": "chat", "cid": CID, "k": 1, "thumb": "up"}))
        self.chat([turn("user", "2026-11-03T14:05:50", "Again.", shown="Again.", retried=True),
                   turn("assistant", "2026-11-03T14:06:40", "", retried=True),
                   turn("user", "2026-11-03T14:07:02", "Again.", shown="Again.")])
        self.keep("retried", self.get(f"/app/v1/chat/wisp/{CID}"))
        self.cycles_scenario()
        with mock.patch.object(projects, "datetime", _FixtureNow):   # a project's hours left, as at a fixed moment
            self.keep("plan", self.get("/app/v1/plan/wisp"))
        self.keep("cycles", self.get("/app/v1/cycles/wisp"))
        self.keep("cycle", self.get("/app/v1/cycles/wisp/2026-11-03T13:58:40"))
        self.keep("stream", self.stream_events())
        self.check()

    def stream_events(self) -> list[dict]:
        """A voice turn's stream (§6.1) as the server writes it: every event type, decoded from its SSE lines."""
        chat = self.chat([turn("user", "2026-11-03T14:30:00", "Weather?", shown="Weather?", via="voice")],
                         state="replying", reply={"started": "2026-11-03T14:30:01", "activity": [], "answer": ""})
        relay = web_chat.Relay(chat["id"])
        relay.id = "3f0c9e21a4b7d658"
        web_chat._streams[chat["id"]] = relay
        self.addCleanup(web_chat._streams.clear)
        for kind, fields in (("status", {"phase": "model", "detail": "thinking"}), ("draft", {"text": "Let me look."}),
                             ("step_end", {"answer": False}), ("tool_start", {"name": "read_file"}),
                             ("tool_end", {"name": "read_file", "ok": True}),
                             ("draft", {"text": "It is sunny in Milan."}), ("step_end", {"answer": True})):
            relay.emit(kind, **fields)
        relay.close_stream("It is sunny in Milan.", None)
        r = self.api(f"/app/v1/chat/wisp/stream?cid={CID}")
        self.assertEqual(r.status, 200, r.body)
        raw = b"".join(r.stream).decode()
        return [json.loads(line[6:]) for line in raw.split("\n") if line.startswith("data: ")]

    def errors(self, feed: dict) -> dict:
        """One answer of each error code, as the server gives it."""
        out = {}

        def grab(name, r):
            self.assertGreaterEqual(r.status, 400, (name, r.body))
            out[name] = {"status": r.status, "body": json.loads(r.body)}
        grab("unpaired", self.api("/app/v1/instances", bearer=False))
        grab("login", self.api("/app/v1/instances", login="someone@example.com"))
        grab("host", self.api("/app/v1/instances", host="evil.example.com"))
        grab("pair_expired", self.api("/app/v1/pair", "POST", {"token": "used", "platform": "ios"}, bearer=False))
        grab("bad_request", self.api("/app/v1/chat/wisp?wait=99"))
        grab("not_found", self.api("/app/v1/chat/ghost"))
        grab("method", self.api("/app/v1/instances", "POST", {}))
        grab("refused", self.api("/app/v1/chat/wisp/stop", "POST", {"cid": CID}))
        grab("stale", self.api("/app/v1/docs/wisp/save", "POST", {"path": "ledger.md", "text": "mine\n", "sha": "old"}))
        p = self.inst / "wisp" / "notes" / "docs" / "huge.md"
        p.write_text("x" * (docs.MAX_BYTES + 1))
        grab("too_big", self.api("/app/v1/docs/wisp/doc?path=huge.md"))
        grab("stale_version", self.api("/app/v1/chat/wisp/seen", "POST", {"version": feed["version"], "cid": CID}))
        grab("not_replying", self.api("/app/v1/chat/wisp/stream"))
        out["too_large"] = {"status": 413, "body": json.loads(app_api.error(
            413, "too_large", f"Too large: at most {(messages.ATTACH_MAX_TOTAL + 1_000_000) // 1_000_000} MB can be "
                              "sent at once.").body)}
        with mock.patch.object(web_chat, "feed", side_effect=RuntimeError("boom")):
            grab("internal", self.api("/app/v1/chat/wisp"))
        self.apns.problem = "SHAFT_APNS_KEY_ID is not set"
        grab("push_off", self.api("/app/v1/push/register", "POST", {"token": "ab", "env": "sandbox", "topic": "t",
                                                                     "platform": "ios"}))
        self.assertEqual({v["body"]["error"]["code"] for v in out.values()},
                         {"unpaired", "login", "host", "pair_expired", "bad_request", "not_found", "method", "refused",
                          "stale", "too_big", "stale_version", "too_large", "internal", "push_off", "not_replying"})
        return out

    def check(self) -> None:
        names = {"idle", "live", "live-partial", "queued", "quotes", "attachments", "sent", "feedback", "failed",
                 "earlier", "ended", "cleared", "instances", "threads", "docs", "doc-comments", "doc-versions", "doc-version", "artifacts", "artifact-page", "pin", "push-latest", "errors", "pair", "chats",
                 "send", "feedback-response", "retried", "plan", "cycles", "cycle", "stream", "from", "mailbox-key"}
        self.assertEqual(set(self.out), names)
        write_or_check_fixtures(self, self.out)


def write_or_check_fixtures(case: unittest.TestCase, out: dict[str, object]) -> None:
    """The server's answers `out` ({fixture name: JSON}) against the checked-in fixtures; SHAFT_UPDATE_FIXTURES=1 rewrites
    them instead (then the Swift tests must decode them). test_app_api_setup writes the setup ones the same way."""
    if os.environ.get("SHAFT_UPDATE_FIXTURES") == "1":
        FIXTURES.mkdir(exist_ok=True)
        for name, value in out.items():
            (FIXTURES / f"{name}.json").write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
        return
    for name, value in out.items():
        path = FIXTURES / f"{name}.json"
        case.assertTrue(path.is_file(), f"{path} is missing: SHAFT_UPDATE_FIXTURES=1 writes it")
        case.assertEqual(json.loads(path.read_text()), value,
                         f"{path.name} is not what the server answers now: if the change is meant, rewrite the "
                         "fixtures (SHAFT_UPDATE_FIXTURES=1) and make the Swift side decode them")


if __name__ == "__main__":
    unittest.main()
