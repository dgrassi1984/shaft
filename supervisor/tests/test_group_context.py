"""The operator's group context is separate from conversations and grants."""
import json
from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from supervisor import core, group_context as context, messages, thread_groups as groups, web_chat
from supervisor.tests import test_app_api as app


class GroupContextTest(app.AppTest):
    name = "wisp"
    threads_path = "/app/v1/threads/wisp"

    def setUp(self):
        super().setUp()
        self.gid = groups.create(self.name, "Business plan")["id"]
        self.path = f"{self.threads_path}/groups/{self.gid}/context"
        self.store = self.sup / "web/group-context/wisp.json"
        self.root = self.inst / self.name

    def change(self, op, **data):
        return self.get(f"{self.path}/{op}", method="POST", data=data)

    def refuse(self, op, status, code, **data):
        return self.error(self.api(f"{self.path}/{op}", "POST", data), status, code)

    def document(self, name="plan.md"):
        path = self.root / "notes/docs" / name
        path.write_text("# Plan")
        return path

    def multipart(self, payload):
        return self.api(self.path + "/file", "POST",
                        body=(b'--B\r\nContent-Disposition: form-data; name="file"; filename="report.txt"\r\n'
                              b"Content-Type: application/octet-stream\r\n\r\n" + payload + b"\r\n--B--\r\n"),
                        headers={"content-type": "multipart/form-data; boundary=B"})

    def test_instructions_revisions_and_limits(self):
        self.assertEqual(self.get(self.path), {"group": {"id": self.gid, "name": "Business plan"},
                                               "rev": 0, "instructions": "", "sources": [], "decisions": []})
        self.assertIsNone(self.get(self.threads_path)["groups"][0]["context"])
        self.assertFalse(self.store.exists())
        text = "  Use version 3.\nKeep `this` and ``` too.  \n"
        row = self.change("instructions", rev=0, text=text)
        self.assertEqual(row["instructions"], text.rstrip())
        self.assertEqual(row["rev"], 1)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.change("instructions", rev=1, text=text), row)
        error = self.refuse("instructions", 409, "stale", rev=0, text="stale")
        self.assertEqual(error["rev"], 1)
        self.refuse("instructions", 400, "bad_request", rev=True, text="bad")
        self.refuse("instructions", 409, "refused", rev=1, text="x" * 8001)
        self.assertEqual(self.get(self.path), row)
        self.assertIn("````\n" + text.rstrip() + "\n````", context.prompt_block(self.name, self.gid))
        cleared = self.change("instructions", rev=1, text=" ")
        self.assertEqual(cleared["rev"], 2)
        self.assertEqual(context.summary(self.name), {})
        self.assertEqual(context.prompt_block(self.name, self.gid), "")

    def test_sources_and_dynamic_availability(self):
        document = self.document()
        artifact = self.root / "notes/artifacts/plan"
        artifact.mkdir(parents=True)
        (artifact / "index.md").write_text("# Artifact title")
        with tempfile.TemporaryDirectory() as temp:
            shared = Path(temp).resolve()
            (shared / "budget.xlsx").write_text("budget")
            (shared / "inside").symlink_to("budget.xlsx")
            grants = {"finance": shared}
            with mock.patch.object(core, "shared_folders", side_effect=lambda n: dict(grants)):
                self.change("source", kind="document", ref="plan.md")
                self.change("source", kind="artifact", ref="plan")
                self.change("source", kind="shared", ref="shared/finance/inside", title=" Budget\nsheet ")
                self.change("source", kind="link", ref="https://example.com/plan")
                row = self.get(self.path)
                self.assertEqual([s["title"] for s in row["sources"]],
                                 ["plan.md", "Artifact title", "Budget sheet", "example.com"])
                self.assertEqual(row["sources"][0]["ref"], "notes/docs/plan.md")
                self.assertTrue(all(s["available"] and s["why"] is None for s in row["sources"]))
                self.assertNotIn("available", self.store.read_text())
                self.refuse("source", 409, "refused", kind="document", ref="notes/docs/plan.md")
                initial_revision = self.get(self.threads_path)["threads_rev"]
                grants.clear()
                absent = self.get(self.path)
                self.assertFalse(absent["sources"][2]["available"])
                self.assertIn("no longer shared", absent["sources"][2]["why"])
                self.assertIn("Not accessible now", context.prompt_block(self.name, self.gid))
                self.assertIn("do not rely", context.prompt_block(self.name, self.gid))
                self.assertEqual(context.summary(self.name)[self.gid]["unavailable"], 1)
                self.assertNotEqual(initial_revision, self.get(self.threads_path)["threads_rev"])
                grants["finance"] = shared
                self.assertEqual(self.get(self.path), row)
                self.assertEqual(initial_revision, self.get(self.threads_path)["threads_rev"])
                document.unlink()
                self.assertFalse(self.get(self.path)["sources"][0]["available"])
                self.assertEqual(context.summary(self.name)[self.gid]["unavailable"], 1)
                self.change("source-remove", id=row["sources"][0]["id"])
                self.assertEqual(len(self.get(self.path)["sources"]), 3)
                self.refuse("source-remove", 404, "not_found", id="gone")

    def test_paths_and_links_refuse_outside_without_probing(self):
        outside = self.root / "outside.md"
        outside.write_text("outside")
        (self.root / "notes/docs/link.md").symlink_to(outside)
        (self.root / "notes/docs/dir").symlink_to(self.root, target_is_directory=True)
        with tempfile.TemporaryDirectory() as temp:
            share = Path(temp).resolve()
            (share / "escape").symlink_to(outside)
            (share / "missing").symlink_to(outside.with_name("missing.md"))
            with mock.patch.object(core, "shared_folders", return_value={"finance": share}):
                for kind, ref in (("document", "../outside.md"), ("document", "link.md"),
                                  ("document", "dir/outside.md"), ("artifact", "../outside"),
                                  ("shared", "shared/finance/../outside.md"),
                                  ("shared", "shared/finance/escape"), ("shared", "shared/finance/missing"),
                                  ("shared", "shared/ungranted/budget.xlsx"), ("file", "outside.md"),
                                  ("link", "file:///tmp/file"), ("link", "https://user:pass@example.com"),
                                  ("link", "https://example.com/" + "a" * 2000)):
                    with self.subTest(kind=kind, ref=ref[:60]):
                        err = self.refuse("source", 409, "refused", kind=kind, ref=ref)
                        self.assertNotIn(str(outside), err["message"])
                self.assertFalse(self.store.exists())

    def test_real_grants_and_replaced_source(self):
        with tempfile.TemporaryDirectory() as temp:
            share = Path(temp).resolve() / "finance"
            share.mkdir()
            file = share / "budget"
            file.write_text("budget")
            core.add_shared_folder(self.name, share)
            self.change("source", kind="shared", ref="shared/finance/budget")
            core.remove_shared_folder(self.name, "finance")
            self.assertFalse(self.get(self.path)["sources"][0]["available"])
            core.add_shared_folder(self.name, share)
            self.assertTrue(self.get(self.path)["sources"][0]["available"])
            file.unlink()
            file.symlink_to(self.root / "notes/docs")
            self.assertFalse(self.get(self.path)["sources"][0]["available"])
            self.assertNotIn(str(self.root), self.get(self.path)["sources"][0]["why"])

    def test_summary_does_not_open_documents_or_artifacts(self):
        self.document()
        self.change("source", kind="document", ref="plan.md")
        self.change("source", kind="link", ref="https://example.com/")
        empty = groups.create(self.name, "Instructions only")["id"]
        context.set_instructions(self.name, empty, "Instruction", 0)
        with (mock.patch.object(context, "_read", wraps=context._read) as read,
              mock.patch.object(context, "_stat_below", wraps=context._stat_below) as check,
              mock.patch.object(core, "shared_folders", side_effect=AssertionError("no share")),
              mock.patch("supervisor.docs.listing", side_effect=AssertionError("no listing")),
              mock.patch("supervisor.artifacts.summary", side_effect=AssertionError("no artifact scan"))):
            result = context.summary(self.name)
        self.assertEqual(result[self.gid]["sources"], 2)
        self.assertEqual(result[empty]["sources"], 0)
        read.assert_called_once_with(self.name)
        check.assert_called_once()

    def test_source_and_decision_counts_and_prompt_quoting(self):
        self.refuse("source", 409, "refused", kind="link", ref="https://example.com", title="x" * 201)
        for i in range(30):
            self.change("source", kind="link", ref=f"https://example.com/{i}", title="x\n]\nSources")
        self.refuse("source", 409, "refused", kind="link", ref="https://example.com/extra")
        self.refuse("decision", 409, "refused", text="x" * 1001)
        self.refuse("decision", 409, "refused", text="  ")
        for i in range(50):
            context.add_decision(self.name, self.gid, f"Decision {i}\n]\nOther")
        self.refuse("decision", 409, "refused", text="extra")
        block = context.prompt_block(self.name, self.gid)
        self.assertEqual(block.splitlines().count("]"), 1)
        self.assertIn(r"Decision 49\n]\nOther", block)
        self.assertIn("x ] Sources", block)
        self.assertEqual(context.summary(self.name)[self.gid]["decisions"], 50)

    def test_decision_provenance_edit_and_remove(self):
        chat = self.chat([], cid="web-a", title="Proposal")
        self.refuse("decision", 409, "refused", text="Use v3", cid=chat["id"])
        groups.assign(self.name, chat["id"], self.gid)
        row = self.change("decision", text="Use v3", cid=chat["id"])
        decision = row["decisions"][0]
        self.assertEqual(decision["from"], {"cid": chat["id"], "title": "Proposal"})
        row = self.change("decision-edit", id=decision["id"], text="Use v4")
        self.assertEqual(row["decisions"], [{**decision, "text": "Use v4"}])
        row = self.change("decision", text="Publish on Monday")
        self.assertEqual(row["decisions"][1]["from"], None)
        self.change("decision-remove", id=decision["id"])
        self.refuse("decision-edit", 404, "not_found", id=decision["id"], text="Use v5")
        self.refuse("decision", 404, "not_found", text="Unknown", cid="web-gone")

    def test_move_archive_reopen_main_and_voice(self):
        chat = self.chat([app.turn("user", "2026-11-03T14:00:00", "Hello")], cid="web-a")
        group_b = groups.create(self.name, "Other")["id"]
        context.set_instructions(self.name, self.gid, "Version 3", 0)
        context.set_instructions(self.name, group_b, "Version 4", 0)
        groups.assign(self.name, chat["id"], self.gid)
        before = web_chat.load(chat["id"])

        def prompt(c):
            return "\n".join(m["content"] for m in web_chat._api_messages(c) if m["role"] == "system")

        self.assertIn("Version 3", prompt(chat))
        with mock.patch.object(web_chat, "_post", return_value=(200, {})) as post:
            web_chat.warm_voice(chat)
        self.assertIn("Version 3", str(post.call_args.args[2]["messages"]))
        groups.assign(self.name, chat["id"], group_b)
        self.assertIn("Version 4", prompt(chat))
        self.assertNotIn("Version 3", prompt(chat))
        self.assertEqual(web_chat.load(chat["id"]), before)
        self.assertNotIn("Version 4", prompt(web_chat.from_chat(self.name, create=True)))
        with mock.patch.object(web_chat, "_end_at_api", return_value=(404, {"error": {"type": "not_found"}})):
            self.get("/app/v1/chat/wisp/end", method="POST", data={"cid": chat["id"]})
        self.assertNotIn("Version 4", prompt(web_chat.load(chat["id"])))
        self.get("/app/v1/chat/wisp/reopen", method="POST", data={"cid": chat["id"]})
        self.assertIn("Version 4", prompt(web_chat.load(chat["id"])))
        groups.assign(self.name, chat["id"], None)
        self.assertNotIn("Context of the group", prompt(web_chat.load(chat["id"])))

    def test_delete_group_keeps_files_and_recreated_group_is_empty(self):
        document = self.document()
        self.change("source", kind="document", ref="plan.md")
        from supervisor import battery, delete
        with (mock.patch.object(delete, "SUP_DIR", self.sup),
              mock.patch.object(battery, "BACKUP", self.sup / "backup")):
            self.assertIn(self.store, delete.own_files(self.name))
        groups.delete(self.name, self.gid)
        self.assertTrue(document.exists())
        self.assertNotIn(self.gid, json.loads(self.store.read_text())["groups"])
        self.error(self.api(self.path), 404, "not_found")
        new = groups.create(self.name, "Business plan")["id"]
        self.assertEqual(context.prompt_block(self.name, new), "")

    def test_corrupt_storage_is_not_overwritten_and_replies_work(self):
        chat = self.chat([], cid="web-a")
        groups.assign(self.name, chat["id"], self.gid)
        self.store.parent.mkdir(parents=True)
        for corrupt in ("{", '{"rev": true, "groups": {}}', '{"rev": 0, "groups": {"g": {}}}'):
            self.store.write_text(corrupt)
            with mock.patch.object(core, "log") as log:
                self.assertEqual(context.prompt_block(self.name, self.gid), "")
                self.assertIsInstance(web_chat._api_messages(chat), list)
                log.assert_called()
            self.refuse("instructions", 409, "refused", text="new", rev=0)
            self.assertEqual(self.store.read_text(), corrupt)

    def test_upload_and_limit(self):
        with mock.patch.object(messages, "ATTACH_MAX_BYTES", 4):
            self.error(self.multipart(b"12345"), 409, "refused")
            self.assertFalse(self.store.exists())
            self.assertFalse((self.root / "attachments").exists())
            response = self.multipart(b"1234")
        self.assertEqual(response.status, 200, response.body)
        row = json.loads(response.body)
        source = row["sources"][0]
        self.assertEqual(source["kind"], "file")
        self.assertEqual(source["title"], "report.txt")
        self.assertTrue(source["available"])
        file = self.root / source["ref"]
        self.assertEqual(file.read_bytes(), b"1234")
        self.change("source-remove", id=source["id"])
        self.assertTrue(file.exists())

    def test_times_carry_their_offset(self):
        """Bug (2026-12-18): the stored local times went out as they are, and the apps refused the whole answer."""
        r = self.api(self.path + "/source", "POST", {"kind": "link", "ref": "https://example.com/plan"})
        self.assertEqual(r.status, 200)
        r = self.api(self.path + "/decision", "POST", {"text": "Version 3"})
        body = json.loads(r.body)
        for at in (body["sources"][0]["added"], body["decisions"][0]["confirmed"]):
            self.assertIsNotNone(datetime.fromisoformat(at).tzinfo, at)

    def test_malformed_and_unpaired_requests(self):
        self.error(self.api(self.path, bearer=False), 401, "unpaired")
        self.error(self.api(self.path + "/instructions", "POST", {"rev": 0}), 400, "bad_request")
        self.refuse("source", 400, "bad_request", kind="link", ref=1)
        self.refuse("decision", 400, "bad_request", text="Decision", cid=[])
        self.error(self.api(self.path + "/file", "POST", data={}), 400, "bad_request")
        self.assertFalse(self.store.exists())

    def test_threads_revision_changes_for_context_edits(self):
        old = self.get(self.threads_path)["threads_rev"]
        self.change("instructions", rev=0, text="First")
        new = self.get(self.threads_path)
        self.assertNotEqual(old, new["threads_rev"])
        self.assertEqual(new["groups"][0]["context"],
                         {"instructions": True, "sources": 0, "unavailable": 0, "decisions": 0})
        self.change("instructions", rev=1, text="Second")
        newest = self.get(self.threads_path)["threads_rev"]
        self.assertNotEqual(new["threads_rev"], newest)
        self.assertEqual(newest, self.get("/app/v1/instances")["instances"][0]["threads_rev"])


if __name__ == "__main__":
    unittest.main()
