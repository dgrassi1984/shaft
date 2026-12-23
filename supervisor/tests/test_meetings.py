"""Meeting uploads through the app API and CLI, with a temporary supervisor directory."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import Message
from threading import Event
from unittest import mock

from supervisor import apns, meetings, messages, speakers, web, webpush
from supervisor.tests.test_app_api import AppTest
from supervisor.tests.test_web import HOST, ME

MEETINGS = "/app/v1/meetings"
CHUNK_HEADERS = {"Content-Type": "application/octet-stream"}


class MeetingTest(AppTest):
    def create(self, **fields):
        response = self.api(MEETINGS, "POST", {
            "mode": "online", "started": "2026-01-01T12:00:00Z", "device": "example recorder", "ext": "caf",
            **fields,
        })
        self.assertEqual(response.status, 201, response.body)
        row = json.loads(response.body)
        self.assertEqual(row, {"id": row["id"], "chunk_size": meetings.CHUNK_SIZE, "received": []})
        self.assertRegex(row["id"], r"^m-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}$")
        return MEETINGS + "/" + row["id"], self.sup / "meetings" / row["id"]

    def chunk(self, path, index, body):
        return self.api(f"{path}/chunk/{index}", "PUT", body=body, headers=CHUNK_HEADERS)

    def finish(self, path, body, count, **fields):
        return self.api(path + "/finish", "POST", {
            "size": len(body), "sha256": hashlib.sha256(body).hexdigest(), "chunks": count, **fields,
        })

    def assert_error(self, response, status, code, detail=None):
        self.assertEqual(response.status, status, response.body)
        error = json.loads(response.body)["error"]
        self.assertEqual(error["code"], code)
        if detail is not None:
            self.assertIn(detail, error["message"])

    def test_create_stores_expected_size(self):
        for expected_size in (0, 123):
            with self.subTest(expected_size=expected_size):
                path, folder = self.create(expected_size=expected_size)
                self.assertEqual(json.loads((folder / "meeting.json").read_bytes())["expected_size"], expected_size)
                row = self.get(path)
                self.assertEqual(row["expected_size"], expected_size)
                self.assertIsNone(row["size"])
        path, _ = self.create()
        self.assertIsNone(self.get(path).get("expected_size"))

    def test_create_rejects_invalid_expected_size(self):
        for expected_size in (-1, True, False, "123", None):
            with self.subTest(expected_size=expected_size):
                response = self.api(MEETINGS, "POST", {
                    "mode": "online", "started": "2026-01-01T12:00:00Z", "device": "example", "ext": "caf",
                    "expected_size": expected_size,
                })
                self.assert_error(response, 400, "bad_request", "expected_size must be a non-negative integer.")

    def test_out_of_order_resend_and_finish(self):
        sidecar = {"channels": ["microphone", "system"], "gaps": [{"start": 13.5}]}
        path, folder = self.create(sidecar=sidecar, title="Example", account="example")
        self.assertEqual(json.loads((folder / "sidecar.json").read_bytes()), sidecar)
        first = b"abcd" * (512 * 1024)
        second = b"tail"
        self.assertEqual(json.loads(self.chunk(path, 1, b"old").body), {"received": [1]})
        self.assertEqual(json.loads(self.chunk(path, 0, first).body), {"received": [0, 1]})
        self.assertEqual(json.loads(self.chunk(path, 1, second).body), {"received": [0, 1]})
        self.assertEqual(self.get(path + "/upload"), {"received": [0, 1], "chunk_size": 2_097_152})
        response = self.finish(path, first + second, 2)
        self.assertEqual(response.status, 200, response.body)
        row = json.loads(response.body)
        self.assertEqual(row, self.get(path))
        self.assertEqual(row["state"], "queued")
        self.assertEqual(row["channels"], sidecar["channels"])
        self.assertEqual(row["account"], "example")
        self.assertEqual(row["chunks_received"], [0, 1])
        self.assertEqual(row["sha256"], hashlib.sha256(first + second).hexdigest())
        self.assertEqual((folder / "audio.caf").read_bytes(), first + second)
        self.assertFalse((folder / "upload").exists())
        self.assertEqual(self.finish(path, first + second, 2).status, 200)
        self.assert_error(self.chunk(path, 1, second), 409, "refused")

    def test_an_upload_with_no_listen_worker_fails_saying_so_and_listen_on_queues_it_issue_58(self):
        # Bug #58 (a Mac without admin rights): the recording was marked queued, and with no Listen worker it stayed
        # queued with no word. Now it fails with the fix, keeps its audio, and `shaft listen on` queues it again.
        from supervisor import listen_setup
        with mock.patch.object(listen_setup, "missing", return_value=listen_setup.NOT_SET_UP):
            path, folder = self.create(title="Example")
            self.assertEqual(self.chunk(path, 0, b"tail").status, 200)
            response = self.finish(path, b"tail", 1)
            self.assertEqual(response.status, 200, response.body)
            row = json.loads(response.body)
            self.assertEqual((row["state"], row["error"]), ("failed", listen_setup.NOT_SET_UP))
            self.assertIn("shaft listen on", row["error"])
            self.assertEqual((folder / "audio.caf").read_bytes(), b"tail")
            pushed = webpush.notify.call_args.args[0]
            self.assertEqual((pushed["title"], pushed["body"]), ("Meeting failed: Example", listen_setup.NOT_SET_UP))
            self.assertEqual(self.finish(path, b"tail", 1).status, 200)   # the app's retry of finish changes nothing
            self.assertEqual(meetings.requeue_waiting(), [])               # still no worker: nothing to queue
        self.assertEqual(meetings.requeue_waiting(), [row["id"]])
        row = self.get(path)
        self.assertEqual((row["state"], row["error"], row.get("waiting_for_listen")), ("queued", None, None))
        meetings.set_state(row["id"], "processing")
        meetings.set_state(row["id"], "failed", error="Audio decode failed: moov atom not found")
        self.assertEqual(meetings.requeue_waiting(), [])                   # a real failure is never requeued

    def test_repeat_create_recovers_the_same_meeting_and_chunk_receipt(self):
        client_id = "8f5ab4c1-f51f-4f5e-bac7-5a732202c2b0"
        path, folder = self.create(client_id=client_id, title="Original")
        self.assertEqual(self.chunk(path, 0, b"audio").status, 200)
        retry = self.api(MEETINGS, "POST", {
            "mode": "online", "started": "2026-01-01T12:00:00Z", "device": "example recorder", "ext": "caf",
            "client_id": client_id.upper(), "title": "Retry",
        })
        self.assertEqual(retry.status, 201, retry.body)
        self.assertEqual(json.loads(retry.body), {
            "id": folder.name, "chunk_size": meetings.CHUNK_SIZE, "received": [0],
        })
        self.assertEqual(json.loads((folder / "meeting.json").read_bytes())["client_id"], client_id)
        self.assertEqual([(row["id"], row["title"]) for row in self.get(MEETINGS)["meetings"]],
                         [(folder.name, "Original")])

    def test_finish_mismatch_leaves_upload_resumable(self):
        path, folder = self.create()
        self.assertEqual(self.chunk(path, 1, b"b").status, 200)
        self.assert_error(self.finish(path, b"ab", 2), 409, "refused", "Chunk 0 is missing")
        self.assertEqual(self.get(path + "/upload")["received"], [1])
        self.assertEqual(self.chunk(path, 0, b"a").status, 200)
        self.assert_error(self.finish(path, b"ab", 2, size=1), 409, "refused", "Expected 1")
        self.assert_error(self.finish(path, b"ab", 2, sha256="0" * 64), 409, "refused", "SHA-256")
        self.assertEqual(self.get(path)["state"], "uploading")
        self.assertEqual(self.get(path + "/upload")["received"], [0, 1])
        self.assertFalse((folder / "audio.caf").exists())
        self.assertEqual(self.finish(path, b"ab", 2).status, 200)

    def test_many_chunks_simulate_long_recording(self):
        with mock.patch.object(meetings, "CHUNK_SIZE", 32):
            path, folder = self.create()
            parts = [index.to_bytes(32, "little") for index in range(256)]
            for index in reversed(range(len(parts))):
                response = self.chunk(path, index, parts[index])
                self.assertEqual(response.status, 200, response.body)
            self.assertEqual(self.get(path + "/upload"), {"received": list(range(256)), "chunk_size": 32})
            expected = b"".join(parts)
            response = self.finish(path, expected, len(parts))
            self.assertEqual(response.status, 200, response.body)
            self.assertEqual((folder / "audio.caf").read_bytes(), expected)

    def test_sidecar_validation_and_tailnet_bearer(self):
        self.assert_error(self.api(MEETINGS, bearer=False), 401, "unpaired")
        for sidecar, status, code in (([], 400, "bad_request"), ({"gaps": "x" * 65_536}, 413, "too_large")):
            with self.subTest(status=status):
                response = self.api(MEETINGS, "POST", {
                    "mode": "inperson", "started": "2026-01-01T12:00:00Z", "device": "example",
                    "ext": "wav", "sidecar": sidecar,
                })
                self.assert_error(response, status, code)
        self.assertEqual(self.get(MEETINGS), {"meetings": []})
        with mock.patch.object(web, "LOCAL", True):
            host = f"127.0.0.1:{web.PORT}"
            self.assertEqual(self.get(MEETINGS, login=None, host=host), {"meetings": []})
            self.assert_error(self.api(MEETINGS, login=None, host=host, bearer=False), 401, "unpaired")

    def test_lists_worker_states_and_deletes_two_meetings_successively(self):
        first, folder = self.create()
        second, _ = self.create()
        self.assertEqual(self.finish(first, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        meetings.set_state(folder.name, "failed", error="Example error", processed_with={"engine": "example"})
        row = self.get(first)
        self.assertEqual((row["state"], row["error"], row["processed_with"]),
                         ("failed", "Example error", {"engine": "example"}))
        self.assertEqual([m["id"] for m in self.get(MEETINGS)["meetings"]], [second.split("/")[-1], folder.name])
        response = self.api(first, "DELETE")
        self.assertEqual(json.loads(response.body), {"id": folder.name, "deleted": True,
                                                          "notes_recalled": 0, "log_rows_blanked": 0, "proposals_dropped": 0})
        self.assertFalse(folder.exists())
        self.assert_error(self.api(first), 404, "not_found")
        self.assertEqual(self.api(second, "DELETE").status, 200)
        self.assertEqual(self.get(MEETINGS), {"meetings": []})

    def test_sidebar_counts_meetings_in_transcription_and_ready_ones_no_account_holds(self):
        # The sidebar's Meetings marks come with the chat list: a spinner while a meeting waits for or is in
        # transcription, a count of ready meetings to file or name. These transcripts have no voices to name.
        self.assertEqual(self.get("/app/v1/instances")["meetings"],
                         {"processing": 0, "unfiled": 0, "waiting": 0})
        self.create()                                                     # still uploading
        ids = []
        for _ in range(5):
            path, folder = self.create()
            self.assertEqual(self.finish(path, b"", 0).status, 200)       # queued
            ids.append(folder.name)
        queued, processing, unfiled, filed, failed = ids
        for meeting_id in (processing, unfiled, filed, failed):
            meetings.set_state(meeting_id, "processing")
        for meeting_id in (unfiled, filed):
            meetings.set_state(meeting_id, "ready")
        meetings.set_state(failed, "failed", error="Example error")
        with meetings._locked(filed) as (folder, metadata):
            meetings._save(folder, {**metadata, "account": "example"})
        self.assertEqual(meetings.counts(), {"processing": 2, "unfiled": 1, "waiting": 1})
        self.assertEqual(self.get("/app/v1/instances")["meetings"],
                         {"processing": 2, "unfiled": 1, "waiting": 1})
        (self.sup / "meetings" / queued / "meeting.json").write_text("{")  # a torn read is skipped, never a 500
        self.assertEqual(meetings.counts(), {"processing": 1, "unfiled": 1, "waiting": 1})
        (self.sup / "meetings" / processing / "meeting.json").write_text("null")  # valid JSON, not a meeting
        (self.sup / "meetings" / unfiled / "meeting.json").unlink()
        (self.sup / "meetings" / unfiled / "meeting.json").mkdir()        # unreadable
        self.assertEqual(meetings.counts(), {"processing": 0, "unfiled": 0, "waiting": 0})
        self.assertEqual(self.get("/app/v1/instances")["meetings"],
                         {"processing": 0, "unfiled": 0, "waiting": 0})

    def assert_waiting_meetings(self, ids):
        rows = [r for r in self.get("/app/v1/waiting")["items"] if r["kind"] == "meeting"]
        self.assertEqual([r["id"] for r in rows], ids)
        self.assertEqual(meetings.counts()["waiting"], len(ids))
        self.assertEqual(self.get("/app/v1/instances")["meetings"]["waiting"], len(ids))

    def test_names_left_and_naming_change_waiting_badge_and_list(self):
        path, folder = self.create(account="example")
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        transcript = {"meeting": folder.name, "segments": [], "gaps": [], "processed_with": {"engine": "example"},
                      "speakers": {"S1": {"channel": 1, "seconds": 3}}}
        meetings.complete_processing(folder.name, transcript, "")
        row = self.get(path)
        self.assertNotIn("names_left", row)
        self.assertIsNotNone(datetime.fromisoformat(row["ready_at"]).utcoffset())
        self.assert_waiting_meetings([folder.name])
        with mock.patch.object(meetings.json, "loads", wraps=json.loads) as parse, \
             mock.patch.object(meetings, "_locked", side_effect=AssertionError("poll must not lock")):
            self.assertEqual(meetings.counts()["waiting"], 1)
            self.assertEqual(len(meetings.waiting_meetings()), 1)
            parse.assert_not_called()
        for leave, ids in ((True, []), (False, [folder.name]), (True, [])):
            apns.refresh_widgets.reset_mock()
            row = self.get(path, method="POST", data={"leave_unnamed": leave})
            if leave:
                self.assertIs(row["names_left"], True)
            else:
                self.assertNotIn("names_left", row)
            self.assertEqual(row["unnamed_speakers"], 1)
            self.assert_waiting_meetings(ids)
            apns.refresh_widgets.assert_called_once_with()

        self.get(path + "/reprocess", method="POST")
        self.assert_waiting_meetings([])
        meetings.set_state(folder.name, "processing")
        meetings.complete_processing(folder.name, transcript, "")
        self.assertNotIn("names_left", self.get(path))
        self.assert_waiting_meetings([folder.name])
        speakers._save_vectors(folder / "speakers.npz", {"S1": (1, 0)})
        apns.refresh_widgets.reset_mock()
        self.get(path + "/speakers", method="POST", data={"label": "S1", "name": "Example"})
        self.assert_waiting_meetings([])
        apns.refresh_widgets.assert_called_once_with()
        self.assert_error(self.api(path, "POST", {"leave_unnamed": True}), 409, "refused")

        apns.refresh_widgets.reset_mock()
        self.get(path, method="POST", data={"account": None})
        self.assert_waiting_meetings([folder.name])
        apns.refresh_widgets.assert_called_once_with()
        apns.refresh_widgets.reset_mock()
        with mock.patch("supervisor.google.account", return_value={"alias": "example"}):
            self.get(path, method="POST", data={"account": "example"})
        self.assert_waiting_meetings([])
        apns.refresh_widgets.assert_called_once_with()

        self.get(path + "/reprocess", method="POST")
        meetings.set_state(folder.name, "processing")
        transcript["speakers"]["S2"] = {"name": "Example", "channel": 1, "seconds": 3}
        meetings.complete_processing(folder.name, transcript, "")
        self.assert_waiting_meetings([folder.name])
        apns.refresh_widgets.reset_mock()
        self.get(path + "/speakers", method="POST", data={"label": "S1", "merge_into": "S2"})
        self.assert_waiting_meetings([])
        apns.refresh_widgets.assert_called_once_with()

    def test_leave_unnamed_validates_body_and_ready_state(self):
        path, _ = self.create()
        for body in ({"leave_unnamed": 1}, {"leave_unnamed": "true"}, {"leave_unnamed": None},
                     {"leave_unnamed": True, "title": "Example"},
                     {"leave_unnamed": False, "dismiss_account_suggestion": True}):
            with self.subTest(body=body):
                self.assert_error(self.api(path, "POST", body), 400, "bad_request")
        self.assert_error(self.api(path, "POST", {"leave_unnamed": True}), 409, "refused")
        self.assertNotIn("names_left", self.get(path))

    def test_unnamed_speakers_uses_the_saved_transcript_and_reuses_the_count_until_it_changes(self):
        path, folder = self.create()
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        transcript = {"meeting": folder.name, "segments": [], "processed_with": {"engine": "example"},
                      "speakers": {"S1": {"name": ""}, "S2": {"name": "Example"}, "S3": {}}}
        meetings.complete_processing(folder.name, transcript, "")
        metadata = meetings.get(folder.name)
        with mock.patch.object(meetings.json, "loads", wraps=json.loads) as parse:
            self.assertEqual(meetings.unnamed_speakers(metadata), 2)
            self.assertEqual(meetings.unnamed_speakers(metadata), 2)
            self.assertEqual(parse.call_count, 1)
        self.assertEqual(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"], 2)
        self.assertEqual(self.get(path)["unnamed_speakers"], 2)

        # Name S1 and shorten S2's name so the rewrite changes the mtime but keeps the size.
        saved = folder / "transcript.json"
        before = saved.stat()
        transcript["speakers"]["S1"]["name"] = "Voice"
        transcript["speakers"]["S2"]["name"] = "Ex"
        meetings._write_transcript(folder, transcript, "")
        os.utime(saved, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        self.assertEqual(saved.stat().st_size, before.st_size)
        self.assertEqual(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"], 1)
        self.assertEqual(self.get(path)["unnamed_speakers"], 1)
        self.assertEqual(self.api(path, "DELETE").status, 200)
        self.assertNotIn(folder.name, meetings._UNNAMED_CACHE)

    def test_unnamed_speakers_is_null_when_the_list_cannot_count_a_published_transcript(self):
        path, folder = self.create()
        saved = folder / "transcript.json"
        saved.write_text('{"speakers":{}}')
        self.assertIsNone(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"])
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        meetings.set_state(folder.name, "ready")
        saved.unlink()
        self.assertIsNone(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"])
        self.assertIsNone(self.get(path)["unnamed_speakers"])
        saved.mkdir()
        self.assertIsNone(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"])
        saved.rmdir()
        for data in ("{", "null", "{}", '{"speakers":[]}', '{"speakers":{"S1":null}}'):
            with self.subTest(data=data):
                with meetings._atomic_output(saved) as out:
                    out.write(data.encode())
                self.assertIsNone(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"])
        with meetings._atomic_output(saved) as out:
            out.write(b'{"speakers":{}}')
        self.assertEqual(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"], 0)
        stat = type(saved).stat

        def stat_without_transcript(path, *args, **kwargs):
            if path == saved:
                raise PermissionError
            return stat(path, *args, **kwargs)

        with mock.patch.object(type(saved), "stat", stat_without_transcript):
            self.assertIsNone(self.get(MEETINGS)["meetings"][0]["unnamed_speakers"])

    def test_progress_is_accepted_only_while_processing_and_served_by_the_app_api(self):
        path, folder = self.create()
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        progress = {"stage": "transcribing", "fraction": 0.5, "eta_seconds": 30}
        meetings.set_progress(folder.name, progress)
        self.assertNotIn("progress", self.get(path))

        meetings.set_state(folder.name, "processing")
        meetings.set_progress(folder.name, progress)
        saved = self.get(path)["progress"]
        self.assertIsNotNone(datetime.fromisoformat(saved["updated"]).utcoffset())
        self.assertEqual(saved, {**progress, "updated": saved["updated"]})
        self.assertEqual(self.get(MEETINGS)["meetings"][0]["progress"], saved)
        self.assertEqual(json.loads((folder / "meeting.json").read_bytes())["progress"], saved)

        meetings.set_state(folder.name, "processing")
        self.assertNotIn("progress", self.get(path))
        meetings.set_progress(folder.name, progress)
        meetings.set_state(folder.name, "failed")
        self.assertNotIn("progress", self.get(path))
        self.assertNotIn("progress", meetings.reprocess(folder.name))

    def test_recovery_clears_progress_when_requeued_or_failed(self):
        path, folder = self.create()
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        for expected_state in ("queued", "failed"):
            meetings.set_state(folder.name, "processing")
            meetings.set_progress(folder.name, {"stage": "speakers", "fraction": 0.1, "eta_seconds": None})
            meetings.recover_processing(folder.name)
            row = self.get(path)
            self.assertEqual(row["state"], expected_state)
            self.assertNotIn("progress", row)

    def test_markdown_export_contains_the_full_saved_transcript(self):
        path, folder = self.create(title="Planning", mode="inperson", account="example",
                                   started="2026-12-02T10:29:00", ended="2026-12-02T11:34:00")
        export = path + "/transcript.md"
        self.assert_error(self.api(export), 404, "not_found")
        self.assertFalse(self.get(MEETINGS)["meetings"][0]["has_transcript"])
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        segments = [
            {"start": 0, "end": 7, "speaker": "S2", "text": "# Buongiorno\nAda"},
            {"start": 8, "end": 9, "speaker": "S1", "text": "1. Next"},
            {"start": 9, "end": 10, "speaker": "S1", "text": "* Still here"},
        ] + [{"start": 660, "end": 661, "speaker": "S2", "text": "Later"}] * 197 + [
            {"start": 662, "end": 663, "speaker": "S1", "text": "Last segment"},
        ]
        transcript = {
            "meeting": folder.name, "segments": segments, "speakers": {"S1": {}, "S2": {"name": "Ada"}},
            "gaps": [{"start": 600, "end": 660, "reason": "audio stalled"}],
            "processed_with": {"engine": "example"},
        }
        meetings.complete_processing(folder.name, transcript, "Stored transcript")
        self.assertTrue(self.get(MEETINGS)["meetings"][0]["has_transcript"])
        self.assertEqual(len(self.get(path)["transcript"]["segments"]), 200)

        response = self.api(export)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.headers["Content-Type"], "text/markdown; charset=utf-8")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        expected = [
            "# Planning", "2 Dec 2026, 10:29–11:34 · 1 h 05 m · In person · example",
            "**Speakers:** Ada, Speaker S1", r"**00:00:00 Ada:** \# Buongiorno Ada",
            r"**00:00:08 Speaker S1:** 1\. Next", r"**00:00:09 Speaker S1:** \* Still here",
            "_[gap 00:10:00–00:11:00: audio stalled]_",
        ] + ["**00:11:00 Ada:** Later"] * 197 + ["**00:11:02 Speaker S1:** Last segment"]
        self.assertEqual(response.body.decode("utf-8"), "\n\n".join(expected) + "\n")
        self.assertEqual((folder / "transcript.md").read_text(), "Stored transcript")

        meetings.set_state(folder.name, "queued")
        self.assertEqual(self.api(export).body, response.body)
        (folder / "transcript.json").unlink()
        self.assert_error(self.api(export), 404, "not_found")

    def test_markdown_export_escapes_literal_title_names_and_speech(self):
        path, folder = self.create(title=r"Planning *Q4* _draft_ `docs` [notes] <review> \ #")
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        transcript = {
            "meeting": folder.name,
            "segments": [{"start": 0, "end": 7, "speaker": "S1",
                          "text": r"The value was *unset*. L'été, use _résumé_ `as is` [text] <tag> \ path."}],
            "speakers": {"S1": {"name": r"O'Neil, Léa *QA* _team_ `dev` [A] <B> \ C"}},
            "gaps": [], "processed_with": {"engine": "example"},
        }
        meetings.complete_processing(folder.name, transcript, "Stored transcript")

        response = self.api(path + "/transcript.md")
        self.assertEqual(response.status, 200, response.body)
        title, _, speakers, turn = response.body.decode("utf-8").rstrip("\n").split("\n\n")
        self.assertEqual(title, r"# Planning \*Q4\* \_draft\_ \`docs\` \[notes\] \<review\> \\ \#")
        name = r"O'Neil, Léa \*QA\* \_team\_ \`dev\` \[A\] \<B\> \\ C"
        self.assertEqual(speakers, f"**Speakers:** {name}")
        self.assertEqual(turn, f"**00:00:00 {name}:** "
                         r"The value was \*unset\*. L'été, use \_résumé\_ \`as is\` \[text\] \<tag\> \\ path.")

    def test_text_export_returns_the_published_transcript_as_plain_text(self):
        path, folder = self.create(title="Planning\n# Q4", mode="inperson", account="example",
                                   started="2026-12-02T10:29:00", ended="2026-12-02T11:34:00")
        export = path + "/transcript.txt"
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        unpublished = self.api(export)
        self.assert_error(unpublished, 404, "not_found")
        self.assertEqual(unpublished, self.api(path + "/transcript.md"))

        transcript = {
            "meeting": folder.name,
            "segments": [
                {"start": 660, "end": 661, "speaker": "S2", "text": "1. Next"},
                {"start": 5, "end": 9, "speaker": "S1", "text": "# Buongiorno\nLéa"},
            ],
            "speakers": {"S1": {"name": "Léa *QA* _team_"}, "S2": {}},
            "gaps": [{"start": 600, "end": 660, "reason": "audio stalled"}],
            "processed_with": {"engine": "example"},
        }
        meetings.complete_processing(folder.name, transcript, "Stored transcript")

        response = self.api(export)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.body.decode("utf-8"),
                         "Planning # Q4\n"
                         "2 Dec 2026, 10:29–11:34 · 1 h 05 m · In person · example\n\n"
                         "Speakers: Léa *QA* _team_, Speaker S2\n\n"
                         "[00:00:05] Léa *QA* _team_: # Buongiorno Léa\n"
                         "[gap 00:10:00–00:11:00: audio stalled]\n"
                         "[00:11:00] Speaker S2: 1. Next\n")

    def test_delete_audio_keeps_the_transcript_summary_and_metadata_and_is_idempotent(self):
        path, folder = self.create()
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        transcript = {"meeting": folder.name, "segments": [], "speakers": {}, "gaps": [],
                      "processed_with": {"engine": "example"}}
        meetings.complete_processing(folder.name, transcript, "Example transcript")
        (folder / "summary.md").write_text("Example summary")
        (folder / "upload").mkdir()
        (folder / "upload" / "0").write_bytes(b"leftover")
        before = meetings.get(folder.name)
        saved = {name: (folder / name).read_bytes() for name in ("transcript.json", "transcript.md", "summary.md")}

        row = meetings.delete_audio(folder.name)

        deleted = datetime.fromisoformat(row["audio_deleted"])
        self.assertIsNotNone(deleted.utcoffset())
        self.assertEqual(row, {**before, "audio_deleted": row["audio_deleted"]})
        self.assertEqual(json.loads((folder / "meeting.json").read_bytes()), row)
        self.assertFalse((folder / "audio.caf").exists())
        self.assertFalse((folder / "upload").exists())
        self.assertEqual({name: (folder / name).read_bytes() for name in saved}, saved)
        self.assertEqual(meetings.delete_audio(folder.name), row)
        self.assertEqual(meetings.list_meetings(), [row])
        self.assertEqual(meetings.detail(folder.name, 1)["transcript"],
                         {**transcript, "page": 1, "total_segments": 0})

    def test_delete_audio_refuses_uploading_queued_and_processing_meetings(self):
        path, folder = self.create()
        self.assert_error(self.api(path + "/audio", "DELETE"), 409, "refused")
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        self.assert_error(self.api(path + "/audio", "DELETE"), 409, "refused")
        meetings.set_state(folder.name, "processing")
        self.assert_error(self.api(path + "/audio", "DELETE"), 409, "refused")
        self.assertTrue((folder / "audio.caf").is_file())
        self.assertNotIn("audio_deleted", self.get(path))

    def test_delete_audio_route_returns_stamped_metadata_and_refuses_an_unknown_id(self):
        path, folder = self.create()
        self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.set_state(folder.name, "processing")
        meetings.set_state(folder.name, "failed", error="Example error")
        status, body = self.handler("DELETE", path + "/audio", 0, io.BytesIO())
        self.assertEqual(status, 200, body)
        deleted = datetime.fromisoformat(meetings.get(folder.name)["audio_deleted"])
        row = json.loads(body)
        self.assertEqual(row["audio_deleted"], deleted.isoformat(timespec="seconds"))
        self.assertEqual(row, self.get(path))
        self.assertEqual(self.get(path + "/audio", method="DELETE"), row)
        self.assert_error(self.api(MEETINGS + "/m-20260101-1200-abcd/audio", "DELETE"), 404, "not_found")

    def test_deleted_audio_blocks_reprocessing_and_automatic_requeue(self):
        from supervisor import listen_setup

        path, folder = self.create()
        with mock.patch.object(listen_setup, "missing", return_value=listen_setup.NOT_SET_UP):
            self.assertEqual(self.finish(path, b"", 0).status, 200)
        meetings.delete_audio(folder.name)

        self.assertEqual(meetings.requeue_waiting(), [])
        self.assert_error(self.api(path + "/reprocess", "POST"), 409, "refused",
                          "This meeting's audio was deleted, so it cannot be processed again.")
        self.assertEqual(self.get(path)["state"], "failed")

    def test_a_meetings_own_vocabulary_is_saved_and_checked(self):
        # Review 2026-11-27: names and jargon of one meeting ("Foresight", a client's name) had nowhere to go but the
        # global SHAFT_LISTEN_VOCABULARY. The app sets them per meeting and reprocesses.
        path, folder = self.create()
        self.assertEqual(self.get(path, method="POST", data={"vocabulary": "Foresight, BPER"})["vocabulary"],
                         "Foresight, BPER")
        self.assert_error(self.api(path, "POST", {"vocabulary": "a\nb"}), 400, "bad_request")
        self.assert_error(self.api(path, "POST", {"vocabulary": "x" * 501}), 400, "bad_request")
        self.assert_error(self.api(path, "POST", {"vocabulary": "trailing\n"}), 400, "bad_request")
        self.assertEqual(self.get(path, method="POST", data={"others": 1})["others"], 1)
        self.assert_error(self.api(path, "POST", {"others": 0}), 400, "bad_request")

    def test_cli_import_list_show_delete_audio_and_delete(self):
        from supervisor.__main__ import main

        def cli(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["meetings", *args, "--json"]), 0)
            return json.loads(out.getvalue())

        source = self.sup / "example.wav"
        body = b"example audio"
        source.write_bytes(body)
        row = cli("import", str(source), "--title", "Example", "--mode", "online")
        self.assertEqual((row["title"], row["mode"], row["state"], row["account"]), ("Example", "online", "queued", None))
        self.assertEqual(row["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(cli("list"), {"meetings": [row]})
        self.assertEqual(cli("show", row["id"]), row)
        source.unlink()
        folder = self.sup / "meetings" / row["id"]
        self.assertEqual((folder / "audio.wav").read_bytes(), body)
        meetings.set_state(row["id"], "processing")
        meetings.set_state(row["id"], "failed", error="Example error")
        self.assertIn("audio_deleted", cli("delete-audio", row["id"]))
        self.assertFalse((folder / "audio.wav").exists())
        self.assertEqual(cli("delete", row["id"]), {"id": row["id"], "deleted": True,
                                                       "notes_recalled": 0, "log_rows_blanked": 0, "proposals_dropped": 0})
        self.assertFalse(folder.exists())

    def handler(self, method, path, length, stream):
        handler = object.__new__(web.Handler)
        handler.headers = Message()
        for key, value in {
            "Host": HOST, "Tailscale-User-Login": ME, "Authorization": f"Bearer {self.device}.{self.secret}",
            "Content-Length": str(length), **CHUNK_HEADERS,
        }.items():
            handler.headers[key] = value
        handler.path = path
        handler.rfile = stream
        handler.wfile = io.BytesIO()
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler.close_connection = False
        getattr(handler, f"do_{method}")()
        return handler.send_response.call_args.args[0], handler.wfile.getvalue()

    @contextlib.contextmanager
    def paused_chunk(self, path):
        reading, resume = Event(), Event()

        def read(_):
            reading.set()
            if not resume.wait(timeout=5):
                raise TimeoutError("The test did not release the chunk body.")
            return b"audio"

        with ThreadPoolExecutor(max_workers=2) as requests:
            upload = requests.submit(self.handler, "PUT", path + "/chunk/0", 5, mock.Mock(read=read))
            try:
                self.assertTrue(reading.wait(timeout=2), "The chunk body was never read.")
                yield requests, upload
            finally:
                resume.set()

    def test_slow_chunk_leaves_meeting_requests_responsive(self):
        """2026-12-10: a slow iPhone upload held the meeting lock and timed out the Meetings list."""
        path, folder = self.create()
        with self.paused_chunk(path) as (requests, upload):
            listed = requests.submit(self.get, MEETINGS).result(timeout=2)
            self.assertEqual([row["id"] for row in listed["meetings"]], [folder.name])
            status = requests.submit(self.get, path + "/upload").result(timeout=2)
            self.assertEqual(status, {"received": [], "chunk_size": 2_097_152})
            created = requests.submit(self.create, client_id="8f5ab4c1-f51f-4f5e-bac7-5a732202c2b0")
            _, new_folder = created.result(timeout=2)
            self.assertNotEqual(new_folder, folder)
        self.assertEqual(upload.result(), (200, b'{"received": [0]}'))
        self.assertEqual(self.get(path + "/upload")["received"], [0])
        self.assertEqual((folder / "upload" / "0").read_bytes(), b"audio")

    def test_concurrent_puts_of_the_same_chunk_keep_the_last_complete_body(self):
        path, folder = self.create()
        with self.paused_chunk(path) as (requests, upload):
            other = requests.submit(self.chunk, path, 0, b"other audio").result(timeout=2)
            self.assertEqual(other.status, 200, other.body)
            self.assertEqual((folder / "upload" / "0").read_bytes(), b"other audio")
        self.assertEqual(upload.result(), (200, b'{"received": [0]}'))
        self.assertEqual((folder / "upload" / "0").read_bytes(), b"audio")
        self.assertEqual(list((folder / "upload").iterdir()), [folder / "upload" / "0"])

    def test_delete_while_streaming_refuses_chunk_and_removes_temp(self):
        path, _ = self.create()
        with self.paused_chunk(path) as (requests, upload):
            deleted = requests.submit(self.api, path, "DELETE").result(timeout=2)
            self.assertEqual(deleted.status, 200, deleted.body)
        status, body = upload.result()
        self.assertEqual(status, 404, body)
        self.assertEqual(json.loads(body)["error"]["code"], "not_found")
        self.assertEqual(list((self.sup / "meetings").iterdir()), [])

    def test_finish_while_streaming_refuses_chunk_and_removes_temp(self):
        path, folder = self.create()
        self.assertEqual(self.chunk(path, 0, b"original").status, 200)
        with self.paused_chunk(path) as (requests, upload):
            finished = requests.submit(self.finish, path, b"original", 1).result(timeout=2)
            self.assertEqual(finished.status, 200, finished.body)
        status, body = upload.result()
        self.assertEqual(status, 409, body)
        self.assertEqual(json.loads(body)["error"]["code"], "refused")
        self.assertEqual((folder / "audio.caf").read_bytes(), b"original")
        self.assertFalse((folder / "upload").exists())
        self.assertEqual(list(folder.rglob(".tmp-*")), [])

    def test_chunk_body_limits_and_legacy_eight_mib_upload(self):
        path, folder = self.create()
        endpoint = f"{path}/chunk/0"
        unread = mock.Mock()
        for length in (2_097_153, 8_388_609, 8_454_144, 8_454_145):
            status, body = self.handler("PUT", endpoint, length, unread)
            self.assertEqual(status, 413, body)
            self.assertEqual(json.loads(body)["error"]["code"], "too_large")
            unread.read.assert_not_called()
        self.assertEqual(list((folder / "upload").iterdir()), [])

        with mock.patch.object(web, "respond", wraps=web.respond) as respond:
            self.handler("PUT", endpoint, 8_454_144, unread)
            respond.assert_called_once()
            respond.reset_mock()
            self.handler("PUT", endpoint, 8_454_145, unread)
            respond.assert_not_called()

        with mock.patch.object(meetings, "CHUNK_SIZE", 8_388_608):
            path, folder = self.create()
        endpoint = f"{path}/chunk/0"
        data = b"a" * 8_388_608
        stream = mock.Mock(wraps=io.BytesIO(data))
        self.assertEqual(self.handler("PUT", endpoint + "?retry=1", len(data), stream), (200, b'{"received": [0]}'))
        self.assertGreater(stream.read.call_count, 1)
        self.assertLess(max(c.args[0] for c in stream.read.call_args_list), len(data))
        self.assertEqual(self.handler("PUT", endpoint, 4, io.BytesIO(b"ab"))[0], 400)
        self.assertEqual(self.get(path + "/upload")["received"], [0])
        self.assertEqual((folder / "upload" / "0").read_bytes(), data)
        self.assertEqual([p.name for p in (folder / "upload").iterdir()], ["0"])

    def test_short_chunk_body_leaves_no_chunk_or_temp(self):
        path, folder = self.create()
        status, body = self.handler("PUT", path + "/chunk/0", 4, io.BytesIO(b"ab"))
        self.assertEqual(status, 400, body)
        self.assertEqual(self.get(path + "/upload")["received"], [])
        self.assertEqual(list((folder / "upload").iterdir()), [])

    def test_existing_body_limits(self):
        self.assertEqual(messages.ATTACH_MAX_TOTAL + 1_000_000, 53_428_800)
        cases = (
            ("POST", MEETINGS, 1_000_000),
            ("POST", MEETINGS + "/m-20260101-1200-abcd/chunk/0", 1_000_000),
            ("PUT", MEETINGS + "/m-20260101-1200-abcd/chunk/0/extra", 1_000_000),
            ("POST", "/app/v1/chat/example/send?retry=1", 53_428_800),
            ("POST", "/chat/example/send", 53_428_800),
        )
        for method, path, limit in cases:
            with self.subTest(method=method, path=path):
                with mock.patch.object(web, "respond", return_value=web.Response(200, b"")):
                    stream = mock.Mock()
                    self.assertEqual(self.handler(method, path, limit + 1, stream)[0], 413)
                    stream.read.assert_not_called()
                    self.assertEqual(self.handler(method, path, limit, stream)[0], 200)
                    stream.read.assert_called_once_with(limit)
