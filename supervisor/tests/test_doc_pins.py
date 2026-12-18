"""Documents pinned to the sidebar beside the artifacts (operator, 2026-12-14: "anche i documenti normali dovrebbero
essere pinnabili come gli artefatti"): one list for every device, through the app API and the web UI. A pin is not a
favorite (★, doc_favorites): the star marks a document in its instance's Documents, the pin puts it in the sidebar."""
from __future__ import annotations

import json

from supervisor import artifacts, doc_favorites, docs, order
from supervisor.tests import test_app_api


class DocPinsTest(test_app_api.AppTest):
    def setUp(self):
        super().setUp()
        self.addCleanup(artifacts._cache.clear)
        board = self.inst / "wisp" / "notes" / "artifacts" / "board"
        board.mkdir(parents=True)
        (board / "index.html").write_text("<!doctype html><title>Board</title>")
        for path in ("plan.md", "reports/october.md"):
            p = self.inst / "wisp" / "notes" / "docs" / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(f"# {path}\n")
        self.cookie = self.paired()

    def pin(self, path="plan.md", pinned=True, name="wisp"):
        return self.api(f"/app/v1/docs/{name}/pin", "POST", {"path": path, "pinned": pinned})

    def web_post(self, url: str, body: bytes):
        return self.req(url, "POST", cookie=self.cookie, body=body,
                        headers={"sec-fetch-site": "same-origin", "x-csrf-token": self.csrf(self.cookie),
                                 "content-type": "application/x-www-form-urlencoded"})

    def test_a_document_pinned_on_one_device_is_in_every_sidebar_beside_the_artifacts_the_last_pinned_first(self):
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"], [])
        before = self.api("/app/v1/instances").headers["ETag"]
        r = self.pin("reports/october.md")
        self.assertEqual(r.status, 200, r.body)
        october = {"kind": "document", "instance": "wisp", "path": "reports/october.md", "title": "october.md",
                   "version": docs.sha(b"# reports/october.md\n"), "changed": False}
        self.assertEqual(json.loads(r.body), {"pins": [], "sidebar_pins": [october]})
        self.assertNotEqual(self.api("/app/v1/instances", headers={"if-none-match": before}).status, 304)
        self.assertEqual(self.api("/app/v1/artifacts/wisp/pin", "POST", {"slug": "board"}).status, 200)
        self.assertEqual(self.pin("plan.md").status, 200)
        listed = self.get("/app/v1/instances")
        self.assertEqual([p.get("path") or p["slug"] for p in listed["sidebar_pins"]],
                         ["plan.md", "board", "reports/october.md"])
        self.assertEqual(listed["sidebar_pins"][1]["kind"], "artifact")
        # apps before document pins read `pins`: the artifacts alone, as they were
        self.assertEqual([p["slug"] for p in listed["pins"]], ["board"])
        self.assertEqual(set(listed["pins"][0]), {"instance", "slug", "title", "version"})
        # a document pin is no artifact pin: the artifacts list and their pinned marks are untouched
        self.assertEqual(order.pinned("wisp"), {"board"})
        self.assertEqual([a["slug"] for a in self.get("/app/v1/artifacts/wisp")["artifacts"]], ["board"])
        self.assertEqual({d["path"]: d["pinned"] for d in self.get("/app/v1/docs/wisp")["docs"]},
                         {"plan.md": True, "reports/october.md": True})
        # nor a favorite: the star stays off
        self.assertEqual(doc_favorites.favorites("wisp"), [])
        # again is idempotent and keeps its place; unpinning leaves the others
        self.assertEqual([p.get("path") or p["slug"] for p in json.loads(self.pin("reports/october.md").body)
                          ["sidebar_pins"]], ["plan.md", "board", "reports/october.md"])
        self.assertEqual(self.pin("plan.md", False).status, 200)
        self.assertEqual(self.pin("plan.md", False).status, 200)
        self.assertEqual(json.loads((self.sup / "web" / "artifact-pins.json").read_text())["ids"],
                         ["wisp/board", "wisp/doc:reports/october.md"])

    def test_a_path_is_never_stripped_twice_so_unpin_reaches_the_document_pinned(self):
        """Review 2026-12-14: a document at notes/docs/notes/docs/plan.md is listed as "notes/docs/plan.md"; its pin
        stripped "notes/docs/" again and named the root plan.md, so the rail's Unpin left it pinned."""
        nested = self.inst / "wisp" / "notes" / "docs" / "notes" / "docs" / "plan.md"
        nested.parent.mkdir(parents=True)
        nested.write_text("# nested\n")
        self.assertIn("notes/docs/plan.md", [d["path"] for d in self.get("/app/v1/docs/wisp")["docs"]])
        self.assertEqual(self.pin("notes/docs/plan.md").status, 200)
        self.assertEqual(order.pinned_docs("wisp"), {"notes/docs/plan.md"})
        self.assertEqual(self.web_post("/docs/wisp/pin", b"path=notes%2Fdocs%2Fplan.md&pinned=0").status, 200)
        self.assertEqual(order.pinned_docs("wisp"), set())

    def test_an_unreadable_pinned_document_never_takes_the_sidebar_down(self):
        self.assertEqual(self.pin("reports/october.md").status, 200)
        self.assertEqual(self.pin("plan.md").status, 200)
        reports = self.inst / "wisp" / "notes" / "docs" / "reports"
        reports.chmod(0)
        self.addCleanup(reports.chmod, 0o755)
        listed = self.get("/app/v1/instances")["sidebar_pins"]
        self.assertEqual([p["path"] for p in listed], ["plan.md"])
        self.assertEqual(self.req("/fragment/rail", cookie=self.cookie).status, 200)

    def test_a_pin_needs_a_real_document_and_a_boolean(self):
        self.assertEqual(self.pin("nope.md").status, 404)
        self.assertEqual(self.pin("../x.md").status, 409)
        self.assertEqual(self.pin("notes.txt").status, 409)
        self.assertEqual(self.pin("plan.md", "yes").status, 400)
        self.assertEqual(self.api("/app/v1/docs/wisp/pin", "POST", {}).status, 400)
        self.assertEqual(self.api("/app/v1/docs/wisp/pin", "POST", {"path": "plan.md"}, bearer=False).status, 401)
        self.assertEqual(self.pin("nope.md", False).status, 200)     # unpinning what is not pinned changes nothing
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"], [])

    def test_a_document_the_operator_deletes_is_unpinned_one_gone_otherwise_is_hidden_until_it_comes_back(self):
        self.assertEqual(self.pin("plan.md").status, 200)
        self.assertEqual(self.pin("reports/october.md").status, 200)
        sha = next(d["sha"] for d in self.get("/app/v1/docs/wisp")["docs"] if d["path"] == "plan.md")
        r = self.api("/app/v1/docs/wisp/delete", "POST", {"path": "plan.md", "sha": sha})
        self.assertEqual(r.status, 200, r.body)
        self.assertEqual(order.pinned_docs("wisp"), {"reports/october.md"})
        october = self.inst / "wisp" / "notes" / "docs" / "reports" / "october.md"
        october.unlink()                                            # the instance moved it away
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"], [])
        self.assertEqual(order.pinned_docs("wisp"), {"reports/october.md"})
        october.write_text("# October again\n")
        self.assertEqual([p["path"] for p in self.get("/app/v1/instances")["sidebar_pins"]], ["reports/october.md"])
        (self.sup / "paused-wisp").write_text("")                    # paused on its own: its pins leave the sidebar
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"], [])

    def test_the_web_pins_from_the_open_document_and_the_rail_opens_and_unpins_it(self):
        view = self.req("/fragment/docs/wisp?doc=reports/october.md", cookie=self.cookie).body.decode()
        form = view[view.index('class="act docpin"'):]
        self.assertIn('data-post="/docs/wisp/pin"', form)
        self.assertIn('name="pinned" value="1"', form)
        self.assertIn('aria-pressed="false"', form)
        # without the page's CSRF token, nothing
        self.assertEqual(self.req("/docs/wisp/pin", "POST", cookie=self.cookie, body=b"path=plan.md",
                                  headers={"content-type": "application/x-www-form-urlencoded"}).status, 403)
        r = self.web_post("/docs/wisp/pin", b"path=reports%2Foctober.md&pinned=1")
        self.assertEqual(r.status, 200, r.body)
        self.assertIn(b"Pinned to the sidebar", r.body)
        rail = self.req("/fragment/rail", cookie=self.cookie).body.decode()
        self.assertLess(rail.index('class="railpins"'), rail.index(">Chats<"))
        self.assertIn('href="/i/wisp/chat?doc=reports/october.md" class="pin" data-pin="wisp/doc:reports/october.md"',
                      rail)
        self.assertIn('<span class="ttl">october.md</span><span class="pinof">wisp</span>', rail)
        unpin = rail[rail.index('data-pin="wisp/doc:reports/october.md"'):]
        self.assertIn('data-post="/docs/wisp/pin"', unpin[:unpin.index("</form>")])
        self.assertIn('name="path" value="reports/october.md"', unpin[:unpin.index("</form>")])
        page = self.req("/i/wisp/chat?doc=reports/october.md", cookie=self.cookie)
        self.assertEqual(page.status, 200, page.body)
        shown = self.req("/fragment/docs/wisp?doc=reports/october.md", cookie=self.cookie).body.decode()
        self.assertIn('aria-pressed="true"', shown[shown.index('class="act docpin"'):])
        self.assertEqual(self.get("/app/v1/instances")["sidebar_pins"][0]["path"], "reports/october.md")
        self.assertEqual(self.web_post("/docs/wisp/pin", b"path=nope.md").status, 404)
        self.assertEqual(self.web_post("/docs/wisp/pin", b"path=reports%2Foctober.md&pinned=0").status, 200)
        self.assertNotIn('class="railpins"', self.req("/fragment/rail", cookie=self.cookie).body.decode())
