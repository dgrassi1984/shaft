"""Delete an instance through the paired Mac app API."""
import json
import shutil
from unittest import mock

from supervisor import actions, app_api, archive, core, web
from supervisor.tests.test_app_api import write_or_check_fixtures
from supervisor.tests.test_web_local import LocalTest

PATH = "/app/v1/instances/wisp/delete"
CONFIRM = {"confirm": "wisp"}
KILL = mock.call(["kill", "wisp", "--wait", "120"], timeout=150, who="app mac-app")
DELETE = mock.call(["delete", "wisp", "--yes"], timeout=300, who="app mac-app")


class DeleteInstanceTest(LocalTest):
    def setUp(self):
        names = web._names
        super().setUp()
        web._names.side_effect = names  # Use the actual inventory over the fixture's temporary worktrees.
        run = mock.patch.object(actions, "run_now")
        self.run_now = run.start()
        self.addCleanup(run.stop)

    def test_tailnet_device_cannot_delete(self):
        err = self.error(self.api(PATH, "POST", data=CONFIRM), 403, "local_only")
        self.assertEqual(err["message"], "Do this on the Mac that runs SHAFT.")
        self.run_now.assert_not_called()

    def test_body_must_contain_only_the_exact_name(self):
        for data in ({}, {"confirm": "elsewhere"}, {"confirm": "wisp "}, {"confirm": 1},
                     {**CONFIRM, "extra": True}):
            with self.subTest(data=data):
                err = self.error(self.local_api(PATH, "POST", data=data), 400, "bad_request")
                self.assertEqual(err["message"], "Type the instance's name to delete it.")
        for data in ([], None):                     # not a JSON object: _body says so
            with self.subTest(data=data):
                self.error(self.local_api(PATH, "POST", data=data), 400, "bad_request")
        response = self.local_api(PATH, "POST", body=b"{", headers={"content-type": "application/json"})
        self.error(response, 400, "bad_request")
        self.run_now.assert_not_called()

    def test_unknown_instance_is_404_and_move_still_works(self):
        self.error(self.local_api("/app/v1/instances/missing/delete", "POST", data={"confirm": "missing"}),
                   404, "not_found")
        moved = self.get("/app/v1/instances/move", method="POST", data={"name": "wisp", "after": None})
        self.assertEqual(moved["ids"], ["wisp"])
        self.run_now.assert_not_called()

    def test_kill_refusal_stops_before_delete(self):
        self.run_now.return_value = (False, "wisp is still settling")
        err = self.error(self.local_api(PATH, "POST", data=CONFIRM), 409, "refused")
        self.assertEqual(err["message"], "wisp is still settling")
        self.assertEqual(self.run_now.call_args_list, [KILL])

    def test_delete_refusal_uses_the_command_message(self):
        self.run_now.side_effect = [(True, "killed wisp"), (False, "not deleted: wisp is busy")]
        err = self.error(self.local_api(PATH, "POST", data=CONFIRM), 409, "refused")
        self.assertEqual(err["message"], "not deleted: wisp is busy")
        self.assertEqual(self.run_now.call_args_list, [KILL, DELETE])

    def test_what_the_document_archive_lacks_is_told_before_anything_stops(self):
        left = [{"path": "a.md", "why": "is not in the archive", "sha": "1"}]
        self.run_now.side_effect = [(True, "killed wisp"), (True, "archive: x (RESTORE.md inside)")]
        with mock.patch.object(archive, "unsaved", return_value=left):
            err = self.error(self.local_api(PATH, "POST", data=CONFIRM), 409, "unsaved_documents")
            self.assertEqual(err["documents"], [{"path": "a.md", "why": "is not in the archive"}])
            self.assertIn("update it, then try again", err["message"])
            self.error(self.local_api(PATH, "POST", data={**CONFIRM, "unsaved": "another"}), 409, "unsaved_documents")
            self.run_now.assert_not_called()
            done = self.local_api(PATH, "POST", data={**CONFIRM, "unsaved": err["token"]})
        self.assertEqual(done.status, 200)
        self.assertEqual(self.run_now.call_args_list[1].args[0], ["delete", "wisp", "--yes", "--unsaved", err["token"]])

    def test_a_refused_delete_lifts_only_the_pause_of_its_own_kill(self):
        for before in (False, True):
            self.run_now.side_effect = [(True, "killed wisp"), (False, "not deleted: wisp is busy")]
            with mock.patch.object(core, "paused_alone", return_value=before), mock.patch.object(core, "set_paused") as lift:
                self.error(self.local_api(PATH, "POST", data=CONFIRM), 409, "refused")
            self.assertEqual(lift.called, not before)

    def test_success_reports_the_archive_and_the_instance_disappears(self):
        archive = "archive: .supervisor/deleted/wisp-20261204-120000.tar.gz (RESTORE.md inside)"

        def run(args, *, timeout, who):
            if args[0] == "kill":
                return True, "killed wisp"
            shutil.rmtree(self.inst / "wisp")
            return True, archive

        self.run_now.side_effect = run
        before = self.get("/app/v1/instances")
        self.assertEqual([row["name"] for row in before["instances"]], ["wisp"])
        response = self.local_api(PATH, "POST", data=CONFIRM)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body),
                         {"deleted": "wisp", "archive": ".supervisor/deleted/wisp-20261204-120000.tar.gz"})
        write_or_check_fixtures(self, {"instance-delete": json.loads(response.body)})   # SHAFTKit decodes it
        self.assertEqual(self.run_now.call_args_list, [KILL, DELETE])
        app_api.log.assert_any_call("app mac-app: operator deleted wisp")
        after = self.get("/app/v1/instances")
        self.assertEqual((after["instances"], after["paused"]), ([], []))

    def test_success_without_an_archive_line_returns_null(self):
        self.run_now.side_effect = [(True, "killed wisp"), (True, "deleted wisp")]
        response = self.local_api(PATH, "POST", data=CONFIRM)
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(json.loads(response.body), {"deleted": "wisp", "archive": None})


class SetupModelsTest(LocalTest):
    def test_models_for_a_new_instance_suggest_the_first_instances_model(self):
        from supervisor import core
        answer = self.get("/app/v1/setup/models")
        self.assertEqual(set(answer), {"value", "choices", "backend", "backends"})
        self.assertIsNone(core.instance_config("wisp").get("LLM_MODEL"))     # none set: the first choice
        self.assertEqual(answer["value"], answer["choices"][0]["model"])
        offered = answer["choices"][1]
        with mock.patch.object(core, "instance_config", return_value={"LLM_MODEL": offered["model"]}):
            set_one = self.get("/app/v1/setup/models")
        self.assertEqual(set_one["value"], offered["model"])
        self.assertEqual(set_one["backend"], offered["backend"])
        self.assertEqual(set_one["choices"], answer["choices"])
        self.assertIn(answer["value"], [c["model"] for c in answer["choices"]])
        self.assertTrue(all({"model", "label", "backend", "name"} <= set(c) for c in answer["choices"]))
        self.assertEqual({b["id"] for b in answer["backends"]}, {c["backend"] for c in answer["choices"]})
        self.assertEqual(answer["backend"], next(c["backend"] for c in answer["choices"] if c["model"] == answer["value"]))

    def test_retired_model_uses_the_first_choice_without_adding_the_retired_model(self):
        from supervisor import core
        answer = self.get("/app/v1/setup/models")
        with mock.patch.object(core, "instance_config", return_value={"LLM_MODEL": "claude-retired"}):
            set_one = self.get("/app/v1/setup/models")
        self.assertEqual(set_one["value"], answer["choices"][0]["model"])
        self.assertEqual(set_one["choices"], answer["choices"])
