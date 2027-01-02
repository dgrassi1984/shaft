"""The hosts an instance reaches over SSH (supervisor/ssh.py, ssh_card.py, the broker's ssh tools, /app/v1/ssh), against
a real sshd of this test's own on a loopback port: its host key, its authorized_keys, never the operator's ~/.ssh."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from supervisor import (action_ticket, actions, allowances, battery, broker, core, delete, egress, idle, outbox, ssh, ssh_card,
                        waiting, web_alerts, web_chat)
from supervisor.__main__ import main
from supervisor.tests import test_app_api

SSHD = "/usr/sbin/sshd"
NAME = "wisp"
REAL_REFUSE = ssh._refuse_this_mac


def keygen(path: Path) -> str:
    subprocess.run([ssh.KEYGEN, "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    return " ".join(path.with_suffix(".pub").read_text().split()[:2])


class Server:
    """An unprivileged sshd that lets in only the keys in `authorized`, as the user running the tests."""

    def __init__(self, folder: Path):
        self.folder, self.authorized = folder, folder / "authorized_keys"
        self.authorized.write_text("")
        self.key = keygen(folder / "host_key")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = None
        self.start()

    def start(self):
        (self.folder / "sshd_config").write_text(
            f"Port {self.port}\nListenAddress 127.0.0.1\nHostKey {self.folder}/host_key\nPidFile none\nUsePAM no\n"
            f"AuthorizedKeysFile {self.authorized}\nStrictModes no\nPasswordAuthentication no\n"
            "KbdInteractiveAuthentication no\n")
        self.proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(self.folder / "sshd_config")],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.05)
        raise RuntimeError("the test's sshd did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)

    def new_key(self):
        self.stop()
        for f in self.folder.glob("host_key*"):
            f.unlink()
        self.key = keygen(self.folder / "host_key")
        self.start()


@unittest.skipUnless(os.access(SSHD, os.X_OK), "no sshd on this computer")
class SSHCase(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="shaft-ssh-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.server = Server(self.tmp)
        self.addCleanup(self.server.stop)
        self.far = self.tmp / "far"      # where the commands of these tests work on "the host"
        self.far.mkdir()
        self.enterContext(mock.patch.object(ssh, "_refuse_this_mac"))    # the test's host is this Mac
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.enterContext(mock.patch("supervisor.telegram.reachable", return_value=""))
        self.enterContext(mock.patch.object(broker.Broker, "_check_orders", return_value=(None, "")))
        self.enterContext(mock.patch.object(broker.Broker, "_deliver", side_effect=self.deliver))
        self.cards = []
        self.root = self.inst / NAME
        self.b = self.make_broker()

    def make_broker(self, **kw):
        return broker.Broker(NAME, self.sup, {}, self.sup / "broker.log", root=self.root, share=True, **kw)

    def deliver(self, to, file, content, kind, stamp, text, attachments, *, choices, topic, **kw):
        self.assertEqual(to, "operator")
        self.cards.append(self.message(stamp.isoformat(), file, text, kind=kind, read=False, choices=choices, topic=topic,
                                       talk=None))
        (self.sup / "operator-inbox" / file).write_text(content)

    def add(self, mode="free", label="Example box", login=True) -> dict:
        row = ssh.add(NAME, label, "127.0.0.1", self.server.port, os.environ.get("USER") or os.getlogin(), self.server.key)
        if login:
            with self.server.authorized.open("a") as f:
                f.write(ssh.shown(NAME)[-1]["public_key"] + "\n")
        return ssh.set_mode(NAME, row["id"], mode)

    def call(self, tool, b=None, **args):
        return (b or self.b).call(tool, args)

    def run_ok(self, command, **kw) -> str:
        r = self.call("ssh_run", host="Example box", command=command, **kw)
        self.assertTrue(r["ok"], r)
        return r["result"]

    def refused(self, tool, why, **args) -> str:
        r = self.call(tool, **args)
        self.assertFalse(r["ok"], r)
        self.assertRegex(r["error"], why)
        return r["error"]

    def answer(self, picked, mid="a-1", **more):
        return self.api("/app/v1/chat/wisp/answer", "POST",
                        {"file": self.cards[-1]["file"], "cid": "from", "mid": mid, "picked": [picked], **more})


class HostsTest(SSHCase):
    def test_the_private_key_stays_with_the_supervisor(self):
        row = self.add()
        key = ssh.keys_dir(NAME) / row["id"] / "key"
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)
        private = key.read_text()
        said = json.dumps([ssh.shown(NAME), self.b.tool_specs(), self.call("ssh_hosts"), self.get("/app/v1/ssh/wisp")])
        self.assertNotIn("PRIVATE KEY", said)
        self.assertNotIn(private.splitlines()[1], said)
        self.assertFalse(key.is_relative_to(self.root))
        self.assertTrue(ssh.shown(NAME)[0]["public_key"].startswith("restrict ssh-ed25519 "))

    def test_the_fingerprint_is_the_one_ssh_keygen_prints(self):
        said = subprocess.run([ssh.KEYGEN, "-lf", str(self.tmp / "host_key.pub")], capture_output=True, text=True).stdout
        found = ssh.scan("127.0.0.1", self.server.port)
        self.assertEqual(found["fingerprint"], said.split()[1])
        self.assertEqual(found["host_key"], self.server.key)

    def test_what_is_typed_cannot_become_an_option_of_ssh(self):
        for host in ("-oProxyCommand=x", "a b", "user@host", "host;ls", "", "h\nx", None):
            with self.subTest(host=host), self.assertRaises(ssh.Refused):
                ssh.check_host(host)
        for user in ("-x", "a b", "", "a;b", None):
            with self.subTest(user=user), self.assertRaises(ssh.Refused):
                ssh.check_user(user)
        for port in (0, 65536, "22", True):
            with self.subTest(port=port), self.assertRaises(ssh.Refused):
                ssh.check_port(port)
        for key in ("ssh-ed25519 AAAA", "ssh-rsa " + self.server.key.split()[1], self.server.key + " more", "x y"):
            with self.subTest(key=key), self.assertRaises(ssh.Refused):
                ssh.check_host_key(key)
        self.assertEqual(ssh.check_host("[FD00::1]"), "fd00::1")

    def test_this_mac_is_never_a_host(self):
        for host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::ffff:127.0.0.1"):
            with self.subTest(host=host), self.assertRaisesRegex(ssh.Refused, "the Mac SHAFT runs on"):
                REAL_REFUSE(host)
        (self.tmp / "ssh_host_ed25519_key.pub").write_text(self.server.key + " root@example")
        with mock.patch.object(ssh, "SYSTEM_KEYS", self.tmp), mock.patch.object(ssh.socket, "getaddrinfo", return_value=[]), \
                self.assertRaisesRegex(ssh.Refused, "the Mac SHAFT runs on"):
            REAL_REFUSE("elsewhere.example", self.server.key)      # another way to the same sshd
        far = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 0))]
        with mock.patch.object(ssh.socket, "getaddrinfo", return_value=far):
            REAL_REFUSE("box.example")

    def test_removing_a_host_ends_a_running_command_and_deletes_its_key(self):
        row = self.add()
        done = []
        t = threading.Thread(target=lambda: done.append(self.call("ssh_run", host="Example box", command="sleep 30")))
        t.start()
        for _ in range(100):
            if any(r["state"] == "running" for r in ssh.runs(NAME)):
                break
            time.sleep(0.05)
        time.sleep(0.5)
        ssh.remove(NAME, row["id"])
        t.join(timeout=8)
        self.assertTrue(done, "the command went on after the host was removed")
        self.assertIn("took Example box back", done[0]["error"])
        self.assertFalse((ssh.keys_dir(NAME) / row["id"]).exists())
        self.refused("ssh_run", "no SSH host granted", host="Example box", command="true")
        self.assertEqual(ssh.runs(NAME)[0]["state"], "unknown")

    def test_a_key_that_could_not_be_deleted_goes_when_asked_again(self):
        row = self.add()
        with mock.patch.object(ssh.shutil, "rmtree", side_effect=OSError("busy")), self.assertRaises(OSError):
            ssh.remove(NAME, row["id"])
        self.assertEqual(ssh.hosts(NAME), [])
        with self.assertRaises(LookupError):
            ssh.remove(NAME, row["id"])
        self.assertFalse((ssh.keys_dir(NAME) / row["id"]).exists())

    def test_two_hosts_never_share_a_name_or_a_key(self):
        self.add()
        with self.assertRaisesRegex(ssh.Refused, "already has a host named"):
            self.add(label="example BOX")
        self.assertEqual(len(list(ssh.keys_dir(NAME).iterdir())), 1)
        self.add(label="Other")
        a, b = ssh.shown(NAME)
        self.assertNotEqual(a["public_key"].split()[2], b["public_key"].split()[2])


class RunTest(SSHCase):
    def test_a_command_runs_with_its_input_and_is_logged(self):
        self.add()
        said = self.run_ok("cat; echo done; echo oops >&2; exit 3", input="hello\n")
        self.assertIn("exit 3", said)
        self.assertIn("hello\ndone\n", said)
        self.assertIn("[standard error]\noops", said)
        row = ssh.runs(NAME)[0]
        self.assertEqual((row["what"], row["how"], row["state"], row["exit"]),
                         ("cat; echo done; echo oops >&2; exit 3", "free", "done", 3))
        self.assertEqual(stat.S_IMODE(ssh.log_path(NAME).stat().st_mode), 0o600)
        log = (self.sup / "broker.log").read_text()
        self.assertIn('ssh_run {"host": "Example box"}', log)
        self.assertNotIn("hello", log)

    def test_nothing_of_the_operators_ssh_is_used(self):
        self.add()
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/tmp/agent", "EXAMPLE_API_KEY": "v"}):
            self.assertNotIn("SSH_AUTH_SOCK", ssh._env())
            self.assertNotIn("EXAMPLE_API_KEY", ssh._env())
        line = ssh._command_line(NAME, ssh.hosts(NAME)[0], "true")
        self.assertEqual(line[1:3], ["-F", "/dev/null"])
        for option in ("IdentityAgent=none", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no",
                       "ClearAllForwardings=yes", "BatchMode=yes"):
            self.assertIn(option, line)

    def test_a_login_the_host_refuses_says_what_to_do(self):
        row = self.add(login=False)
        self.refused("ssh_run", "authorized_keys lacks this key", host="Example box", command="true")
        self.assertIn("authorized_keys", ssh.test(NAME, row["id"])["problem"])
        self.assertEqual(ssh.runs(NAME)[0]["state"], "failed")
        with self.server.authorized.open("a") as f:
            f.write(ssh.shown(NAME)[0]["public_key"] + "\n")
        row = ssh.test(NAME, row["id"])
        self.assertIsNone(row["problem"])
        self.assertTrue(row["tested"])

    def test_another_host_key_blocks_the_host_until_the_operator_trusts_it(self):
        row = self.add()
        self.server.new_key()
        self.refused("ssh_run", "another host key", host="Example box", command=f"touch {self.far}/x")
        self.assertFalse((self.far / "x").exists())
        self.assertEqual(ssh.shown(NAME)[0]["state"], "host_key_changed")
        self.assertIn("another host key", self.cards[-1]["text"])
        self.refused("ssh_run", "reviews it in Access", host="Example box", command="true")
        self.assertEqual(len(self.cards), 1)       # told once
        ssh.trust(NAME, row["id"], ssh.scan("127.0.0.1", self.server.port)["host_key"])
        self.assertIn("exit 0", self.run_ok("true"))

    def test_a_command_that_prints_sshs_words_does_not_block_the_host(self):
        self.add()
        self.assertIn("exit 255", self.run_ok("echo 'Host key verification failed.' >&2; exit 255"))
        self.assertEqual(ssh.shown(NAME)[0]["state"], "ok")

    def test_a_slow_command_is_stopped_and_said_to_be_unknown(self):
        self.add()
        self.refused("ssh_run", "may still be running", host="Example box", command="sleep 20", timeout_s=1)
        self.assertEqual(ssh.runs(NAME)[0]["state"], "unknown")

    def test_too_much_output_is_stopped_and_long_output_is_saved_whole(self):
        self.add()
        with mock.patch.object(ssh, "OUTPUT_MAX", 10_000):
            self.refused("ssh_run", "more than", host="Example box", command="yes")
            self.assertIn("exit 0", self.run_ok("head -c 10000 /dev/zero | tr '\\0' x"))   # just the limit is not over it
            self.refused("ssh_run", "more than", host="Example box", command="head -c 10001 /dev/zero | tr '\\0' x")
        said = self.run_ok("seq 1 5000")
        rel = said.split("saved whole at ")[1].split(". ")[0]
        self.assertEqual((self.root / rel).read_text(), "".join(f"{i}\n" for i in range(1, 5001)))
        self.assertIn("4999\n5000", said)

    def test_files_go_both_ways_whole(self):
        self.add()
        data = bytes(range(256)) * 500
        (self.root / "notes" / "a b.bin").write_bytes(data)
        far = self.far / "it's here.bin"
        r = self.call("ssh_copy", host="Example box", direction="put", local="notes/a b.bin", remote=str(far))
        self.assertTrue(r["ok"], r)
        self.assertEqual(far.read_bytes(), data)
        self.assertEqual([p.name for p in self.far.iterdir()], [far.name])      # no part left
        r = self.call("ssh_copy", host="Example box", direction="get", remote=str(far))
        self.assertEqual((self.root / r["result"].split(" to ")[1].split(". Its")[0]).read_bytes(), data)
        self.refused("ssh_copy", "(?i)no such file", host="Example box", direction="get", remote=str(self.far / "none"))

    def test_a_copy_that_arrives_short_leaves_the_old_file(self):
        self.add()
        far = self.far / "f"
        far.write_text("old")
        r = ssh.execute(NAME, ssh.hosts(NAME)[0], ssh.put_command(str(far), 10, "aa"), b"short")
        self.assertEqual(r.code, 1)
        self.assertEqual(far.read_text(), "old")
        self.assertEqual([p.name for p in self.far.iterdir()], ["f"])

    def test_ssh_has_ended_before_it_stops_being_known_as_going_on(self):
        """Bug guarded: past its limit it was ended only after `going`, which may wait for another call; and it was left
        running when `going` itself failed."""
        self.add()
        seen = []

        @contextlib.contextmanager
        def going(proc):
            yield seen.append(proc)
            seen.append(proc.poll())

        @contextlib.contextmanager
        def fails(proc):
            seen.append(proc)
            raise OSError("no")
            yield
        grant = ssh.hosts(NAME)[0]
        self.assertEqual(ssh.execute(NAME, grant, "sleep 30", timeout=0.5, going=going).stopped, "timeout")
        self.assertIsNotNone(seen[1])
        with self.assertRaises(OSError):
            ssh.execute(NAME, grant, "sleep 30", going=fails)
        self.assertIsNotNone(seen[2].poll())
        self.assertTrue(seen[2].stdin.closed)

    def test_its_keys_and_other_folders_are_never_copied(self):
        self.add()
        for local in ("secrets/secrets.json", "Secrets/x", ".git/config", "../x", "/etc/hosts"):
            with self.subTest(local=local):
                self.refused("ssh_copy", "never copied|inside your folder", host="Example box", direction="put",
                             local=local, remote="x")
        for remote in ("", "a/", "~other/x", "a\nb"):
            with self.subTest(remote=remote):
                self.refused("ssh_copy", "remote is", host="Example box", direction="get", remote=remote)

    def test_offered_only_with_a_host_and_never_in_a_replay_or_an_exam(self):
        def offered(b):
            return {s["function"]["name"] for s in b.tool_specs()} & set(broker.SSH_TOOLS)
        self.assertEqual(offered(self.b), set())
        self.refused("ssh_run", "no SSH host granted", host="Example box", command="true")
        self.add()
        self.assertEqual(offered(self.b), set(broker.SSH_TOOLS))
        replay = self.make_broker()
        replay.as_of = datetime(2026, 11, 3, 9)
        exam = broker.Broker(NAME, self.sup, {}, self.sup / "x.log", root=self.root)
        for b in (replay, exam):
            self.assertEqual(offered(b), set())
            self.assertFalse(self.call("ssh_run", b=b, host="Example box", command="true")["ok"])
        self.assertLessEqual(set(broker.SSH_TOOLS), battery.EXAM_OFF)
        self.assertIn("ssh_run", idle.OUTWARD)

    def test_deleting_the_instance_takes_keys_and_log_and_never_archives_a_key(self):
        self.add()
        self.run_ok("true")
        with mock.patch.object(delete, "SUP_DIR", self.sup):
            found = delete.own_files(NAME)
            self.assertIn(ssh.keys_dir(NAME), found)
            self.assertIn(ssh.log_path(NAME), found)
            part = self.tmp / "a.tar.gz"
            delete._write_archive(mock.Mock(mind=None, branch=None, folder=None, edits=[], files=found), "s", part)
        names = subprocess.run(["tar", "-tzf", str(part)], capture_output=True, text=True).stdout
        self.assertIn(f"ssh/{NAME}.jsonl", names)
        self.assertNotIn("ssh-keys", names)


class CardTextTest(unittest.TestCase):
    def test_ssh_card_text_and_approval_stay_compatible(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(core, "SUP_DIR", Path(folder)))
        b = mock.Mock()
        b._outbox_new.side_effect = lambda app, **kw: outbox.new(NAME, app, **kw)
        b._outbox_update.side_effect = lambda id, **kw: outbox.update(NAME, id, **kw)
        b._draft_card.return_value = "card.md"
        grant = {"id": "h-12345678", "label": "Example box", "user": "example", "host": "box.example.com",
                 "port": 22, "host_key": "example"}
        job = {"kind": "run", "command": "echo hi", "input": "", "timeout": 1}
        proposal = ssh_card.propose(b, grant, job, "To check")
        ident = proposal.split()[1]
        args = b._draft_card.call_args.args
        self.assertEqual(args[1], "Command to run on **Example box** (example@box.example.com, port 22):"
                                  "\n\n```literal\necho hi\n```\n\nWhy: To check\n\n**Allow for 7 days** runs exactly this without asking, at most 20 times. You can stop it in "
                                  "Settings, Access, Allowed without asking.\n\nRun it?")
        self.assertEqual(args[2], {"options": [{"label": "Run"}, {"label": "Don't run"},
                                               {"label": "Allow for 7 days"}]})
        with self.assertRaisesRegex(ssh.Refused, "the operator has not answered its card yet"):
            ssh_card.claim(NAME, ident)
        row = action_ticket.approve("ssh", NAME, ident, datetime.now().isoformat())
        self.assertEqual(ssh_card.told(row), f"(SSH request {ident} on Example box: approved. "
                         f"Call ssh_approved(id='{ident}') now to run it, once.)")
        with self.assertRaisesRegex(outbox.Refused, "no request"):
            action_ticket.claim("confirm", NAME, ident)
        self.assertEqual(ssh_card.claim(NAME, ident)["job"], job | {"host_key": "example"})
        with self.assertRaisesRegex(ssh.Refused, "it was run already"):
            ssh_card.claim(NAME, ident)


class CardTest(SSHCase):
    def ask(self, command="echo hi", **kw) -> str:
        said = self.run_ok(command, **kw)
        return said.split()[1]

    def test_nothing_runs_until_run_and_then_exactly_once(self):
        self.add("ask")
        ident = self.ask(f"echo x >> {self.far}/ran", note="to see")
        self.assertEqual(ssh.runs(NAME), [])
        text = self.cards[-1]["text"]
        self.assertIn(f"```literal\necho x >> {self.far}/ran\n```", text)
        self.assertIn("Why: to see", text)
        self.refused("ssh_approved", "not answered", id=ident)
        r = self.answer(0)
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(ssh.runs(NAME), [])       # the press only approves
        r = self.call("ssh_approved", id=ident)
        self.assertTrue(r["ok"], r)
        self.refused("ssh_approved", "run already", id=ident)
        self.assertEqual((self.far / "ran").read_text(), "x\n")
        self.assertEqual(ssh.runs(NAME)[0]["how"], "approved")

    def test_dont_run_and_a_repeated_answer(self):
        self.add("ask")
        ident = self.ask()
        self.assertEqual(self.answer(1).status, 200)
        self.assertEqual(self.answer(1).status, 200)
        self.error(self.answer(0, mid="a-2"), 409, "answered")
        self.refused("ssh_approved", "operator said no", id=ident)

    def test_an_answer_that_was_not_delivered_approves_nothing(self):
        """Run set the approval before its delivery failed: Don't run, pressed next, then told the instance to run it."""
        self.add("ask")
        ident = self.ask()
        with mock.patch("supervisor.web_chat.background", side_effect=web_chat.Refused("the disk is full")):
            self.error(self.answer(0), 409, "refused")
        self.refused("ssh_approved", "not answered", id=ident)
        with mock.patch("supervisor.web_chat.background", return_value=("m", "Sent")) as told:
            self.assertEqual(self.answer(1, mid="a-2").status, 200)
        self.assertIn("Not run.", told.call_args.args[2])
        self.assertNotIn("ssh_approved", told.call_args.args[2])
        self.refused("ssh_approved", "operator said no", id=ident)

    def test_dont_run_takes_back_an_approval_not_used(self):
        self.add("ask")
        ident = self.ask()
        action_ticket.approve("ssh", NAME, ident, "2026-12-25T10:00:00")
        self.assertEqual(action_ticket.decline("ssh", NAME, ident, "2026-12-25T10:01:00")["state"], "discarded")

    def test_run_takes_no_extra_text(self):
        self.add("ask")
        self.ask()
        self.error(self.answer(0, other="but as root"), 400, "bad_answer")
        self.assertEqual(outbox._load(NAME)[-1]["state"], "pending")

    def test_an_approval_ends_with_the_host_the_key_and_the_hours(self):
        row = self.add("ask")
        ident = self.ask()
        self.answer(0)
        outbox.update(NAME, ident, approved=(datetime.now() - timedelta(hours=7)).isoformat())
        self.refused("ssh_approved", "waited too long", id=ident)
        ident = self.ask()
        outbox.update(NAME, ident, created=(datetime.now() - timedelta(hours=25)).isoformat())
        self.error(self.answer(0, mid="a-2"), 409, "not_run")
        ident = self.ask()
        self.answer(0, mid="a-3")
        self.server.new_key()
        ssh.trust(NAME, row["id"], self.server.key)
        self.refused("ssh_approved", "key changed since", id=ident)
        self.assertEqual(ssh.runs(NAME), [])

    def allow(self, command, mid="a-1") -> str:
        ident = self.ask(command)
        self.assertEqual(self.answer(2, mid=mid).status, 200)
        return ident

    def test_allow_runs_the_same_request_without_a_card_and_nothing_else(self):
        """#427: only what the card showed, on that host; each run is counted and logged."""
        self.add("ask")
        ident = self.allow(f"echo x >> {self.far}/ran")
        self.assertEqual(ssh.runs(NAME), [])                    # the press runs nothing
        self.assertTrue(self.call("ssh_approved", id=ident)["ok"])
        self.assertIn("exit 0", self.run_ok(f"echo x >> {self.far}/ran", timeout_s=5))
        self.assertEqual((self.far / "ran").read_text(), "x\nx\n")
        self.assertEqual([r["how"] for r in ssh.runs(NAME)], ["allowed", "allowed"])
        self.assertEqual(len(self.cards), 1)
        self.assertIn("on a card", self.run_ok(f"echo x >> {self.far}/ran ", input=""))
        self.assertIn("on a card", self.run_ok(f"echo x >> {self.far}/ran", input="more"))
        self.assertEqual(len(ssh.runs(NAME)), 2)
        shown = allowances.shown(NAME)
        self.assertEqual([(r["used"], r["uses"], r["app"]) for r in shown["active"]], [(2, 20, "ssh")])
        self.assertEqual([r["allowed"] for r in shown["log"]], [True, True])

    def test_an_allowance_ends_with_a_new_key_or_the_host(self):
        row = self.add("ask")
        self.allow("echo hi")
        ssh.trust(NAME, row["id"], row["host_key"])             # the same key confirmed again changes nothing
        self.assertEqual(len(allowances.shown(NAME)["active"]), 1)
        self.server.new_key()
        ssh.trust(NAME, row["id"], self.server.key)
        self.assertEqual(allowances.shown(NAME)["active"], [])
        self.assertIn("on a card", self.run_ok("echo hi"))
        self.answer(2, mid="a-2")
        ssh.remove(NAME, row["id"])
        self.assertEqual(allowances.shown(NAME)["active"], [])

    def test_an_allowance_stopped_before_it_is_redeemed_runs_nothing(self):
        self.add("ask")
        ident = self.allow("echo hi")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["allowances", NAME, "stop", allowances.shown(NAME)["active"][0]["id"]]), 0)
        self.refused("ssh_approved", "permission to repeat it is over", id=ident)
        self.assertIn("on a card", self.run_ok("echo hi"))
        self.assertEqual(ssh.runs(NAME), [])
        self.assertEqual([(r["allowed"], r["why"]) for r in allowances.shown(NAME)["log"]],
                         [(False, "you stopped it")] * 2)

    def test_an_allowance_whose_answer_was_not_delivered_does_not_stand(self):
        self.add("ask")
        ident = self.ask()
        with mock.patch("supervisor.web_chat.background", side_effect=web_chat.Refused("the disk is full")):
            self.error(self.answer(2), 409, "refused")
        self.assertEqual(allowances.shown(NAME)["active"], [])
        self.refused("ssh_approved", "not answered", id=ident)

    def test_an_approved_command_is_recorded_and_stops_with_its_class_or_tool(self):
        """Review of #427: a redeemed SSH card skipped the class check, the action record and the tool's own switch."""
        self.add("ask")
        ident = self.allow("echo hi")
        self.assertTrue(self.call("ssh_approved", id=ident)["ok"])
        self.run_ok("echo hi")
        calls = [r for r in actions.status(NAME)["history"] if r["kind"] == "call"]
        self.assertEqual([(r["tool"], r["mode"]) for r in calls], [("ssh_run", "direct")] * 2)
        with mock.patch.object(core, "disabled_tools", return_value={"ssh_run"}):
            self.refused("ssh_approved", "switched off", id=ident)
        once = self.ask("echo once")
        self.assertEqual(self.answer(0, mid="a-2").status, 200)
        late = self.ask("echo late")
        actions.overreach(NAME, calls[0]["id"])
        self.refused("ssh_approved", "refused after over-reach", id=once)
        self.error(self.answer(2, mid="a-3"), 409, "not_run")   # Allow on a card shown before
        actions.restore(NAME, "irreversible")
        self.assertEqual(allowances.shown(NAME)["active"], [])
        self.assertEqual(len(ssh.runs(NAME)), 2)
        self.assertEqual(self.answer(2, mid="a-4").status, 200)
        self.assertTrue(self.call("ssh_approved", id=late)["ok"])

    def test_a_card_allows_nothing_once_its_host_is_gone(self):
        row = self.add("ask")
        self.ask("echo hi")
        ssh.remove(NAME, row["id"])
        self.error(self.answer(2), 409, "not_run")
        self.assertEqual(allowances.shown(NAME)["active"], [])

    def test_another_answer_to_a_card_whose_allow_was_not_kept_ends_it(self):
        """A crash after Allow and before the answer is stored leaves the card open."""
        self.add("ask")
        for picked, state in ((1, "discarded"), (0, "approved")):
            ident = self.ask(f"echo {picked}")
            action_ticket.allow("ssh", NAME, ident, "2026-12-25T10:00:00")
            self.assertEqual(self.answer(picked, mid=f"a-{picked}").status, 200)
            self.assertEqual(outbox.get(NAME, ident)["state"], state)
            self.assertEqual(allowances.shown(NAME)["active"], [])

    def test_a_file_changed_after_the_approval_is_not_copied(self):
        self.add("ask")
        (self.root / "notes" / "f").write_text("shown")
        r = self.call("ssh_copy", host="Example box", direction="put", local="notes/f", remote=str(self.far / "f"))
        self.answer(0)
        (self.root / "notes" / "f").write_text("other")
        self.refused("ssh_approved", "changed since the operator approved", id=r["result"].split()[1])
        self.assertFalse((self.far / "f").exists())

    def test_a_card_hides_nothing(self):
        self.add("ask")
        for command in ("ls\u202e x", "ls\x1b[8m", "ls\r", "ls " + " " * 40 + "; rm x", "ls\u200b",
                        "ls " + "\u00a0" * 40 + "; rm x", "ls " + "\u2003" * 40 + "; rm x", "ls \u2800; rm x", "ls \u3164",
                        "rm a\ufe0f"):
            with self.subTest(command=command):
                self.refused("ssh_run", "does not show|long gap", host="Example box", command=command)
        self.refused("ssh_run", "too long for one card", host="Example box", command="cat", input="line\n" * 3000)
        self.ask("echo '```\n# not a heading'")
        self.assertIn("````literal\necho '```\n# not a heading'\n````", self.cards[-1]["text"])
        self.ask("echo " + "a" * 200)
        self.assertIn("Its longest line has 205 characters: check that you see it to the end.", self.cards[-1]["text"])

    def test_a_notification_or_a_cut_list_never_offers_run(self):
        self.add("ask")
        self.ask()
        row = self.cards[-1]
        self.assertNotIn("question", web_alerts.event(row))
        with mock.patch.object(waiting, "_open_questions", return_value=[row]):
            self.assertIsNone(next(waiting._questions([NAME], [row]))["choices"])

    def test_free_host_runs_without_a_card_despite_staged_irreversible_actions(self):
        """Bug: Run freely says "without asking you", but an instance in SHAFT_ACTION_INSTANCES still got a card for
        every command on that host."""
        self.add("free")
        with mock.patch.object(actions, "ACTION_INSTANCES", (NAME,)):
            self.assertIn("hello from SSH\n", self.run_ok("echo hello from SSH"))
        self.assertEqual(self.cards, [])
        self.assertEqual([row["how"] for row in ssh.runs(NAME)], ["free"])
        action, = actions.status(NAME)["history"]
        self.assertEqual((action["tool"], action["mode"]), ("ssh_run", "direct"))
        log = (self.sup / "broker.log").read_text()
        self.assertIn(f"class=irreversible action={action['id']} mode=direct -> ok", log)

    def test_free_host_copies_without_a_card_despite_staged_irreversible_actions(self):
        self.add("free")
        (self.root / "notes" / "example.txt").write_text("copy contents")
        remote = self.far / "example.txt"
        with mock.patch.object(actions, "ACTION_INSTANCES", (NAME,)):
            result = self.call("ssh_copy", host="Example box", direction="put", local="notes/example.txt",
                               remote=str(remote))
        self.assertTrue(result["ok"], result)
        self.assertEqual(remote.read_text(), "copy contents")
        self.assertEqual(self.cards, [])
        self.assertEqual([row["how"] for row in ssh.runs(NAME)], ["free"])
        action, = actions.status(NAME)["history"]
        self.assertEqual((action["tool"], action["mode"]), ("ssh_copy", "direct"))

    def test_free_host_refuses_a_command_after_overreach_until_restore(self):
        self.add("free")
        with mock.patch.object(actions, "ACTION_INSTANCES", (NAME,)):
            self.run_ok("true")
            action, = actions.status(NAME)["history"]
            actions.overreach(NAME, action["id"])
            self.refused("ssh_run", "^PermissionError: irreversible actions refused after over-reach",
                         host="Example box", command="true")
            self.assertEqual([row["how"] for row in ssh.runs(NAME)], ["free"])
            self.assertEqual(actions.status(NAME)["history"][-1]["mode"], "refused")
            actions.restore(NAME, "irreversible")
            self.run_ok("true")
        self.assertEqual([row["how"] for row in ssh.runs(NAME)], ["free", "free"])
        self.assertEqual(actions.status(NAME)["history"][-1]["mode"], "direct")
        self.assertEqual(self.cards, [])

    def test_ask_host_shows_a_card_without_routing_a_conservative_action(self):
        self.add("ask")
        with mock.patch.object(actions, "ACTION_INSTANCES", (NAME,)), \
                mock.patch.object(self.b, "_action_route", wraps=self.b._action_route) as route:
            self.assertIn("on a card in front of the operator", self.run_ok("echo hi"))
        route.assert_not_called()
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(ssh.runs(NAME), [])

    def test_only_a_few_cards_in_one_run(self):
        self.add("ask")
        for _ in range(broker.SSH_CARDS_PER_RUN):
            self.ask()
        self.refused("ssh_run", "requests to the operator per run", host="Example box", command="true")


class ApiTest(SSHCase):
    def post(self, path, data=None):
        return self.api(f"/app/v1/ssh/wisp{path}", "POST", data or {})

    def test_the_whole_way_from_the_app(self):
        self.assertEqual(self.get("/app/v1/ssh/wisp"), {"hosts": []})
        found = json.loads(self.post("/scan", {"host": "127.0.0.1", "port": self.server.port}).body)
        self.assertEqual(set(found), {"host", "port", "host_key", "key_type", "fingerprint"})
        body = {"label": "Example box", "host": "127.0.0.1", "port": self.server.port,
                "user": os.environ.get("USER") or os.getlogin(), "host_key": found["host_key"]}
        r = self.post("", body)
        self.assertEqual(r.status, 200, r.body)
        got = json.loads(r.body)
        host = got["hosts"][0]
        self.assertEqual(set(host), {"id", "label", "host", "port", "user", "mode", "state", "key_type", "fingerprint",
                                     "public_key", "tested", "problem"})
        self.assertEqual((got["added"], host["mode"], host["state"]), (host["id"], "ask", "ok"))
        self.error(self.post("", body), 409, "refused")
        failed = json.loads(self.post(f"/{host['id']}/test").body)["hosts"][0]
        self.assertIn("authorized_keys", failed["problem"])
        self.server.authorized.write_text(host["public_key"] + "\n")
        tested = json.loads(self.post(f"/{host['id']}/test").body)["hosts"][0]
        self.assertIsNone(tested["problem"])
        self.assertIsNotNone(datetime.fromisoformat(tested["tested"]).tzinfo)
        self.assertEqual(json.loads(self.post(f"/{host['id']}/mode", {"mode": "free"}).body)["hosts"][0]["mode"], "free")
        self.error(self.post(f"/{host['id']}/mode", {"mode": "always"}), 409, "refused")
        self.error(self.post(f"/{host['id']}/mode"), 400, "bad_request")
        self.run_ok("echo hi")
        run = self.get(f"/app/v1/ssh/wisp/{host['id']}/log")["runs"][0]
        self.assertEqual((run["what"], run["how"], run["state"], run["exit"]), ("echo hi", "free", "done", 0))
        self.assertEqual(json.loads(self.post(f"/{host['id']}/remove").body), {"hosts": []})
        self.error(self.post(f"/{host['id']}/remove"), 404, "not_found")

    def test_nothing_without_the_devices_bearer(self):
        self.assertEqual(self.api("/app/v1/ssh/wisp", bearer=False).status, 401)
        self.assertEqual(self.api("/app/v1/ssh/wisp/scan", "POST", {"host": "x", "port": 22}, bearer=False).status, 401)


class SandboxWayTest(unittest.TestCase):
    """An instance with a key of its own reaches no SSH server past the operator's list, whatever the port."""

    def pump(self, up=(), down=()):
        a, client = socket.socketpair()
        b, server = socket.socketpair()
        got = {}

        def relay():
            try:
                got["counts"] = egress.Egress._pump(client, server, no_ssh=True)
            except egress.Refused as e:
                got["refused"] = str(e)
            finally:
                client.close()
        t = threading.Thread(target=relay, daemon=True)
        t.start()
        for part in up:
            a.sendall(part)
            time.sleep(0.02)
        for part in down:
            b.sendall(part)
            time.sleep(0.02)
        b.settimeout(0.3)
        try:
            got["server"] = b.recv(1000)
        except TimeoutError:
            got["server"] = b""
        a.close()
        b.close()
        t.join(timeout=5)
        return got

    def test_ssh_is_refused_from_either_side_even_in_pieces(self):
        for kw in ({"up": [b"SSH-2.0-x\r\n"]}, {"up": [b"S", b"SH", b"-2.0-x\r\n"]}, {"down": [b"SSH-2.0-OpenSSH\r\n"]}):
            with self.subTest(kw=kw):
                got = self.pump(**kw)
                self.assertIn("ssh_run", got.get("refused", ""))
                self.assertEqual(got["server"], b"")

    def test_anything_else_passes_whole(self):
        for up in ([b"\x16\x03\x01hello"], [b"S", b"Tuff"], [b"SS", b"L"]):
            with self.subTest(up=up):
                self.assertEqual(self.pump(up=up)["server"][:1], up[0][:1])


if __name__ == "__main__":
    unittest.main()
