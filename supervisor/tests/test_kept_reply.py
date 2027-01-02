"""What a process kept between replies starts each one with (broker.Broker.new_reply)."""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import __main__ as cli
from supervisor import allowances, autonomy, battery, broker, calendar, codexcli, core, google, jobs, mail, runner, telegram, trial


class NewReplyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.broker = broker.Broker("wisp", root, {}, root / "broker.log", root=root, network=False)

    def test_the_handoffs_of_one_reply_do_not_use_up_the_next_ones(self):
        """Bug guarded: two coding handoffs in one reply left none for the rest of the conversation."""
        b = self.broker
        done = {"applied": True, "model": "m", "usd": 0.0, "files": [], "summary": "done"}
        with mock.patch("supervisor.coder.delegate", side_effect=lambda *a: dict(done)):
            for _ in range(broker.MAX_HANDOFFS_PER_RUN):
                b._delegate_coding("write the parser for the notes")
            with self.assertRaisesRegex(RuntimeError, "coding handoffs"):
                b._delegate_coding("write the parser for the notes")
            b.new_reply()
            b._delegate_coding("write the parser for the notes")
        self.assertEqual(len(b.handoffs), broker.MAX_HANDOFFS_PER_RUN + 1)   # each settle reads its own tail of it

    def test_nothing_an_earlier_reply_read_or_used_is_left(self):
        """Bugs guarded: a reply could write into a thread only an earlier one had read, and a long spoken conversation
        shared one reply's tool limits."""
        b = self.broker
        b.thread_reads["t1"] = (3, "mark")
        b.counts["mail_read"] = 30
        for opened in (b.mail_opened, b.drive_opened, b.gchat_opened, b.messenger_opened):
            opened.add("x")
        b.browser_reads["tab"] = {}
        b.google_accounts["home"] = object()
        b.google_tokens["KEY"] = ("token", 1.0)
        b.drive_members["home"], b.drive_domains["home"] = {"d"}, "example.com"
        b.calls = b.threads_opened = b._action_cards = 5
        b.mail_bytes = b.drive_bytes = b.gchat_bytes = b.messenger_bytes = 9
        turn = b.turn
        b.new_reply()
        self.assertFalse(any((b.thread_reads, b.browser_reads, b.counts, b.mail_opened, b.drive_opened, b.gchat_opened,
                              b.messenger_opened, b.google_accounts, b.google_tokens, b.drive_members, b.drive_domains,
                              b.calls, b.threads_opened, b._action_cards, b.mail_bytes, b.drive_bytes, b.gchat_bytes,
                              b.messenger_bytes)))
        self.assertNotEqual(b.turn, turn)

    def test_a_plan_that_failed_is_asked_again_by_the_next_reply(self):
        """Bug guarded: one failed call of the plan left the rest of a spoken conversation to the fallback model. A step
        that hung for its whole limit is not waited for again in speech."""
        for hung, after_hang, asked_again in ((False, False, True), (True, False, False), (True, True, True)):
            with self.subTest(hung=hung, after_hang=after_hang), mock.patch("supervisor.planchannel.report_failure"), \
                    mock.patch("supervisor.planchannel.save_rate"), mock.patch("supervisor.core.log"):
                failure = codexcli.CodexFailure("offline")
                failure.step_timeout = hung
                failed = self.broker.channel = mock.Mock()
                self.broker._channel_report(failure, "codex/gpt-6-astra")
                self.broker.new_reply(retry_plan=True, after_hang=after_hang)
                self.assertEqual(self.broker.channel_down, None if asked_again else "offline")
                self.assertEqual(failed.close.called, asked_again)


class AccessTest(unittest.TestCase):
    """What a broker, and the sandbox made from it, keep of the operator's settings for as long as they live."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "work"
        self.folder.mkdir()
        self.secrets = {"EXAMPLE_KEY": "one"}
        self.enterContext(mock.patch.object(core, "SUP_DIR", self.root / "sup"))
        self.enterContext(mock.patch.object(core, "check_shared_folder", side_effect=Path))
        self.enterContext(mock.patch.object(runner, "secrets_env", lambda: dict(self.secrets)))

    def started(self):
        return broker.Broker("wisp", self.root, dict(self.secrets), self.root / "broker.log", root=self.root,
                             share=True, network=False)

    def test_the_broker_says_what_it_really_started_with(self):
        """Bug guarded (review): the access was read before a launch that can wait minutes for the local model. Shared in
        that wait and taken back later, a folder was the broker's while the comparison saw no change."""
        shared = [{"label": "work", "path": str(self.folder)}]
        core._update_tool_settings("wisp", shared=shared, off=["trial"])
        b = self.started()
        self.assertEqual((b.disabled, list(b.shared)), ({"trial"}, ["work"]))
        self.assertEqual(b.access, runner._access("wisp"))
        for change in ({"shared": None}, {"off": None}):
            core._update_tool_settings("wisp", **change)
            self.assertNotEqual(b.access, runner._access("wisp"), change)
            core._update_tool_settings("wisp", shared=shared, off=["trial"])
        self.secrets.clear()
        self.assertNotEqual(b.access, runner._access("wisp"))

    def test_nothing_starts_on_settings_that_cannot_be_read(self):
        """Bug guarded: they read as empty, and the agent started with every tool switched on."""
        core._update_tool_settings("wisp", off=["trial"])
        path = core.SUP_DIR / "tools" / "wisp.json"
        for broken in ("{", "[]", '{"off": "trial"}', '{"off": [{}]}', '{"off": 1}'):
            path.write_text(broken)
            with self.subTest(broken):
                b = self.started()
                self.assertEqual(b.shared, {})
                self.assertNotRegex(b.unreadable, r": \)$")          # it says why
                with self.assertRaisesRegex(runner.RunRefused, "tool settings"):
                    runner.agent_command(self.root, b, [], self.root / "p.sb", [], {})
                self.assertFalse((self.root / "p.sb").exists())
                b.egress = mock.Mock(port=1)
                with mock.patch.object(battery, "base", return_value=self.root), mock.patch.object(runner, "log"):
                    result = battery._exam("wisp", self.root, b, {}, None, lambda: "")
                self.assertTrue(result["refused"])       # said as a refusal, not a crash that ends the night's battery
                self.assertIsNone(runner._access("wisp"))
        path.unlink()
        b = self.started()
        self.assertEqual((b.disabled, b.unreadable), (set(), ""))

    def test_bad_settings_cannot_be_replaced_by_a_grant_edit(self):
        """Bug guarded: a grant edit replaced unreadable settings and lost existing grants and tool switches."""
        core._update_tool_settings("wisp", off=["trial"], mail=[{"account": "example", "label": "work"}])
        path = core.SUP_DIR / "tools" / "wisp.json"
        grant = {"account": "example", "label": "notes"}
        valid = path.read_bytes()
        for broken in (b"{", b"[]", b"\xff", valid):
            with self.subTest(broken=broken):
                path.write_bytes(broken)
                read = (mock.patch.object(Path, "read_text", side_effect=PermissionError("permission denied"))
                        if broken == valid else contextlib.nullcontext())
                with read, self.assertRaisesRegex(ValueError, "tool settings cannot be read"):
                    core.set_mail_grants("wisp", core.mail_grants("wisp") + [grant])
                self.assertEqual(path.read_bytes(), broken)

    def test_mail_and_calendar_grant_keeps_a_revoke_during_google_lookup(self):
        """Bug guarded: granting new access restored unrelated access revoked during the Google lookup."""
        for tool, field, lookup, response in (
                ("mail", "label", (mail, "label_id"), "example"),
                ("calendar", "calendar", (calendar, "resolve"), {"id": "new", "title": "New"})):
            with self.subTest(tool=tool):
                set_grants = getattr(core, f"set_{tool}_grants")
                get_grants = getattr(core, f"{tool}_grants")
                set_grants("wisp", [{"account": "example", field: "old"}])

                def revoke(*args):
                    self.assertEqual(cli.main([tool, "wisp", "revoke", "example", "old"]), 0)
                    return response

                with mock.patch.object(cli, "instance_root", return_value=self.root), \
                        mock.patch.object(core, "secrets_env", return_value={}), mock.patch.object(cli, "log"), \
                        mock.patch.object(google, "account", return_value={"address": "example@example.com"}), \
                        mock.patch.object(google, "Account"), mock.patch.object(*lookup, side_effect=revoke), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main([tool, "wisp", "grant", "example", "new"]), 0)
                self.assertEqual([g[field] for g in get_grants("wisp")], ["new"])

    def test_overlapping_mail_grants_keep_both_labels(self):
        """Bug guarded: two grants made from the same snapshot could lose the first one saved."""
        def lookup(account, label):
            if label == "outer":
                self.assertEqual(cli.main(["mail", "wisp", "grant", "example", "inner"]), 0)
            return label

        with mock.patch.object(cli, "instance_root", return_value=self.root), \
                mock.patch.object(core, "secrets_env", return_value={}), mock.patch.object(cli, "log"), \
                mock.patch.object(google, "account", return_value={"address": "example@example.com"}), \
                mock.patch.object(google, "Account"), mock.patch.object(mail, "label_id", side_effect=lookup), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["mail", "wisp", "grant", "example", "outer"]), 0)
        self.assertEqual([g["label"] for g in core.mail_grants("wisp")], ["inner", "outer"])

    def test_mail_downgrade_refuses_a_grant_revoked_after_the_read(self):
        """Bug guarded: removing draft access brought back a revoked read grant."""
        saved = core.set_mail_grants("wisp", [{"account": "example", "label": "notes", "draft": True}])

        stored = core.mail_grants

        def read(name):                 # the command's own read: revoked right after it
            read_again.side_effect = stored
            core.set_mail_grants(name, [])
            return saved

        err = io.StringIO()
        with mock.patch.object(cli, "instance_root", return_value=self.root), \
                mock.patch.object(core, "mail_grants", side_effect=read) as read_again, \
                contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["mail", "wisp", "revoke-draft", "example", "notes"]), 1)
        self.assertEqual(err.getvalue(), "wisp's access changed meanwhile. Nothing was changed: try again.\n")
        self.assertEqual(core.mail_grants("wisp"), [])

    def test_two_changes_to_the_same_grant_never_undo_each_other(self):
        """Bug guarded (review): a grant waiting on Google put back a signature or write access switched off meanwhile,
        left "all files" standing where it was asked to narrow, or reported on a grant that was revoked."""
        chat, cal = {"account": "example"}, {"account": "example", "calendar": "c", "name": "Old"}
        drive, label = {"account": "example", "reach": "own"}, {"account": "example", "label": "notes"}
        signal = {"app": "signal", "chat": "c", "id": "c", "name": "C"}
        for tool, was, meanwhile, asked in (
                ("gchat", {**chat, "signed": True}, chat, {**chat, "signed": True, "send": True}),
                ("calendar", {**cal, "write": True}, cal, {**cal, "write": True, "name": "New"}),
                ("gdrive", drive, {**drive, "reach": "all"}, drive),
                ("mail", label, None, label), ("gchat", chat, None, chat), ("calendar", cal, None, cal),
                ("printer", "Example", None, "Example"), ("meetings", chat, None, chat),
                ("messenger", signal, None, signal),
                ("mail", None, {**label, "draft": True}, label)):          # not to strip what was granted meanwhile
            with self.subTest(tool=tool, meanwhile=meanwhile):
                set_grants, get_grants = getattr(core, f"set_{tool}_grants"), getattr(core, f"{tool}_grants")
                set_grants("wisp", [was] if was else [])
                read = get_grants("wisp")
                set_grants("wisp", [meanwhile] if meanwhile else [])
                stored = get_grants("wisp")
                with self.assertRaises(core.StaleSetting):
                    set_grants("wisp", [asked], was=read, named=asked)
                self.assertEqual(get_grants("wisp"), stored)
                set_grants("wisp", [], was=read)                           # taking it away always works
                self.assertEqual(get_grants("wisp"), [] if was else stored)

    def test_the_same_grant_made_twice_at_once_is_kept_once(self):
        label = {"account": "example", "label": "notes"}
        core.set_mail_grants("wisp", [label])
        self.assertEqual(core.set_mail_grants("wisp", [label], was=[], named=label), [label])
        self.assertEqual(core.set_mail_grants("wisp", [label], was=[label], named=label), [label])

    def test_the_drive_command_says_that_a_grant_revoked_meanwhile_is_not_on(self):
        """Bug guarded (review): it reported success, and the access stayed off."""
        core.set_gdrive_grants("wisp", [{"account": "example", "reach": "own"}])

        def revoked(*args, **kwargs):
            core.set_gdrive_grants("wisp", [])
            return {"address": "example@example.com", "scopes": ["drive"]}
        err = io.StringIO()
        with mock.patch.object(cli, "instance_root", return_value=self.root), mock.patch.object(cli, "log"), \
                mock.patch.object(google, "account", side_effect=revoked), \
                mock.patch.object(google, "has_scope", return_value=True, create=True), \
                mock.patch.object(google, "Account"), contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            self.assertEqual(cli.main(["gdrive", "wisp", "grant", "example"]), 1, err.getvalue())
        self.assertIn("changed meanwhile", err.getvalue())
        self.assertEqual(core.gdrive_grants("wisp"), [])

    def test_every_grant_setter_applies_only_the_difference_from_the_snapshot(self):
        """Bug guarded: a stale grant list erased new grants or restored revoked ones."""
        def rows(**fields):
            return [dict(zip(fields, values)) for values in zip(*fields.values())]

        keys = ("revoked", "drop", "concurrent", "new")
        cases = (
            ("mail", rows(account=["example"] * 4, label=keys)),
            ("gdrive", rows(account=keys, reach=["own"] * 4)),
            ("gchat", rows(account=keys)),
            ("calendar", rows(account=["example"] * 4, calendar=keys, name=keys)),
            ("printer", keys),
            ("shortcut", rows(id=[f"00000000-0000-0000-0000-{i:012d}" for i in range(4)], name=keys)),
            ("messenger", rows(app=["signal"] * 4, chat=keys, id=keys, name=keys)),
            ("meetings", rows(account=(None, *keys[1:]))),
            ("apple_reminders", rows(list=keys, name=keys)),
        )
        for tool, (revoked, drop, concurrent, new) in cases:
            with self.subTest(tool=tool):
                set_grants = getattr(core, f"set_{tool}_grants")
                get_grants = getattr(core, f"{tool}_grants")
                set_grants("wisp", [revoked, drop])
                was = get_grants("wisp")
                set_grants("wisp", [drop, concurrent])
                with mock.patch.object(allowances, "keep_access") as keep_access:
                    result = set_grants("wisp", [revoked, new], was=was)
                self.assertEqual(get_grants("wisp"), [concurrent, new])
                self.assertEqual(result, None if tool == "apple_reminders" else [concurrent, new])
                if tool == "shortcut":
                    keep_access.assert_called_once_with("wisp", "confirm", {concurrent["id"], new["id"]})

    def test_false_off_values_are_bad_settings(self):
        """Bug guarded: falsey values of the wrong type silently switched every tool on."""
        core._update_tool_settings("wisp", off=["trial"])
        path = core.SUP_DIR / "tools" / "wisp.json"
        for value in ("false", "0", '""', "{}"):
            with self.subTest(value=value):
                path.write_text('{"off": ' + value + "}")
                with self.assertRaisesRegex(ValueError, "off must be a list of strings"):
                    core.tool_access("wisp")
                with self.assertRaisesRegex(ValueError, "off must be a list of strings"):
                    core.set_tool("wisp", "delegate_coding", False)      # it would forget what else was off
                with self.assertRaisesRegex(ValueError, "off must be a list of strings"):
                    core.set_wake_on_messages("wisp", True)              # nor any other change (review)
                self.assertEqual(path.read_text(), '{"off": ' + value + "}")
        for valid in ('{}', '{"off": null}', '{"off": []}'):
            path.write_text(valid)
            self.assertEqual(core.tool_access("wisp"), (set(), {}, set()))

    def test_a_grant_that_was_not_understood_is_not_replaced(self):
        """Bug guarded (review): a section of the wrong shape read as no grants, and a new grant took its place."""
        path = core.SUP_DIR / "tools" / "wisp.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        grant = {"account": "example", "label": "notes"}
        for section, value, change in (
                ("mail", grant, lambda: core.set_mail_grants("wisp", core.mail_grants("wisp") + [grant])),
                ("mail", [grant, "work"], lambda: core.set_mail_grants("wisp", core.mail_grants("wisp") + [grant])),
                ("shared", {"path": "/example"}, lambda: core.add_shared_folder("wisp", str(self.root))),
                ("screen", {"on": True, "never": "example"}, lambda: core.set_screen("wisp", "alone", "on")),
                ("browser_tabs", ["example.com"], lambda: core.set_browser_tabs("wisp", "on"))):
            with self.subTest(section=section, value=value):
                path.write_text(text := json.dumps({section: value}))
                with self.assertRaisesRegex(ValueError, f"{section} must be"):
                    change()
                self.assertEqual(path.read_text(), text)
                core.set_wake_on_messages("wisp", True)                  # another setting keeps it as it is
                self.assertEqual(json.loads(path.read_text())[section], value)

    def test_operator_commands_say_why_settings_cannot_be_read(self):
        """Bug guarded: CLI writes hid the read failure and Telegram reported that a refused wake had started."""
        core._update_tool_settings("wisp", off=["trial"])
        (core.SUP_DIR / "tools" / "wisp.json").write_text("{")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(cli, "instance_root", return_value=self.root):
            self.assertEqual(cli.main(["tools", "wisp", "on", "trial"]), 1)
            self.assertEqual(cli.main(["mail", "wisp", "revoke", "example", "work"]), 1)
        self.assertEqual(err.getvalue().count("tool settings cannot be read"), 2)
        with mock.patch.object(autonomy, "paused", return_value=False), \
                mock.patch.object(autonomy, "_awake_for_cycle", return_value=""), \
                mock.patch.object(autonomy.subprocess, "Popen") as start, mock.patch.object(telegram, "send") as send:
            telegram.Chat("wisp", "example").handle({"chat": {"id": 1}, "message_id": 1, "text": "/wake"})
        start.assert_not_called()
        self.assertIn("tool settings cannot be read", send.call_args.args[2])

    def test_launch_checks_settings_before_rebuilding_python(self):
        """Bug guarded: the environment could be rebuilt before the launch refused unreadable settings."""
        core._update_tool_settings("wisp", off=["trial"])
        (core.SUP_DIR / "tools" / "wisp.json").write_text("{")
        b = self.started()
        with mock.patch.object(runner, "Broker", return_value=b), mock.patch.object(b, "start") as start, \
                mock.patch.object(runner.localmodel, "is_service", return_value=True), \
                mock.patch.object(runner.localmodel, "ensure") as ensure, \
                mock.patch.object(runner, "rebuild_env") as rebuild:
            with self.assertRaisesRegex(runner.RunRefused, "tool settings cannot be read"):
                runner._launch("wisp", self.root, "live", ["live"], None)
        start.assert_not_called()
        rebuild.assert_not_called()
        ensure.assert_not_called()

    def test_refused_trial_stays_pending_and_waits_to_retry(self):
        """Bug guarded: each scheduler pass started a trial worker again for the same unreadable settings."""
        core._update_tool_settings("wisp", off=["trial"])
        path = core.SUP_DIR / "tools" / "wisp.json"
        path.write_text("{")
        now = datetime.now()
        t = {"id": "t-example", "instance": "wisp", "status": "queued", "by": "operator", "created": now.isoformat(),
             "states": [{"status": "pending"}]}
        with mock.patch.object(trial, "SUP_DIR", core.SUP_DIR), \
                mock.patch.object(trial, "_instances", return_value=["wisp"]), \
                mock.patch.object(trial, "_pair_model", return_value="example"), \
                mock.patch.object(trial, "datetime", wraps=datetime) as clock, \
                mock.patch.object(core, "paused", return_value=False), \
                mock.patch.object(trial, "_files") as files, mock.patch.object(runner, "log"):
            clock.now.return_value = now
            trial.save(t)
            self.assertTrue(trial.has_work(self.root))
            trial.run_pair(self.root, t, 0, "example")
            files.assert_not_called()
            t = trial.load("wisp", "t-example")
            self.assertEqual(t["states"][0]["status"], "pending")
            self.assertIn("tool settings cannot be read", t["states"][0]["why"])
            clock.now.return_value = now + timedelta(seconds=30)
            self.assertFalse(trial.has_work(self.root))
            path.write_text("{}")
            clock.now.return_value = now + runner.REFUSAL_RETRY
            self.assertEqual(trial.runnable(self.root), [(t, 0, "example")])

    def test_a_job_on_settings_that_cannot_be_read_is_refused_and_keeps_its_place(self):
        """Bug guarded: a refused long job lost its checkpoint count or retried on every scheduler pass."""
        path = core.SUP_DIR / "tools" / "wisp.json"
        path.parent.mkdir(parents=True)
        path.write_text("{")
        kept = {"resume": 2, "hash": "h"}
        job = {"plugin": "brief", "long": True, "hash": "h", "args": {}}
        root = self.root / "instances" / "wisp"
        root.mkdir(parents=True)
        with mock.patch.object(jobs, "SUP_DIR", self.root), \
                mock.patch.object(jobs, "entry", side_effect=lambda *a: dict(kept)), \
                mock.patch.object(jobs, "_update", side_effect=lambda name, plugin, **new: kept.update(new)), \
                mock.patch.object(jobs, "_log_row") as row, mock.patch.object(jobs, "log"), \
                mock.patch.object(core, "secrets_env", return_value={}), mock.patch.object(runner, "log"):
            self.assertEqual(jobs._run("wisp", root, job, None), runner.REFUSED)
            started = datetime.fromisoformat(kept["last_start"])
            self.assertFalse(jobs.due("wisp", job, started + timedelta(seconds=30)))
            path.write_text("{}")
            self.assertTrue(jobs.due("wisp", job, started + runner.REFUSAL_RETRY))
        self.assertEqual((kept["resume"], kept["status"], kept["running"], kept["pid"]), (2, "refused", None, None))
        self.assertIn("tool settings", row.call_args.args[1]["refused"])
