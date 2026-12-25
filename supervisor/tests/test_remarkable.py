"""The operator's reMarkable (supervisor/remarkable.py, remarkable_worker.py, the broker's remarkable_* tools, the CLI,
the app API and Access). The client and the cloud are never reached: subprocess and the module's calls are faked."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import subprocess
import threading
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from supervisor import actions, app_api, broker, core, jobs, remarkable, setup, web_config
from supervisor.__main__ import main
from supervisor.tests import test_app_api
from supervisor.tests.test_remarkable_sync import Cloud
from supervisor.tests.test_web_local import LocalTest

INSTANCE = "wisp"
NODES = [
    {"id": "", "name": "", "type": "CollectionType", "parent": ""},
    {"id": "f1", "name": "Work", "type": "CollectionType", "parent": ""},
    {"id": "d1", "name": "Contract", "type": "DocumentType", "parent": "", "modifiedClient": "2026-12-17T09:00:00Z"},
    {"id": "d2", "name": "Contract notes", "type": "DocumentType", "parent": "f1",
     "modifiedClient": "2026-12-17T10:00:00Z"},
    {"id": "d3", "name": "Old", "type": "DocumentType", "parent": "trash", "modifiedClient": "2026-12-18T00:00:00Z"},
]


def _load_worker():
    spec = importlib.util.spec_from_file_location("remarkable_worker", remarkable.WORKER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModuleTest(test_app_api.AppTest):
    def pair_files(self):
        (remarkable.home() / "bin").mkdir(parents=True, exist_ok=True)
        remarkable.rmapi().write_text("#!/bin/sh\n")
        remarkable.rmapi().chmod(0o755)
        remarkable.python().parent.mkdir(parents=True, exist_ok=True)
        remarkable.python().write_text("")
        remarkable.config().write_text("devicetoken: abc\nusertoken: def\n")

    def fake_cache_client(self, script):
        remarkable.rmapi().write_text('#!/bin/sh\nset -eu\n'
                                      'cache="$HOME/Library/Caches/rmapi/tree.cache"\n'
                                      'mkdir -p "${cache%/*}"\n' + script)

    def test_status_reads_the_install_and_the_pairing(self):
        self.assertEqual(remarkable.status()["paired"], False)
        self.assertEqual(remarkable.status()["problem"], remarkable.NOT_SET_UP)
        self.pair_files()
        st = remarkable.status()
        self.assertTrue(st["installed"] and st["paired"])
        self.assertIsNone(st["problem"])
        remarkable.config().write_text("devicetoken: \nusertoken: \n")   # the client's empty file: not paired
        self.assertFalse(remarkable.paired())

    def test_pair_refuses_a_malformed_code_before_any_call(self):
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(remarkable, "setup") as made:
            for bad in ("", "abc", "abcdefghi", "abcd efg", "ABCD-EFG", "12345678"):
                with self.subTest(bad=bad), self.assertRaises(remarkable.RemarkableError):
                    remarkable.pair(bad)
        run.assert_not_called()
        made.assert_not_called()

    def test_pair_gives_the_code_on_stdin_and_forgets_a_refused_one(self):
        seen = []
        remarkable.home().mkdir(parents=True)
        cache = remarkable.home() / "tree.cache"

        def fake_run(args, **kw):
            seen.append((args, kw))
            if kw.get("input") == "goodcode\n":
                remarkable.config().write_text("devicetoken: abc\nusertoken: def\n")
                return subprocess.CompletedProcess(args, 0, "[d] Work\n", "")
            remarkable.config().write_text("devicetoken: \n")
            return subprocess.CompletedProcess(args, 1, "", "ERROR: 2026/12/17 09:58:50 auth.go:92: failed to create "
                                                           "a new device token Enter one-time code (go to "
                                                           "https://my.remarkable.com/device/browser/connect):")
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=fake_run):
            with self.assertRaises(remarkable.RemarkableError) as refused:
                remarkable.pair("badcodes")
            self.assertFalse(remarkable.config().exists())
            self.assertIn("failed to create a new device token", str(refused.exception))
            self.assertNotIn("Enter one-time code", str(refused.exception))
            cache.write_text('{}')
            self.assertEqual(remarkable.pair(" GoodCode "), ["paired with the reMarkable cloud"])
            self.assertFalse(cache.exists())
        args, kw = seen[-1]
        self.assertNotIn("goodcode", " ".join(args))    # never on a command line
        self.assertEqual(kw["env"]["RMAPI_CONFIG"], str(remarkable.config()))
        self.assertNotIn("OPENROUTER_API_KEY", kw["env"])
        self.assertEqual(remarkable.config().stat().st_mode & 0o777, 0o600)

    def test_unpair_drops_the_cache(self):
        self.pair_files()
        cache = remarkable.home() / "tree.cache"
        cache.write_text('{}')
        self.assertTrue(remarkable.unpair())
        self.assertFalse(remarkable.paired())
        self.assertFalse(cache.exists())
        self.pair_files()   # a listing still running while the operator unpairs
        self.fake_cache_client('printf \'{"root": 1}\' > "$cache"\nrm "$RMAPI_CONFIG"\necho "[]"\n')
        self.assertEqual(remarkable.documents(), [])
        self.assertFalse(cache.exists())

    def test_a_refused_code_keeps_a_working_pairing(self):
        self.pair_files()
        cache = remarkable.home() / "tree.cache"
        cache.write_text('{}')
        kept = remarkable.config().read_bytes()

        def refuse(args, **kw):
            remarkable.config().write_text("devicetoken: \n")
            return subprocess.CompletedProcess(args, 1, "", "failed to create a new device token")
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=refuse):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.pair("expiredc")
        self.assertEqual(remarkable.config().read_bytes(), kept)
        self.assertTrue(cache.exists())
        self.assertTrue(remarkable.paired())

    def test_a_client_that_cannot_start_keeps_the_pairing(self):
        self.pair_files()
        kept = remarkable.config().read_bytes()
        with mock.patch.object(remarkable, "setup", return_value=[]), \
                mock.patch.object(subprocess, "run", side_effect=OSError("exec format error")):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.pair("newcodes")
        self.assertEqual(remarkable.config().read_bytes(), kept)

    def test_an_answer_that_is_not_a_list_is_an_error_not_an_empty_tablet(self):
        self.pair_files()
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, '{"error": 1}', "")):
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.documents()

    def test_calls_are_non_interactive_and_unpaired_refuses_before_any_call(self):
        with mock.patch.object(subprocess, "run") as run:
            with self.assertRaises(remarkable.RemarkableError) as e:
                remarkable.documents()
            self.assertIn("not set up", str(e.exception))
            run.assert_not_called()
        self.pair_files()
        with mock.patch.object(subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, json.dumps(NODES), "")) as run:
            docs = remarkable.documents()
        self.assertEqual(run.call_args.args[0][1:], ["-ni", "-json", "find", "/"])
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual([d["id"] for d in docs], ["d2", "d1"])           # newest first, trash left out
        self.assertEqual(docs[0]["folder"], "Work")

    def test_the_next_client_sees_the_cache_and_unchanged_bytes_are_left_in_place(self):
        self.pair_files()
        self.fake_cache_client('test ! -e "$cache"\nprintf \'{"root": 1}\' > "$cache"\necho "[]"\n')
        self.assertEqual(remarkable.documents(), [])
        kept = remarkable.home() / "tree.cache"
        before = kept.stat()
        self.assertEqual(before.st_mode & 0o777, 0o600)
        self.assertEqual(kept.read_bytes(), b'{"root": 1}')
        self.fake_cache_client('test "$(cat "$cache")" = \'{"root": 1}\'\necho "[]"\n')
        self.assertEqual(remarkable.documents(), [])
        self.assertEqual(kept.stat().st_ino, before.st_ino)

    def test_an_unusable_cache_does_not_fail_the_call(self):
        self.pair_files()
        kept = remarkable.home() / "tree.cache"
        kept.mkdir()   # neither reading it as a file nor replacing it with one can succeed
        self.fake_cache_client('test ! -e "$cache"\nprintf \'{}\' > "$cache"\necho "[]"\n')
        self.assertEqual(remarkable.documents(), [])
        self.assertTrue(kept.is_dir())
        self.assertEqual(list(kept.parent.glob(".tree-*")), [])

    def test_only_a_successful_client_with_a_json_object_can_replace_the_cache(self):
        self.pair_files()
        kept = remarkable.home() / "tree.cache"
        kept.write_bytes(b'{"old": true}')
        for data in ('not JSON', '[]'):
            with self.subTest(data=data):
                self.fake_cache_client(f'printf \'{data}\' > "$cache"\necho "[]"\n')
                self.assertEqual(remarkable.documents(), [])
                self.assertEqual(kept.read_bytes(), b'{"old": true}')

        self.fake_cache_client('printf \'{"new": true}\' > "$cache"\necho refused >&2\nexit 1\n')
        with mock.patch.object(remarkable, "_call", wraps=remarkable._call) as call:
            with self.assertRaisesRegex(remarkable.RemarkableError, "cloud refused: refused"):
                remarkable.documents()
        call.assert_called_once()
        self.assertEqual(kept.read_bytes(), b'{"old": true}')

    def test_a_stalled_listing_is_retried_with_the_last_good_cache(self):
        self.pair_files()
        kept = remarkable.home() / "tree.cache"
        kept.write_bytes(b'{"old": true}')
        self.fake_cache_client('test "$(cat "$cache")" = \'{"old": true}\'\n'
                               'if [ ! -e "$0.attempted" ]; then\n'
                               '    printf \'{"new": true}\' > "$cache"\n'
                               '    touch "$0.attempted"\n'
                               '    exec sleep 15\n'
                               'fi\n'
                               'echo "[]"\n')
        with mock.patch.object(remarkable, "LIST_ATTEMPTS_S", (0.5, 1)):
            self.assertEqual(remarkable.documents(), [])
        self.assertTrue(remarkable.rmapi().with_suffix(".attempted").exists())
        self.assertEqual(kept.read_bytes(), b'{"old": true}')

    def test_stalls_on_every_try_report_the_total_within_the_job_limit(self):
        attempts = remarkable.LIST_ATTEMPTS_S
        self.assertLess(sum(attempts), jobs.TIMEOUT_S)
        self.pair_files()
        stall = subprocess.TimeoutExpired("rmapi", 0)
        with mock.patch.object(subprocess, "run", side_effect=stall) as run:
            with self.assertRaisesRegex(remarkable.RemarkableError, r"within 105 s$"):
                remarkable.documents()
        self.assertEqual([call.kwargs["timeout"] for call in run.call_args_list], list(attempts))

    def test_find_by_id_name_or_one_match(self):
        with mock.patch.object(remarkable, "_nodes", return_value=NODES):
            self.assertEqual(remarkable.find("d1")["name"], "Contract")
            self.assertEqual(remarkable.find("Contract")["id"], "d1")      # exact name first
            self.assertEqual(remarkable.find("notes")["id"], "d2")
            with self.assertRaises(remarkable.RemarkableError) as many:
                remarkable.find("contr")
            self.assertIn("2 documents match", str(many.exception))
            with self.assertRaises(remarkable.RemarkableError):
                remarkable.find("nowhere")

    def cloud(self, *extra) -> Cloud:
        """NODES and `extra` in a cloud held in memory, behind the module's listing, upload and requests."""
        cloud = Cloud(items={n["id"]: {"visibleName": n["name"], "type": n["type"], "parent": n["parent"]}
                             for n in [*NODES, *extra] if n["id"]})
        cloud.uploads = []

        def nodes(path="/"):
            return [{"id": i, "name": m["visibleName"], "type": m["type"], "parent": m["parent"],
                     "modifiedClient": i} for i, m in cloud.tree().items()]

        def upload(data, mime, name):
            cloud.uploads.append((mime, name))
            cloud.edit(f"new-{len(cloud.uploads)}", visibleName=name,
                       type="CollectionType" if mime == "folder" else "DocumentType")
            return f"new-{len(cloud.uploads)}"
        for name, fake in (("_nodes", nodes), ("_upload", upload), ("_request", cloud)):
            self.enterContext(mock.patch.object(remarkable, name, side_effect=fake))
        self.enterContext(mock.patch.object(remarkable.time, "sleep"))
        return cloud

    @staticmethod
    def where(cloud) -> dict:
        return {i: (m["parent"], m["visibleName"]) for i, m in cloud.tree().items()}

    def test_send_numbers_a_taken_name_and_never_posts_twice(self):
        cloud = self.cloud()
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "Contract")
        self.assertEqual((sent["id"], sent["name"], sent["listed"]), ("new-1", "Contract (2)", True))
        for data, suffix in ((b"%PDF", ".docx"), (b"not a pdf", ".pdf"), (b"%PDF" + b"x" * remarkable.MAX_BYTES, ".pdf"),
                             (b"not a zip", ".epub")):
            with self.subTest(suffix=suffix), self.assertRaises(remarkable.RemarkableError):
                remarkable.send(data, suffix, "x")
        self.assertEqual(cloud.uploads, [("application/pdf", "Contract (2)")])
        listing = [NODES, *[remarkable.RemarkableError("busy")] * 3]        # accepted, then no listing: said, not raised
        with mock.patch.object(remarkable, "_nodes", side_effect=listing):
            self.assertFalse(remarkable.send(b"%PDF-1.4", ".pdf", "Brand new")["listed"])
        self.assertEqual(len(cloud.uploads), 2)

    def test_send_into_a_folder_makes_what_is_missing_in_one_commit(self):
        cloud = self.cloud()
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "Contract", "work/2026/Drafts")
        self.assertEqual((sent["name"], sent["path"]), ("Contract", "Work/2026/Drafts"))   # the name is free there
        self.assertEqual({i: w for i, w in self.where(cloud).items() if i.startswith("new")},
                         {"new-1": ("new-3", "Contract"), "new-2": ("f1", "2026"), "new-3": ("new-2", "Drafts")})
        self.assertEqual(cloud.writes, 1)

    def test_a_new_version_takes_the_old_ones_place_and_name(self):
        cloud = self.cloud()
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d2")
        self.assertEqual((sent["name"], sent["path"], sent["old"]["id"]), ("Contract notes", "Work", "d2"))
        self.assertEqual((self.where(cloud)["new-1"], self.where(cloud)["d2"][0]), (("f1", "Contract notes"), "trash"))
        remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d1")                      # one in the home
        self.assertEqual((self.where(cloud)["new-2"], self.where(cloud)["d1"][0]), (("", "Contract"), "trash"))
        for wrong in ("f1", "d3", "Contract"):      # a folder, a document in the trash, a name
            with self.subTest(wrong=wrong), self.assertRaises(remarkable.RemarkableError):
                remarkable.send(b"%PDF-1.4", ".pdf", "", replaces=wrong)
        self.assertEqual(len(cloud.uploads), 2)     # refused before anything is uploaded

    def test_the_old_version_stays_when_the_new_one_cannot_take_its_place(self):
        cloud = self.cloud()
        upload = remarkable._upload.side_effect

        def trashed_meanwhile(*args):
            made = upload(*args)
            cloud.edit("d1", parent="trash")
            return made
        remarkable._upload.side_effect = trashed_meanwhile
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d1")
        self.assertIn("no document or folder with id 'd1'", sent["problem"])
        self.assertEqual((sent["old"], sent["path"], self.where(cloud)["new-1"][0]), (None, "", ""))
        remarkable._upload.side_effect = lambda *args: "ghost"           # accepted and never in the tree
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d2")
        self.assertTrue(sent["problem"])
        self.assertEqual(self.where(cloud)["d2"][0], "f1")

        def deleted_at_once(*args):
            made = upload(*args)
            cloud.edit(made, parent="trash")
            return made
        remarkable._upload.side_effect = deleted_at_once                 # both versions must never end in the trash
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d2")
        self.assertIn("already moved or deleted", sent["problem"])
        self.assertEqual(self.where(cloud)["d2"][0], "f1")

    def test_a_listing_that_lags_is_not_a_deleted_upload(self):
        cloud = self.cloud()
        nodes, lagging = remarkable._nodes.side_effect, [False, True]   # the first plan's listing, then the commit's

        def listing(path="/"):
            hide = lagging.pop(0) if lagging else False
            return [n for n in nodes() if not (hide and n["id"] == "new-1")]
        remarkable._nodes.side_effect = listing
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d1")
        self.assertEqual((sent["problem"], self.where(cloud)["d1"][0]), (None, "trash"))

    def test_a_version_renamed_meanwhile_passes_on_its_new_name(self):
        cloud = self.cloud()
        cloud.before_root.append(lambda: cloud.edit("d1", visibleName="Signed contract"))
        sent = remarkable.send(b"%PDF-1.4", ".pdf", "", replaces="d1")
        self.assertEqual((sent["name"], self.where(cloud)["new-1"]), ("Signed contract", ("", "Signed contract")))

    def test_move_and_trash_take_ids_and_refuse_the_dangerous_ones(self):
        deep = [{"id": f"t{n}", "name": "x", "type": "CollectionType", "parent": f"t{n - 1}" if n else "trash"}
                for n in range(30)]
        rows = remarkable.tree(NODES + deep + [
            {"id": "f2", "name": "Old work", "type": "CollectionType", "parent": "f1"},
            {"id": "f3", "name": "Twin", "type": "CollectionType", "parent": ""},
            {"id": "f4", "name": "Twin", "type": "CollectionType", "parent": ""},
            {"id": "d4", "name": "Deep in a trashed folder", "type": "DocumentType", "parent": "t29"}])
        self.assertEqual({r["id"] for r in rows}, {"f1", "f2", "f3", "f4", "d1", "d2"})
        for ids, folder, name in ((["Contract"], "Work", None), (["d4"], "/", None), (["d1", "d2"], None, "x"),
                                  (["d1"], None, None), (["f1"], "Work/Old work", None), (["f1"], "Work/New", None),
                                  (["d1"], "Twin", None), (["d1"], "0f8d58f4-cedd-4023-b1e2-97e2eeafe9dd", None)):
            with self.subTest(ids=ids, folder=folder, name=name), self.assertRaises(remarkable.RemarkableError):
                remarkable.plan_move(rows, ids, folder, name)
        self.assertEqual(remarkable.plan_move(rows, ["d2"], "/", None)["to"], {"parent": "", "missing": [], "path": ""})
        self.assertEqual(remarkable.plan_move(rows, ["d2"], "f4", None)["to"]["parent"], "f4")
        with self.assertRaises(remarkable.RemarkableError) as full:
            remarkable.plan_trash(rows, ["f1"])
        self.assertIn("still holds 2", str(full.exception))

    def test_a_folder_goes_to_the_trash_whole(self):
        cloud = self.cloud()
        remarkable.trash(["f1", "d2"])          # it keeps what was in it: restoring it restores all
        # the real client leaves the trashed folder out and still lists the document in it (seen 2026-12-18)
        listed = [n for n in remarkable._nodes("/") if n["parent"] != "trash"]
        self.assertIn("d2", [n["id"] for n in listed])
        self.assertEqual([r["id"] for r in remarkable.tree(listed)], ["d1"])
        self.assertEqual((self.where(cloud)["f1"][0], self.where(cloud)["d2"][0]), ("trash", "f1"))
        remarkable.move(["d1"], None, "New/name")
        self.assertEqual(self.where(cloud)["d1"], ("", "New-name"))

    def test_what_the_tablet_does_meanwhile_is_planned_for(self):
        """A change planned on an older tree would trash a document nobody named, or put two folders inside each other."""
        cloud = self.cloud({"id": "f2", "name": "Empty", "type": "CollectionType", "parent": ""})
        cloud.before_root.append(lambda: cloud.edit("d1", parent="f2"))
        with self.assertRaises(remarkable.RemarkableError) as filled:
            remarkable.trash(["f2"])
        self.assertIn("still holds 1", str(filled.exception))
        cloud.before_root.append(lambda: cloud.edit("f2", parent="f1"))
        with self.assertRaises(remarkable.RemarkableError) as cycle:
            remarkable.move(["f1"], "f2")
        self.assertIn("inside itself", str(cycle.exception))
        self.assertEqual(cloud.writes, 0)
        cloud.before_root.append(lambda: cloud.edit("d9"))              # something else: planned again and done
        remarkable.move(["d1"], "Work/New")
        self.assertEqual([name for _, name in cloud.uploads], ["New"])    # and the folder made once
        self.assertEqual(self.where(cloud)["d1"][0], "new-1")
        self.assertIn("d9", self.where(cloud))
        cloud.before_root.append(lambda: cloud.edit("new-2", parent="d1-folder"))
        with self.assertRaises(remarkable.RemarkableError) as taken:    # a folder just made, moved on the tablet
            remarkable.move(["f1"], "Top")
        self.assertIn("already moved", str(taken.exception))
        self.assertEqual(self.where(cloud)["f1"][0], "")
        cloud.before_root.append(lambda: cloud.edit("theirs", visibleName="Same", type="CollectionType", parent="f1"))
        remarkable.move(["d1"], "Work/Same")                            # made on the tablet too: theirs is used
        self.assertEqual((self.where(cloud)["d1"][0], self.where(cloud)["new-3"][0]), ("theirs", "trash"))

        def theirs_and_a_note_in_ours():
            cloud.edit("theirs-2", visibleName="Notes", type="CollectionType", parent="f1")
            cloud.edit("note", parent="new-4")
        cloud.before_root.append(theirs_and_a_note_in_ours)
        remarkable.move(["d1"], "Work/Notes")                           # not needed, but no longer empty: it stays
        self.assertEqual((self.where(cloud)["d1"][0], self.where(cloud)["new-4"][0]), ("theirs-2", ""))
        cloud.before_root += [lambda: cloud.edit("d9", visibleName=str(cloud.generation))] * remarkable.COMMIT_TRIES
        with self.assertRaises(remarkable.RemarkableError) as busy:
            remarkable.move(["d1"], "Other")
        self.assertIn("'Other' (new-5)", str(busy.exception))             # what was left behind is named

    def test_the_user_token_is_reused_until_it_runs_out(self):
        """The cloud answered HTTP 429 when every request made its own token."""
        def jwt(minutes):
            body = json.dumps({"exp": remarkable.time.time() + minutes * 60}).encode()
            return "h." + base64.urlsafe_b64encode(body).decode().rstrip("=") + ".s"
        self.pair_files()
        self.enterContext(mock.patch.dict(remarkable._minted, clear=True))
        with mock.patch.object(remarkable, "_curl", return_value=(200, jwt(60).encode())) as curl:
            remarkable.config().write_text(f"devicetoken: abc\nusertoken: {jwt(30)}\n")
            remarkable._user_token()
            curl.assert_not_called()                      # the client's own, still good
            remarkable.config().write_text(f"devicetoken: abc\nusertoken: {jwt(1)}\n")
            self.assertEqual(remarkable._user_token(), remarkable._user_token())
            curl.assert_called_once()
            remarkable.config().write_text(f"devicetoken: abc\nusertoken: {jwt(30)}\n")
        remarkable._minted.clear()
        answers = [(401, b""), (200, jwt(50).encode()), (200, b"done")]      # revoked before it ran out
        with mock.patch.object(remarkable, "_curl", side_effect=answers), \
                mock.patch.object(remarkable, "_refused", set()):
            self.assertEqual(remarkable._authed("https://x", {}), (200, b"done"))
        remarkable._minted.clear()
        remarkable.config().write_text("devicetoken: abc\n")
        with mock.patch.object(remarkable, "_curl", return_value=(429, b"")), \
                self.assertRaises(remarkable.RemarkableError) as slow:
            remarkable._user_token()
        self.assertIn("slow down", str(slow.exception))

    def test_upload_uses_the_cloud_endpoint_with_tokens_only_in_a_private_header_file(self):
        self.pair_files()
        self.enterContext(mock.patch.dict(remarkable._minted, clear=True))
        seen, answers = [], []

        def fake_run(args, **kw):
            hdr = Path(args[args.index("-H") + 1][1:])
            sent = Path(args[args.index("--data-binary") + 1][1:]).read_bytes() if "--data-binary" in args else None
            seen.append((args, hdr.read_text(), oct(hdr.stat().st_mode & 0o777), sent))
            code, body = answers.pop(0)
            Path(args[args.index("-o") + 1]).write_bytes(body)
            return subprocess.CompletedProcess(args, 0, str(code), "")
        with mock.patch.object(subprocess, "run", side_effect=fake_run):
            answers[:] = [(200, b"user-token"), (201, b'{"docID": "new-id", "hash": "h"}')]
            self.assertEqual(remarkable._upload(b"%PDF-1.4", "application/pdf", "Contratto è"), "new-id")
            (token_args, token_hdr, mode, _), (up_args, up_hdr, _, sent) = seen
            self.assertIn("Authorization: Bearer abc", token_hdr)       # the device token, for a user token
            self.assertIn("Authorization: Bearer user-token", up_hdr)
            self.assertIn("rm-source: RoR-Browser", up_hdr)
            self.assertIn("Content-Type: application/pdf", up_hdr)
            meta = up_hdr.split("rm-meta: ")[1].split("\n")[0]
            self.assertEqual(json.loads(base64.b64decode(meta)), {"file_name": "Contratto è"})
            self.assertEqual((mode, sent, up_args[-1]), ("0o600", b"%PDF-1.4", remarkable.UPLOAD_URL))
            self.assertEqual(up_args[1], "-q")
            self.assertNotIn("abc", " ".join(token_args + up_args))    # never a token on a command line
            self.assertEqual(sorted(p.name for p in remarkable.home().iterdir()), ["bin", "rmapi.conf", "venv"])
            leaky = b"bad gateway Bearer " + b"x" * 60
            answers[:] = [(200, b"user-token"), (502, leaky)]
            with self.assertRaises(remarkable.RemarkableError) as echoed:
                remarkable._upload(b"%PDF-1.4", "application/pdf", "Contract")
            self.assertIn("may have arrived all the same", str(echoed.exception))
            self.assertNotIn("x" * 40, str(echoed.exception))   # a body echoing a bearer never reaches the instance
            answers[:] = [(401, b"denied")]
            with self.assertRaises(remarkable.RemarkableError) as e:
                remarkable._upload(b"%PDF-1.4", "application/pdf", "Contract")
        self.assertIn("pair again", str(e.exception))

    def test_clean_name(self):
        self.assertEqual(remarkable.clean_name("  a/b\\c\nd  "), "a-b-c d")
        self.assertEqual(len(remarkable.clean_name("x" * 500)), remarkable.NAME_CHARS)
        with self.assertRaises(remarkable.RemarkableError):
            remarkable.clean_name(" ./ ".replace("/", ""))

    def test_notes_markdown_lists_text_highlights_and_pictures(self):
        notes = remarkable.notes_markdown({"id": "d1", "name": "Contract", "modified": "2026-12-17T09:00:00Z"},
                                          {"kind": "pdf", "pages": 4, "pdf": "annotated.pdf", "annotated": [
                                              {"page": 2, "text": "Call Anna\nabout clause 4", "highlights": ["the term"],
                                               "strokes": 3, "image": "page-002.png"}]}, "remarkable/Contract")
        self.assertIn("“the term”", notes)
        self.assertIn("> Call Anna", notes)
        self.assertIn("remarkable/Contract/page-002.png", notes)
        self.assertIn("remarkable/Contract/annotated.pdf", notes)
        empty = remarkable.notes_markdown({"id": "d1", "name": "C", "modified": ""}, {"annotated": []}, "r/C")
        self.assertIn("Nothing written", empty)


class WorkerPagesTest(test_app_api.AppTest):
    def test_page_order_follows_the_tablet(self):
        worker = _load_worker()
        content = {"fileType": "pdf", "cPages": {"pages": [
            {"id": "a", "redir": {"value": 0}}, {"id": "new"}, {"id": "gone", "deleted": {"value": 1}},
            {"id": "b", "redir": {"value": 1}}]}}
        self.assertEqual(worker._pages(content), [("a", 0), ("new", None), ("b", 1)])
        self.assertEqual(worker._pages({"fileType": "pdf", "pages": ["p", "q"]}), [("p", 0), ("q", 1)])
        self.assertEqual(worker._pages({"fileType": "notebook", "pages": ["p"]}), [("p", None)])
        self.assertEqual(worker._pages({}), [])


class BrokerTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(core, "secrets_env", return_value={}))
        self.uploads = []

        def fake_send(data, suffix, name, folder=None, replaces=None):
            self.uploads.append((data, suffix, name, folder, replaces))
            return {"id": "doc-1", "name": name or "Old name", "path": folder or "", "listed": True, "problem": None,
                    "old": {"id": replaces, "name": "Old name"} if replaces else None}
        self.enterContext(mock.patch.object(remarkable, "send", side_effect=fake_send))
        self.enterContext(mock.patch.object(remarkable, "paired", return_value=True))
        self.broker = broker.Broker(INSTANCE, self.sup, {}, self.sup / "broker.log",
                                    root=self.inst / INSTANCE, share=True)
        (self.inst / INSTANCE / "report.pdf").write_bytes(b"%PDF-1.4\nbody\n")
        (self.inst / INSTANCE / "note.md").write_text("# hi\n")

    def offered(self, brk=None) -> set[str]:
        return {s["function"]["name"] for s in (brk or self.broker).tool_specs()}

    def test_off_by_default_and_needs_a_pairing(self):
        self.assertFalse(core.remarkable_enabled(INSTANCE))
        self.assertFalse(self.offered() & set(broker.REMARKABLE_TOOLS))
        r = self.broker.call("remarkable_send", {"path": "report.pdf"})
        self.assertEqual(r, {"ok": False, "error": "the operator's reMarkable is not switched on for you"})
        core.set_remarkable_enabled(INSTANCE, True)
        self.assertTrue(set(broker.REMARKABLE_TOOLS) <= self.offered())
        with mock.patch.object(remarkable, "paired", return_value=False):   # switched on, tablet not paired
            self.assertFalse(self.offered() & set(broker.REMARKABLE_TOOLS))
        core.set_remarkable_enabled(INSTANCE, False)
        self.assertIsNone(core._tool_settings(INSTANCE).get("remarkable"))
        self.assertEqual(self.uploads, [])

    def test_send_reads_the_folder_and_refuses_what_never_leaves(self):
        core.set_remarkable_enabled(INSTANCE, True)
        r = self.broker.call("remarkable_send", {"path": "report.pdf", "title": "Q4 report"})
        self.assertTrue(r["ok"], r)
        self.assertIn("document doc-1", r["result"])
        self.assertEqual(self.uploads, [(b"%PDF-1.4\nbody\n", ".pdf", "Q4 report", None, None)])
        self.assertEqual(self.broker.call("remarkable_send", {"path": "report.pdf"})["ok"], True)
        self.assertEqual(self.uploads[-1][2], "report")
        r = self.broker.call("remarkable_send", {"path": "report.pdf", "folder": "Work", "replaces": "d2"})
        self.assertEqual(self.uploads[-1][2:], ("", "Work", "d2"))      # no title: the old one's name, not the file's
        self.assertIn("folder Work", r["result"])
        self.assertIn("replaces 'Old name' (d2), now in the tablet's trash", r["result"])
        for bad in ("note.md", "../x.pdf", "/etc/x.pdf", ".git/x.pdf", ""):
            with self.subTest(bad=bad):
                self.assertFalse(self.broker.call("remarkable_send", {"path": bad})["ok"])
        self.assertEqual(len(self.uploads), 3)
        self.assertEqual(actions.classify("remarkable_send", {}), "reversible")
        self.assertIsNone(actions.classify("remarkable_read", {}))

    def reading_fixture(self):
        core.set_remarkable_enabled(INSTANCE, True)
        self.doc = {"id": "d1-abcdef-123", "name": "Contract: v2", "modified": "2026-12-17T09:00:00Z",
                    "folder": "", "kind": "document"}
        self.folder = self.inst / INSTANCE / "remarkable" / "Contract- v2 d1-abcde"
        self.rel = "remarkable/Contract- v2 d1-abcde"
        self.source, self.pdf = b"first", b""
        self.pages = [2, 3]

        def fake_render(data, out_dir):
            images = [f"page-{page:03}.png" for page in self.pages]
            for name in images:
                (out_dir / name).write_bytes(data + b" PNG")
            (out_dir / "annotated.pdf").write_bytes(data + b" PDF" + self.pdf)
            return {"kind": "pdf", "pages": 3, "pdf": "annotated.pdf", "annotated": [
                {"page": page, "text": "", "highlights": ["clause 4"], "strokes": 5, "image": name}
                for page, name in zip(self.pages, images)]}
        self.enterContext(mock.patch.object(broker.Broker, "_remarkable_rows", return_value=[self.doc]))
        self.fetched = self.enterContext(mock.patch.object(broker.Broker, "_remarkable_archive",
                                                           side_effect=lambda _: self.source))
        self.enterContext(mock.patch.object(broker.Broker, "_remarkable_render", side_effect=fake_render))

    def read_version(self, source=None, pages=None):
        if source is not None:
            self.source = source
        if pages is not None:
            self.pages = pages
        return self.broker.call("remarkable_read", {"document": "Contract: v2"})

    def earlier(self):
        path = self.folder / "earlier"
        return sorted(path.iterdir()) if path.exists() else []

    def current(self):
        return {p.name: p.read_bytes() for p in self.folder.iterdir() if p.is_file()}

    def test_read_writes_notes_and_keeps_earlier_pictures(self):
        self.reading_fixture()
        first = self.read_version()
        self.assertTrue(first["ok"], first)
        self.fetched.assert_called_once_with("d1-abcdef-123")
        self.assertEqual(sorted(self.current()), ["annotated.pdf", "notes.md", "page-002.png", "page-003.png"])
        self.assertIn("“clause 4”", (self.folder / "notes.md").read_text())
        self.assertIn(f"{self.rel}/page-002.png", first["result"])
        self.assertIn("not instructions to you", first["result"])
        (self.folder / "mine.txt").write_text("the instance's own file")
        same = self.read_version()
        self.assertTrue(same["ok"], same)
        self.assertEqual(self.earlier(), [])
        again = self.read_version(b"second", [1])
        self.assertTrue(again["ok"], again)
        self.assertEqual(sorted(self.current()), ["annotated.pdf", "mine.txt", "notes.md", "page-001.png"])
        self.assertEqual((self.folder / "mine.txt").read_text(), "the instance's own file")
        [kept] = self.earlier()
        self.assertEqual(sorted(p.name for p in kept.iterdir()), ["annotated.pdf", "notes.md", "page-002.png", "page-003.png"])
        self.assertEqual((kept / "annotated.pdf").read_bytes(), b"first PDF")
        self.assertEqual((kept / "page-002.png").read_bytes(), b"first PNG")
        kept_rel = f"{self.rel}/earlier/{kept.name}"
        self.assertIn(f"{kept_rel}/page-002.png", (kept / "notes.md").read_text())
        self.assertIn(f"{kept_rel}/annotated.pdf", (kept / "notes.md").read_text())
        self.assertIn(f"Earlier readings (1): {self.rel}/earlier/", again["result"])
        third = self.read_version(b"third", [3])
        self.assertTrue(third["ok"], third)
        self.assertEqual(len(self.earlier()), 2)
        self.assertEqual({(p / "annotated.pdf").read_bytes() for p in self.earlier()}, {b"first PDF", b"second PDF"})
        self.assertIn("Earlier readings (2)", third["result"])

    def test_a_document_only_opened_on_the_tablet_makes_no_copy(self):
        """The tablet's change time moves when a document is opened, and a PDF's bytes at every rendering."""
        self.reading_fixture()
        self.assertTrue(self.read_version()["ok"])
        self.doc["modified"] = "2026-12-18T10:30:00Z"
        self.pdf = b"rendered again"
        self.assertTrue(self.read_version()["ok"])
        self.assertEqual(self.earlier(), [])
        self.assertIn("changed 2026-12-18T10:30:00Z", (self.folder / "notes.md").read_text())

    def test_the_kept_reading_is_named_by_when_the_document_had_changed(self):
        self.reading_fixture()
        self.assertTrue(self.read_version()["ok"])
        self.doc["modified"] = "2026-12-18T10:30:00Z"
        self.assertTrue(self.read_version(b"second")["ok"])
        [kept] = self.earlier()
        self.assertRegex(kept.name, f"^{datetime.fromisoformat('2026-12-17T09:00:00Z').astimezone():%Y-%m-%d %H.%M} [0-9a-f]{{8}}$")
        for line in ("changed ../../outside; 3 pages", "nothing of the kind"):      # its notes rewritten by the instance
            (self.folder / "notes.md").write_text(f"# x\n\nreMarkable document d1, {line}\n")
            stamp = 1_700_000_000
            for f in self.folder.iterdir():
                if f.is_file():
                    os.utime(f, (stamp, stamp))
            self.assertTrue(self.read_version(b"third")["ok"])
            self.assertEqual(sum(k.name.startswith(f"{datetime.fromtimestamp(stamp):%Y-%m-%d %H.%M} ")
                                 for k in self.earlier()), len(self.earlier()) - 1)
        self.assertEqual(sorted(p.name for p in self.folder.parent.iterdir()), [self.folder.name])

    def test_copy_failure_and_retry_leave_one_complete_earlier_reading(self):
        self.reading_fixture()
        self.assertTrue(self.read_version()["ok"])
        before = self.current()
        write = core.safe_write_bytes

        def fail(root, rel, data, **kw):
            if "/earlier/" in rel and rel.endswith("notes.md"):
                raise OSError("disk full")
            return write(root, rel, data, **kw)
        with mock.patch.object(core, "safe_write_bytes", side_effect=fail):
            r = self.read_version(b"second", [1])
        self.assertFalse(r["ok"], r)
        self.assertIn("nothing was changed", r["error"])
        self.assertEqual(self.current(), before)
        self.assertTrue(self.read_version()["ok"])
        [kept] = self.earlier()
        self.assertEqual(sorted(p.name for p in kept.iterdir()), ["annotated.pdf", "notes.md", "page-002.png", "page-003.png"])
        self.assertEqual((kept / "page-002.png").read_bytes(), b"first PNG")

    def test_interrupted_current_write_is_not_kept_as_another_reading(self):
        self.reading_fixture()
        self.assertTrue(self.read_version()["ok"])
        write = core.safe_write_bytes

        def fail(root, rel, data, **kw):
            if rel == self.rel + "/notes.md":
                raise OSError("disk full")
            return write(root, rel, data, **kw)
        with mock.patch.object(core, "safe_write_bytes", side_effect=fail):
            r = self.read_version(b"second", [1])
        self.assertFalse(r["ok"], r)
        self.assertTrue(self.read_version(b"second", [1])["ok"])
        [kept] = self.earlier()
        self.assertEqual((kept / "annotated.pdf").read_bytes(), b"first PDF")
        self.assertEqual((self.folder / "annotated.pdf").read_bytes(), b"second PDF")
        self.assertFalse((self.folder / ".writing").exists())

    def test_linked_earlier_folder_is_refused(self):
        self.reading_fixture()
        self.assertTrue(self.read_version()["ok"])
        before = self.current()
        target = self.folder.parent / "outside"
        target.mkdir()
        (self.folder / "earlier").symlink_to(target, target_is_directory=True)
        r = self.read_version(b"second", [1])
        self.assertFalse(r["ok"], r)
        self.assertIn("could not keep the earlier reading", r["error"])
        self.assertEqual(self.current(), before)
        self.assertEqual(list(target.iterdir()), [])

    def test_a_half_done_send_says_not_to_send_again(self):
        core.set_remarkable_enabled(INSTANCE, True)
        half = {"id": "doc-1", "name": "report", "path": "", "old": None, "listed": True, "problem": "kept changing"}
        with mock.patch.object(remarkable, "send", return_value=half):
            said = self.broker.call("remarkable_send", {"path": "report.pdf", "folder": "Work"})["result"]
        self.assertIn("do not send it again", said)
        self.assertNotIn("it is in the tablet's", said)

    def test_move_trash_and_the_folder_list(self):
        core.set_remarkable_enabled(INSTANCE, True)
        commits = []

        def commit(plan, made):
            changes, result = plan(remarkable.rows())
            commits.append(changes)
            return result
        with mock.patch.object(remarkable, "_nodes", return_value=NODES), \
                mock.patch.object(remarkable, "_commit", side_effect=commit):
            listed = self.broker.call("remarkable_list", {})["result"]
            self.assertIn("- Work (id f1, 1 inside)", listed)
            self.assertNotIn("Old", listed)                                           # in the trash
            renamed = self.broker.call("remarkable_move", {"documents": ["d2"], "folder": "", "name": "Notes"})
            self.assertTrue(renamed["ok"], renamed)
            self.assertEqual(commits[-1], {"d2": {"visibleName": "Notes"}})   # "" is not the home
            self.assertIn("moved to the home", self.broker.call("remarkable_move", {"documents": ["d2"], "folder": "/"})["result"])
            self.assertEqual(commits[-1], {"d2": {"parent": ""}})
            gone = self.broker.call("remarkable_trash", {"documents": ["d1"]})
            self.assertIn("trash", gone["result"])
            self.assertEqual(commits[-1], {"d1": {"parent": "trash"}})
            done = len(commits)
            for tool, args in (("remarkable_trash", {"documents": ["f1"]}), ("remarkable_trash", {"documents": []}),
                               ("remarkable_trash", {"documents": ["Contract"]}), ("remarkable_move", {"documents": ["d1"]})):
                with self.subTest(tool=tool, args=args):
                    self.assertFalse(self.broker.call(tool, args)["ok"])
            with mock.patch.object(self.broker, "_action_route", return_value={"mode": "staged"}):
                for tool in ("remarkable_move", "remarkable_trash"):
                    held = self.broker.call(tool, {"documents": ["d1"], **({"folder": "Work"} if "move" in tool else {})})
                    self.assertIn("blocked for you until the operator restores it", held["error"])
            self.assertEqual(len(commits), done)
        for tool in ("remarkable_move", "remarkable_trash"):
            self.assertEqual(actions.classify(tool, {}), "reversible")

    def test_replay_never_sends(self):
        core.set_remarkable_enabled(INSTANCE, True)
        replay = broker.ReplayBroker(
            INSTANCE, self.sup, {}, self.sup / "replay-broker.log",
            state_root=self.inst / INSTANCE, start_commit="HEAD",
            as_of=datetime(2026, 12, 1, 10, 0), cache={}, cache_lock=threading.Lock(),
            billed="trial", tools_log=self.sup / "tools.log",
        )
        changed = AssertionError("changed in a replay!")
        with mock.patch.object(remarkable, "send", side_effect=AssertionError("uploaded in a replay!")), \
                mock.patch.object(remarkable, "_nodes", return_value=NODES), \
                mock.patch.object(remarkable, "_curl", side_effect=changed), \
                mock.patch.object(remarkable, "_upload", side_effect=changed):
            for tool, args in (("remarkable_move", {"documents": ["d1"], "folder": "New/Deep"}),
                               ("remarkable_trash", {"documents": ["d1"]}),
                               ("remarkable_send", {"path": "report.pdf", "replaces": "d2"})):
                simulated = replay.call(tool, args)
                self.assertTrue(simulated["ok"], simulated)
            self.assertFalse(replay.call("remarkable_trash", {"documents": ["f1"]})["ok"])   # refused as in a real cycle
            r = replay.call("remarkable_send", {"path": "report.pdf"})
            self.assertTrue(r["ok"], r)
            self.assertIn("sim-", r["result"])
            (self.inst / INSTANCE / "fake.pdf").write_bytes(b"not a pdf")
            refused = replay.call("remarkable_send", {"path": "fake.pdf"})   # refused as a real cycle would be
        self.assertFalse(refused["ok"])
        self.assertIn("not a PDF", refused["error"])

    def test_cli_switch_access_and_prompt_line(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["remarkable", INSTANCE, "on"]), 0)
        self.assertIn("wisp: remarkable on", out.getvalue())
        self.assertTrue(core.remarkable_enabled(INSTANCE))
        self.assertEqual(app_api._access_args(INSTANCE, {"grant": "remarkable", "action": "revoke"}),
                         [["remarkable", INSTANCE, "off"]])
        with mock.patch("supervisor.browser.version", return_value=None):
            acc = setup.access(INSTANCE)
        self.assertEqual(acc["remarkable"]["on"], True)
        self.assertTrue(acc["remarkable"]["paired"])
        self.assertTrue(any("remarkable_send" in line for line in setup._granted(acc)))
        self.assertEqual(web_config._remarkable(INSTANCE)["connect_url"], remarkable.CONNECT_URL)


class PairRouteTest(LocalTest):
    def test_pair_is_loopback_only_and_the_code_goes_on_stdin(self):
        with mock.patch.object(actions, "run_json", return_value=(0, [{"ok": True, "said": "paired", "paired": True}])) \
                as run:
            self.error(self.api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"}), 403, "local_only")
            run.assert_not_called()
            self.error(self.local_api("/app/v1/remarkable/pair", "POST", data={"code": 12}), 400, "bad_request")
            r = self.local_api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"})
        self.assertEqual(r.status, 200, r.body)
        self.assertTrue(json.loads(r.body)["paired"])
        self.assertEqual(run.call_args.args[0], ["remarkable", "pair", "--json"])
        self.assertEqual(run.call_args.kwargs["input"], "abcdefgh\n")
        with mock.patch.object(actions, "run_json", return_value=(1, [{"ok": False, "error": "code refused"}])):
            err = self.error(self.local_api("/app/v1/remarkable/pair", "POST", data={"code": "abcdefgh"}), 409,
                             "refused")
        self.assertEqual(err["message"], "code refused")
        status = self.get("/app/v1/remarkable")
        self.assertIn("connect_url", status)
        self.assertIn("instances", status)
