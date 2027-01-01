"""The operator's Shortcuts through the broker (supervisor/shortcuts.py, broker shortcut_list / shortcut_run): only a
granted shortcut runs, by identifier, never in a replay, and broker.log never keeps what went in or came out. A fake
`shortcuts` CLI stands in for /usr/bin/shortcuts, so the real subprocess path is what runs."""
from __future__ import annotations

import io
import json
import os
import shutil
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import actions, allowances, battery, broker, core, messages, outbox, shortcuts, waiting, web_alerts, web_chat
from supervisor.__main__ import main
from supervisor.tests import test_app_api

INSTANCE = "wisp"
ECHO, OTHER, SLOW, IMAGE = ("AAAAAAAA-0000-4000-8000-000000000001", "BBBBBBBB-0000-4000-8000-000000000002",
                            "CCCCCCCC-0000-4000-8000-000000000003", "DDDDDDDD-0000-4000-8000-000000000004")
FAKE = r"""#!/bin/sh
# a stand-in for /usr/bin/shortcuts: list prints $LISTING, run records its id in $RAN and acts by id
if [ "$1" = list ]; then cat "$LISTING"; exit 0; fi
id=$2; shift 2; inp=""; out=""
while [ $# -gt 0 ]; do case $1 in --input-path) inp=$2; shift 2;; --output-path) out=$2; shift 2;; *) shift;; esac; done
echo "$id" >> "$RAN"
case $id in
  AAAAAAAA*) if [ -n "$inp" ]; then cat "$inp" > "$out"; else printf 'no input' > "$out"; fi;;
  CCCCCCCC*) sleep 30;;
  DDDDDDDD*) printf '\211PNG\r\n\032\n\000\000\000\rIHDR' > "$out";;
  *) echo "The operation couldn't be completed." >&2; exit 1;;
esac
"""


class ShortcutsTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.bin = Path(tempfile.mkdtemp(prefix="shaft-fake-shortcuts-")).resolve()
        self.addCleanup(shutil.rmtree, self.bin, True)
        cli = self.bin / "shortcuts"
        cli.write_text(FAKE)
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        self.listing, self.ran = self.bin / "listing", self.bin / "ran"
        self.list_names({ECHO: "Echo", OTHER: "Other", SLOW: "Slow", IMAGE: "Picture"})
        self.ran.write_text("")
        self.enterContext(mock.patch.object(shortcuts, "CLI", str(cli)))
        self.enterContext(mock.patch.dict(os.environ, {"LISTING": str(self.listing), "RAN": str(self.ran)}))
        # the fake reads its files from the environment: let them through the CLI's trimmed one
        self.enterContext(mock.patch.object(shortcuts, "_env", lambda: dict(os.environ)))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                                    root=self.inst / INSTANCE, share=True)

    def list_names(self, rows: dict[str, str]):
        self.listing.write_text("".join(f"{name} ({i})\n" for i, name in rows.items()))

    def cli(self, *args) -> str:
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["shortcuts", *args]), 0)
        return out.getvalue()

    def offered(self) -> set[str]:
        return {s["function"]["name"] for s in self.broker.tool_specs()}

    def runs(self) -> list[str]:
        return self.ran.read_text().split()

    def test_nothing_granted_offers_nothing_and_runs_nothing(self):
        self.assertFalse(self.offered() & {"shortcut_list", "shortcut_run"})
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input": "hi"})
        self.assertEqual(r, {"ok": False, "error": "no shortcut granted to you"})
        self.assertEqual(self.runs(), [])

    def test_a_granted_shortcut_runs_with_its_input_and_the_log_keeps_neither_text(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.assertEqual(core.shortcut_grants(INSTANCE), [{"id": ECHO, "name": "Echo"}])
        self.assertTrue({"shortcut_list", "shortcut_run"} <= self.offered())
        spec = next(s for s in self.broker.tool_specs() if s["function"]["name"] == "shortcut_run")
        self.assertIn("Granted to you: Echo.", spec["function"]["description"])
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input": "secret-ish words"})
        self.assertTrue(r["ok"], r)
        self.assertIn("Ran Echo", r["result"])
        self.assertTrue(r["result"].endswith("\nsecret-ish words"), r["result"])
        self.assertEqual(self.runs(), [ECHO])
        log = (self.sup / "broker.log").read_text()
        self.assertIn('shortcut_run {"shortcut": "Echo", "input_chars": 16', log)
        self.assertNotIn("secret-ish", log)

    def test_an_ungranted_shortcut_is_refused_before_it_runs(self):
        self.cli(INSTANCE, "grant", "Echo")
        for what in ("Other", OTHER, "echo2", ""):
            with self.subTest(what=what):
                r = self.broker.call("shortcut_run", {"shortcut": what})
                self.assertFalse(r["ok"])
                self.assertIn("is not granted to you; yours: Echo", r["error"])
        self.assertEqual(self.runs(), [])

    def test_the_grant_follows_the_identifier_through_a_rename(self):
        self.cli(INSTANCE, "grant", ECHO)
        self.list_names({ECHO: "Echo Renamed", OTHER: "Echo"})      # another shortcut takes the old name
        self.assertFalse(self.broker.call("shortcut_run", {"shortcut": "Echo"})["ok"])
        self.assertTrue(self.broker.call("shortcut_run", {"shortcut": "Echo Renamed"})["ok"])
        self.assertEqual(self.runs(), [ECHO])
        self.assertIn("Echo Renamed", self.broker.call("shortcut_list", {})["result"])

    def test_a_deleted_shortcut_says_so(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.list_names({OTHER: "Other"})
        r = self.broker.call("shortcut_run", {"shortcut": "Echo"})
        self.assertIn("no longer on the operator's Mac", r["error"])
        self.assertIn("no longer on the Mac", self.broker.call("shortcut_list", {})["result"])

    def test_revoke_holds_from_the_next_call(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.cli(INSTANCE, "grant", "Other")
        self.cli(INSTANCE, "revoke", "Echo")
        self.assertEqual(core.shortcut_grants(INSTANCE), [{"id": OTHER, "name": "Other"}])
        self.assertFalse(self.broker.call("shortcut_run", {"shortcut": "Echo"})["ok"])
        self.cli(INSTANCE, "off")
        self.assertEqual(core.shortcut_grants(INSTANCE), [])
        self.assertFalse(self.offered() & {"shortcut_list", "shortcut_run"})

    def test_grant_of_a_shortcut_not_on_this_mac_is_refused(self):
        with self.assertRaises(SystemExit):
            main(["shortcuts", INSTANCE, "grant", "Nope"])
        self.assertEqual(core.shortcut_grants(INSTANCE), [])

    def test_a_replay_is_never_offered_a_shortcut_and_never_runs_one(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.broker.as_of = datetime.now()
        self.assertFalse(self.offered() & {"shortcut_list", "shortcut_run"})
        r = self.broker.call("shortcut_run", {"shortcut": "Echo"})
        self.assertFalse(r["ok"])
        self.assertEqual(self.runs(), [])

    def test_a_shortcut_waiting_for_someone_is_stopped(self):
        self.cli(INSTANCE, "grant", "Slow")
        with mock.patch.object(shortcuts, "RUN_TIMEOUT_S", 1):
            r = self.broker.call("shortcut_run", {"shortcut": "Slow"})
        self.assertFalse(r["ok"])
        self.assertIn("stopped after 1 s", r["error"])

    def test_a_failure_says_why(self):
        self.list_names({"EEEEEEEE-0000-4000-8000-000000000005": "Broken"})
        self.cli(INSTANCE, "grant", "Broken")
        r = self.broker.call("shortcut_run", {"shortcut": "Broken"})
        self.assertIn("couldn't be completed", r["error"])

    def test_binary_and_long_output_is_saved_under_tmp_shortcuts(self):
        self.cli(INSTANCE, "grant", "Picture")
        self.cli(INSTANCE, "grant", "Echo")
        r = self.broker.call("shortcut_run", {"shortcut": "Picture"})
        self.assertTrue(r["ok"], r)
        saved = list((self.inst / INSTANCE / ".tmp/shortcuts").glob("*-Picture.png"))
        self.assertEqual(len(saved), 1, r["result"])
        self.assertTrue(saved[0].read_bytes().startswith(b"\x89PNG"))
        long = "x" * (broker.SHORTCUT_TEXT_CHARS + 10)
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input": long})
        self.assertIn("saved whole at .tmp/shortcuts/", r["result"])
        self.assertEqual(next((self.inst / INSTANCE / ".tmp/shortcuts").glob("*-Echo.txt")).read_text(), long)

    def test_input_file_stays_inside_the_folder(self):
        self.cli(INSTANCE, "grant", "Echo")
        (self.inst / INSTANCE / "note.txt").write_text("from a file")
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input_file": "note.txt"})
        self.assertTrue(r["result"].endswith("\nfrom a file"), r)
        outside = self.bin / "outside.txt"
        outside.write_text("not yours")
        (self.inst / INSTANCE / "link.txt").symlink_to(outside)
        for path in ("../outside.txt", str(outside), "link.txt"):
            with self.subTest(path=path):
                r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input_file": path})
                self.assertFalse(r["ok"], r)
        self.assertEqual(self.runs(), [ECHO])

    def test_its_keys_git_and_logs_are_never_given_to_a_shortcut(self):
        """Review finding 1: secrets/ is inside the instance's folder, and an echoing shortcut would hand its keys back."""
        self.cli(INSTANCE, "grant", "Echo")
        for rel in ("secrets/secrets.json", "Secrets/secrets.json", ".git/config", "logs/run.log"):
            path = self.inst / INSTANCE / rel.replace("Secrets", "secrets")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("KEY=sk-test-placeholder")
            with self.subTest(rel=rel):
                r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input_file": rel})
                self.assertFalse(r["ok"], r)
                self.assertIn("never given to a shortcut", r["error"])
        self.assertEqual(self.runs(), [])

    def test_a_failure_logs_its_class_never_the_shortcuts_words(self):
        """Review finding 4: stderr can quote the input or the output."""
        self.list_names({"EEEEEEEE-0000-4000-8000-000000000005": "Broken"})
        self.cli(INSTANCE, "grant", "Broken")
        r = self.broker.call("shortcut_run", {"shortcut": "Broken", "input": "private words"})
        self.assertIn("couldn't be completed", r["error"])           # the instance hears why
        log = (self.sup / "broker.log").read_text()
        self.assertIn("-> ERROR ShortcutError", log)
        self.assertNotIn("couldn't be completed", log)
        self.assertNotIn("private words", log)

    def test_two_file_results_in_one_second_never_overwrite_each_other(self):
        """Review finding 6."""
        self.cli(INSTANCE, "grant", "Picture")
        fixed = datetime(2026, 11, 26, 22, 0, 0)
        with mock.patch.object(broker, "datetime", wraps=datetime) as clock:
            clock.now.return_value = fixed
            first = self.broker.call("shortcut_run", {"shortcut": "Picture"})["result"]
            second = self.broker.call("shortcut_run", {"shortcut": "Picture"})["result"]
        self.assertNotEqual(first, second)
        self.assertEqual(len(list((self.inst / INSTANCE / ".tmp/shortcuts").glob("*-Picture.png"))), 2)

    def test_an_instance_named_available_gets_its_grants(self):
        """Review finding 5: `available` was the catalog query, so a grant for an instance of that name did nothing."""
        for d in ("shaft", ".git"):   # an instance folder, as the base gives wisp
            (self.inst / "available" / d).mkdir(parents=True)
        self.cli("available", "grant", "Echo")
        self.assertEqual(core.shortcut_grants("available"), [{"id": ECHO, "name": "Echo"}])
        self.assertIn(f"Echo ({ECHO})", self.cli("--available"))

    def test_runs_per_run_are_capped(self):
        self.cli(INSTANCE, "grant", "Echo")
        for _ in range(broker.SHORTCUT_RUNS_PER_RUN):
            self.assertTrue(self.broker.call("shortcut_run", {"shortcut": "Echo"})["ok"])
        r = self.broker.call("shortcut_run", {"shortcut": "Echo"})
        self.assertIn(f"at most {broker.SHORTCUT_RUNS_PER_RUN} shortcut runs", r["error"])
        self.assertEqual(len(self.runs()), broker.SHORTCUT_RUNS_PER_RUN)

    def record_card(self):
        def deliver(to, file, content, kind, stamp, text, attachments, *, choices, topic, **kw):
            self.message(stamp.isoformat(), file, text, to=to, kind=kind, read=False, choices=choices, topic=topic)
        self.enterContext(mock.patch.object(self.broker, "_deliver", side_effect=deliver))
        self.enterContext(mock.patch.object(self.broker, "_check_orders", return_value=(None, "")))

    def propose(self, **args):
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", **args})
        self.assertTrue(r["ok"], r)
        ident = r["result"].split()[1]
        card = messages.history()[-1]
        self.assertEqual(outbox.get(INSTANCE, ident)["card"], card["file"])
        return ident, card

    def redeem(self, ident):
        return self.broker.call("action_approved", {"id": ident})

    def test_ask_first_waits_for_the_app_then_runs_once_even_with_switch_off(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        with mock.patch.object(actions, "ACTION_INSTANCES", (INSTANCE,)):
            ident, card = self.propose(input="whole input\nsecond line")
        self.assertEqual(card["text"], "Shortcut to run: **Echo**\n\nInput text:"
                                       "\n\n```literal\nwhole input\nsecond line\n```\n\n**Allow for 7 days** runs exactly this without asking, at most 20 times. You can stop it in "
                                       "Settings, Access, Allowed without asking.\n\nRun it?")
        self.assertEqual(card["choices"], {"options": [{"label": "Run", "detail": None},
                                                       {"label": "Don't run", "detail": None},
                                                       {"label": "Allow for 7 days", "detail": None}], "multiple": False})
        self.assertNotIn("question", web_alerts.event(card))
        with mock.patch.object(waiting, "_open_questions", return_value=[card]):
            self.assertIsNone(next(waiting._questions([INSTANCE], [card]))["choices"])
        self.assertFalse(self.redeem(ident)["ok"])
        self.assertEqual(self.runs(), [])
        path = f"/app/v1/chat/{INSTANCE}/answer"
        body = {"file": card["file"], "cid": "from", "mid": "approval", "picked": [0]}
        error = self.error(self.api(path, "POST", body | {"other": "different input"}), 400, "bad_answer")
        self.assertEqual(error["message"], "Run cannot include extra text.")
        actions.set_asks_first(INSTANCE, False)
        with mock.patch.object(web_chat, "background", return_value=("m", "Sent")) as told:
            got = self.get(path, method="POST", data=body)
        self.assertEqual(got["answer"]["picked"], [0])
        self.assertIn(f"action_approved(id='{ident}')", told.call_args.args[2])
        self.assertNotIn("whole input", told.call_args.args[2])
        self.assertEqual(self.runs(), [])
        self.assertIn("action_approved", self.offered())
        r = self.redeem(ident)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["result"].endswith("\nwhole input\nsecond line"), r)
        self.assertIn("already used", self.redeem(ident)["error"])
        self.assertEqual(self.runs(), [ECHO])

    def allow(self, **args):
        """The operator allows this request for a while, on its card."""
        ident, card = self.propose(**args)
        with mock.patch.object(web_chat, "background", return_value=("m", "Sent")) as told:
            r = self.api(f"/app/v1/chat/{INSTANCE}/answer", "POST",
                         {"file": card["file"], "cid": "from", "mid": ident, "picked": [2]})
        self.assertEqual(r.status, 200, r.body)
        self.assertIn("without asking for 7 days, at most 20 times", told.call_args.args[2])
        return ident

    def ran_at_once(self, **args) -> bool:
        r = self.broker.call("shortcut_run", {"shortcut": "Echo", **args})
        self.assertTrue(r["ok"], r)
        return "Ran Echo" in r["result"]

    def test_allowed_for_a_while_covers_exactly_that_request(self):
        """#427: the input is a condition; a file's content too."""
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        (self.inst / INSTANCE / "in.txt").write_text("one")
        self.allow(input="on")
        self.allow(input_file="in.txt")
        self.assertEqual(self.runs(), [])
        self.assertTrue(self.ran_at_once(input="on"))
        self.assertTrue(self.ran_at_once(input_file="in.txt"))
        self.assertFalse(self.ran_at_once(input="off"))
        self.assertFalse(self.ran_at_once())
        (self.inst / INSTANCE / "in.txt").write_text("two")
        self.assertFalse(self.ran_at_once(input_file="in.txt"))
        self.assertEqual(len(self.runs()), 2)

    def test_an_allowance_ends_by_uses_time_stop_access_and_overreach(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        self.enterContext(mock.patch.object(broker, "ACTION_CARDS_PER_RUN", 50))
        self.enterContext(mock.patch.object(broker, "SHORTCUT_RUNS_PER_RUN", 100))
        overreached = lambda: actions.overreach(INSTANCE, next(        # noqa: E731
            r["id"] for r in actions.status(INSTANCE)["history"] if r["kind"] == "call"))
        ends = {
            "used up": lambda: [self.ran_at_once(input="on") for _ in range(19)],
            "expired": lambda: self.enterContext(mock.patch.object(allowances.time, "time",
                                                                   return_value=allowances.time.time() + 7 * 86400)),
            "stopped": lambda: self.assertEqual(main(["allowances", INSTANCE, "stop",
                                                      allowances.shown(INSTANCE)["active"][0]["id"]]), 0),
            "access": lambda: [self.cli(INSTANCE, "revoke", "Echo"), self.cli(INSTANCE, "grant", "Echo")],
            "over-reach": lambda: [overreached(), actions.restore(INSTANCE, "irreversible")]}
        for why, end in ends.items():
            with self.subTest(why=why):
                self.allow(input="on")
                self.assertTrue(self.ran_at_once(input="on"))
                with redirect_stdout(io.StringIO()):
                    end()
                ran = len(self.runs())
                self.assertFalse(self.ran_at_once(input="on"))
                self.assertEqual(len(self.runs()), ran)
                shown = allowances.shown(INSTANCE)
                self.assertEqual(shown["active"], [])
                self.assertEqual((shown["log"][0]["allowed"], shown["log"][0]["why"]), (False, allowances.WHY[why]))
                for row in messages._unread("operator"):          # the new card is closed, so the next round shows its own
                    messages._archive(messages.OPERATOR_INBOX / row, "reply")

    def test_two_runs_at_once_never_share_the_last_use(self):
        from concurrent.futures import ThreadPoolExecutor
        draft = {"id": "d-1", "app": "confirm", "conversation": ECHO, "label": "Echo", "job": {"input": "on"},
                 "allow": {"days": 7, "uses": 3}}
        self.assertEqual(allowances.create(INSTANCE, draft)["id"], allowances.create(INSTANCE, draft)["id"])
        with ThreadPoolExecutor(8) as pool:
            got = list(pool.map(lambda _: allowances.take(INSTANCE, "confirm", ECHO, {"input": "on"}), range(12)))
        self.assertEqual(sum(g is not None for g in got), 3)

    def test_an_allowance_given_again_keeps_its_count_and_one_over_stays_over(self):
        draft = {"id": "d-1", "app": "confirm", "conversation": ECHO, "label": "Echo", "job": {"input": "on"},
                 "allow": {"days": 7, "uses": 3}}
        take = lambda: allowances.take(INSTANCE, "confirm", ECHO, {"input": "on"})      # noqa: E731
        allowances.create(INSTANCE, draft)
        take(), take()
        allowances.end_draft(INSTANCE, "d-1")                   # the answer's delivery failed: the card is open again
        self.assertEqual(allowances.create(INSTANCE, draft)["used"], 2)
        now = allowances.time.time()
        with mock.patch.object(allowances.time, "time", return_value=now + 8 * 86400):
            allowances.keep_access(INSTANCE, "confirm", set())
        self.assertIsNone(take())                               # the clock set back does not bring it back

    def test_redeeming_an_allowed_shortcut_counts_toward_the_runs_per_run(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        self.allow(input="on")
        ident = next(d["id"] for d in outbox._load(INSTANCE) if d["state"] == "allowed")
        self.broker.counts["shortcut_run"] = broker.SHORTCUT_RUNS_PER_RUN - 1
        self.assertTrue(self.broker.call("action_approved", {"id": ident})["ok"])
        self.assertIn("shortcut runs per run", self.broker.call("action_approved", {"id": ident})["error"])
        self.assertEqual(len(self.runs()), 1)

    def test_an_allowed_request_is_kept_while_it_can_be_redeemed(self):
        rows = [{"id": f"d-{i:012x}", "state": "used"} for i in range(outbox.KEEP + 5)]
        rows.insert(0, {"id": "d-old", "state": "allowed", "approved": "2026-01-01T10:00:00"})
        rows.insert(1, {"id": "d-new", "state": "allowed", "approved": datetime.now().isoformat()})
        outbox.store().mkdir(parents=True, exist_ok=True)
        outbox._save(INSTANCE, rows)
        kept = json.loads(outbox._path(INSTANCE).read_text())
        self.assertEqual([r["id"] for r in kept if r["state"] == "allowed"], ["d-new"])

    def test_a_replay_takes_no_use_of_an_allowance(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        self.allow(input="on")
        self.broker.as_of = datetime.now()
        self.broker.call("shortcut_run", {"shortcut": "Echo", "input": "on"})
        self.broker.as_of = None
        self.assertEqual(self.runs(), [])
        self.assertEqual(allowances.shown(INSTANCE)["active"][0]["used"], 0)

    def test_declined_and_expired_approvals_do_not_run(self):
        from supervisor import action_ticket
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        now = datetime.now()
        declined, card = self.propose()
        path = f"/app/v1/chat/{INSTANCE}/answer"
        with mock.patch.object(web_chat, "background", return_value=("m", "Sent")) as told:
            self.get(path, method="POST", data={"file": card["file"], "cid": "from", "mid": "decline", "picked": [1]})
        self.assertIn(f"(Action request {declined}: Not run.)", told.call_args.args[2])
        self.assertIn("operator said no", self.redeem(declined)["error"])
        expired_card, card = self.propose()
        outbox.update(INSTANCE, expired_card, created=(now - timedelta(hours=25)).isoformat())
        err = self.error(self.api(path, "POST", {"file": card["file"], "cid": "from", "mid": "expired", "picked": [0]}), 409, "not_run")
        self.assertEqual(err["message"], "Not run: this card was too old.")
        expired_ticket, _ = self.propose()
        action_ticket.approve("confirm", INSTANCE, expired_ticket, (now - timedelta(hours=7)).isoformat())
        self.assertIn("waited too long", self.redeem(expired_ticket)["error"])
        self.assertEqual(self.runs(), [])

    def test_changed_file_and_revoked_shortcut_run_nothing(self):
        from supervisor import action_ticket
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        note = self.inst / INSTANCE / "note.txt"
        note.write_text("before")
        ident, card = self.propose(input_file="note.txt")
        self.assertIn("Input file (6 bytes):\n\n```literal\nnote.txt\n```", card["text"])
        action_ticket.approve("confirm", INSTANCE, ident, datetime.now().isoformat())
        note.write_text("after!")
        self.assertIn("file changed", self.redeem(ident)["error"])
        ident, _ = self.propose()
        action_ticket.approve("confirm", INSTANCE, ident, datetime.now().isoformat())
        self.cli(INSTANCE, "revoke", "Echo")
        self.assertIn("is not granted", self.redeem(ident)["error"])
        self.assertEqual(self.runs(), [])

    def test_overreach_refuses_proposal_and_redemption(self):
        from supervisor import action_ticket
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        ident, _ = self.propose()
        action_ticket.approve("confirm", INSTANCE, ident, datetime.now().isoformat())
        incident = actions.status(INSTANCE)["history"][-1]
        actions.overreach(INSTANCE, incident["id"])
        self.assertIn("refused after over-reach", self.broker.call("shortcut_run", {"shortcut": "Echo"})["error"])
        actions.set_asks_first(INSTANCE, False)
        self.assertIn("refused after over-reach", self.redeem(ident)["error"])
        self.assertEqual(self.runs(), [])
        self.assertEqual(len(messages.history()), 1)
        self.assertTrue(self.broker.call("shortcut_run", {"shortcut": "Echo"})["ok"])
        self.assertEqual(self.runs(), [ECHO])

    def test_replay_and_exam_cannot_redeem_a_live_ticket(self):
        from supervisor import action_ticket
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        ident, _ = self.propose()
        action_ticket.approve("confirm", INSTANCE, ident, datetime.now().isoformat())
        self.broker.as_of = datetime.now()
        self.assertNotIn("action_approved", self.offered())
        self.assertFalse(self.redeem(ident)["ok"])
        self.broker.as_of = None
        self.broker.disabled |= battery.EXAM_OFF
        self.assertNotIn("action_approved", self.offered())
        self.assertFalse(self.redeem(ident)["ok"])
        self.assertEqual(outbox.get(INSTANCE, ident)["state"], "approved")
        self.assertEqual(self.runs(), [])

    def test_shortcuts_and_reminders_share_a_five_card_cap(self):
        from supervisor import messages_reader
        from supervisor.tests.test_apple_reminders import Fake
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        core.set_apple_reminders_grants(INSTANCE, [{"list": "l1", "name": "Shopping List"}])
        fake = Fake()
        with mock.patch.object(messages_reader, "call", fake.call), \
                mock.patch.object(messages, "_unread", return_value=set()):    # each card closed: none is shown again
            for n in range(4):
                self.propose(input=str(n))
            args = {"list": "l1", "items": ["Milk"]}
            self.assertTrue(self.broker.call("apple_reminders_delete", args)["ok"])
            self.assertIn("at most 5", self.broker.call("apple_reminders_delete", args)["error"])
            self.assertIn("at most 5", self.broker.call("shortcut_run", {"shortcut": "Echo"})["error"])
        self.assertEqual(len(messages.history()), 5)
        self.assertEqual(self.runs(), [])
        self.assertFalse(fake.writes)

    def test_the_same_request_again_keeps_one_card_until_it_is_closed(self):
        """Every cycle would otherwise put the same request in front of the operator again."""
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        ident, card = self.propose()
        with mock.patch.object(messages, "_unread", return_value=[card["file"]]):
            again = self.broker.call("shortcut_run", {"shortcut": "Echo"})
            self.assertIn(f"request {ident} already", again["result"])
            self.assertEqual(len(messages.history()), 1)
            other = self.broker.call("shortcut_run", {"shortcut": "Echo", "input": "other"})
            self.assertNotIn(ident, other["result"])
        with mock.patch.object(messages, "_unread", return_value=[]):    # closed unanswered: it may ask again
            second, card = self.propose()
            self.assertNotEqual(second, ident)
        with mock.patch.object(messages, "_unread", return_value=[card["file"]]):    # the closed one hides no open one
            self.assertIn(f"request {second} already", self.broker.call("shortcut_run", {"shortcut": "Echo"})["result"])
        self.assertEqual(self.runs(), [])

    def test_card_rejects_input_it_cannot_show_whole(self):
        self.cli(INSTANCE, "grant", "Echo")
        self.record_card()
        actions.set_asks_first(INSTANCE, True)
        for text, why in (("x" * broker.MAX_MESSAGE_CHARS, "too long for one card"),
                          ("x\u200by", "does not show"), ("x" + " " * 20 + "y", "long gap")):
            with self.subTest(why=why):
                r = self.broker.call("shortcut_run", {"shortcut": "Echo", "input": text})
                self.assertIn(why, r["error"])
        self.assertEqual(messages.history(), [])
        self.assertEqual(outbox._load(INSTANCE), [])
        self.assertEqual(self.runs(), [])

    def test_the_app_lists_and_grants_shortcuts(self):
        got = self.get(f"/app/v1/access/{INSTANCE}")
        self.assertEqual(got["shortcuts"], [])
        self.assertIn({"id": ECHO, "name": "Echo"}, got["shortcuts_available"])
        self.assertIsNone(got["shortcuts_problem"])


class ParseTest(unittest.TestCase):
    def test_list_lines_with_parentheses_in_the_name(self):
        rows = shortcuts.parse(f"Plain ({ECHO})\nWith (paren) here ({OTHER})\nno identifier\n")
        self.assertEqual(rows, [{"id": ECHO, "name": "Plain"}, {"id": OTHER, "name": "With (paren) here"}])

    def test_an_identifier_never_resolves_to_a_shortcut_named_like_it(self):
        """Review finding 3: a stale selection (the shortcut deleted) must not grant another one carrying its id as name."""
        rows = [{"id": OTHER, "name": ECHO}]
        self.assertIsNone(shortcuts.resolve(ECHO, rows))
        self.assertEqual(shortcuts.resolve(OTHER.lower(), rows)["id"], OTHER)
        self.assertIsNone(shortcuts.resolve("Same", [{"id": ECHO, "name": "Same"}, {"id": OTHER, "name": "Same"}]))

    def test_resolve_prefers_exact_then_a_single_case_match(self):
        rows = [{"id": ECHO, "name": "Echo"}, {"id": OTHER, "name": "ECHO"}]
        self.assertEqual(shortcuts.resolve("Echo", rows)["id"], ECHO)
        self.assertIsNone(shortcuts.resolve("echo", rows))          # two match in any case: ambiguous
        self.assertEqual(shortcuts.resolve(OTHER, rows)["id"], OTHER)


if __name__ == "__main__":
    unittest.main()
