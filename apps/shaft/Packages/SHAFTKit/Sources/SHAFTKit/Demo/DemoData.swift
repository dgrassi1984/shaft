import CryptoKit
import Foundation

/// Fictional response bodies in the app API's wire format. Dates are relative to the start of this run.
enum DemoData {
    static let reply = "This is the demo: replies here are canned. Paired with your own SHAFT server, the instance answers for real."
    static let markdown = """
    ## Build time: three experiments

    I ran each change five times overnight and kept the median.

    | Change | Median build | Effort |
    | --- | --- | --- |
    | Cache dependencies | 6:40 → 2:55 | Low |
    | Split the test suite | 6:40 → 4:10 | Medium |
    | Bigger runner | 6:40 → 5:30 | Costs more |

    - Caching wins on its own: **56% faster** with one config change.
    - Splitting the suite only helps once the cache is in.

    ```yaml
    cache:
      key: deps-${{ hashFiles('uv.lock') }}
      paths: [.venv]
    ```
    """
    static let document = """
    # Field notes

    What this week's cycles taught me, and what changes next.

    ## What worked

    1. Checking sources before summarising cut corrections from five to one.
    2. Batching small tasks into one cycle saved about twenty minutes a day.
    3. Asking one clear question beat guessing twice.

    ## To try next

    - Measure the digest's open rate before changing its format again.
    - Keep each experiment to one change, so the result means something.

    > Measure first, then change one thing at a time.
    """

    /// The document's version as the server names it: the SHA-256 of its bytes.
    static let documentSHA = SHA256.hash(data: Data(document.utf8)).map { String(format: "%02x", $0) }.joined()

    static let businessPlanPath = "business-plan.md"
    static let businessPlanShared = "# Business Plan\n\nThe launch is planned for spring."
    static let businessPlanCurrent = "# Business Plan\n\nThe launch has moved to autumn."
    static let businessPlanSHA = SHA256.hash(data: Data(businessPlanCurrent.utf8)).map { String(format: "%02x", $0) }.joined()

    static func stamp(_ date: Date) -> String { ISO8601DateFormatter().string(from: date) }
    /// A `YYYY-MM-DD` day, as a release tag's date reads (`GET /app/v1/changelog`).
    static func day(_ date: Date) -> String { String(stamp(date).prefix(10)) }

    static func reminders(now: Date) -> [[String: Any]] {
        let fire = stamp(now.addingTimeInterval(7200))
        return [
            ["id": "r-0000000000000001", "instance": "tundra", "title": "Check the launch plan",
             "due_at": fire, "fire_at": fire, "due": false, "status": "open",
             "notify_operator": true, "created_by": "instance", "rev": 1, "moment": NSNull()],
            ["id": "r-0000000000000002", "title": "Pick up the parcel",
             "due_at": fire, "fire_at": fire, "due": false, "status": "open",
             "notify_operator": true, "created_by": "operator", "rev": 1, "moment": NSNull()]
        ]
    }

    static var departurePlace: [String: Any] {
        ["label": "the conference center", "latitude": 45.46, "longitude": 9.19, "radius_m": 200]
    }
    static let departureID = "r-0000000000000003"
    static let carReminderID = "r-0000000000000004"

    static func momentReminders(carFiredAt: Date?) -> [[String: Any]] {
        let fire = carFiredAt.map { stamp($0) as Any } ?? NSNull()
        return [
            ["id": departureID, "instance": "tundra", "title": "Return the visitor badge",
             "moment": "leave", "place": departurePlace, "due_at": NSNull(), "fire_at": NSNull(),
             "due": false, "status": "open", "notify_operator": true, "created_by": "instance", "rev": 1],
            ["id": carReminderID, "instance": "tundra", "title": "Pick up the parcel on the way home",
             "moment": "car", "place": NSNull(), "due_at": fire, "fire_at": fire, "arrived_at": fire,
             "due": carFiredAt != nil, "status": "open", "notify_operator": true, "created_by": "instance", "rev": 1],
        ]
    }

    static func heartbeat(names: [String], started: Date, now: Date) -> [String: Any] {
        let calendar = Calendar.current
        let hour = calendar.dateInterval(of: .hour, for: now)?.start ?? now
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd'T'HH"
        let bars = [5, 1, 0, 0, 1, 5, 7, 0, 1, 3, 3, 3, 3, 7, 5, 10, 6, 4, 1, 0, 2, 2, 2, 3]
        let plan: [String: Any] = [
            "provider": "Codex",
            "windows": [
                ["name": "5 hours", "window_mins": 300, "used_percent": 38.0,
                 "resets_at": started.addingTimeInterval(2 * 3600).timeIntervalSince1970],
                ["name": "week", "window_mins": 10080, "used_percent": 61.0,
                 "resets_at": started.addingTimeInterval(3 * 86400).timeIntervalSince1970],
            ],
        ]
        let instances = names.enumerated().map { index, name -> [String: Any] in
            let scale = 1_250_000 / (index + 1)
            let inputs = bars.map { $0 * scale }
            let day = inputs.reduce(0, +)
            let windows = [(1, inputs.last ?? 0), (24, day), (168, day * 7)].map { hours, input in
                ["hours": hours, "input_tokens": input, "cached_tokens": input * 9 / 10, "output_tokens": input / 330]
            }
            let hourly = inputs.enumerated().map { offset, input -> [String: Any] in
                let date = hour.addingTimeInterval(Double(offset - 23) * 3600)
                return ["hour": formatter.string(from: date), "input_tokens": input, "output_tokens": input / 330]
            }
            return ["name": name, "last_cycle": stamp(started.addingTimeInterval(-Double(300 * (index + 1)))),
                    "cycles_24h": 52 / (index + 1), "interval_s": 1098 * (index + 1),
                    "windows": windows, "hourly": hourly, "plan": name == "tundra" ? plan as Any : NSNull()]
        }
        return ["instances": instances]
    }

    static func user(_ text: String, k: Int, mid: String, at: Date, voice: Bool = false,
                     reactions: [[String: String]] = []) -> [String: Any] {
        ["key": "u\(k)", "type": "user", "k": k, "ts": stamp(at), "text": text, "mid": mid,
         "interjected": false, "via": voice ? "voice" as Any : NSNull(), "attachments": [],
         "edits": [], "deleted": [], "comments": [], "feedback": [], "reactions": reactions]
    }

    static func assistant(_ text: String, k: Int, at: Date, artifacts: [[String: Any]] = [],
                          reactions: [[String: String]] = []) -> [String: Any] {
        ["key": "a\(k)", "type": "assistant", "k": k, "ts": stamp(at), "content": text,
         "activity": [], "incomplete": false, "failure": NSNull(), "docs": [], "artifacts": artifacts, "answered": [],
         "opened": [], "rating": NSNull(), "last": true, "reactions": reactions]
    }

    static func sampleMap(at: Date) -> [String: Any] {
        func place(_ name: String, _ lat: Double, _ lon: Double) -> [String: Any] {
            ["id": NSNull(), "name": name, "address": NSNull(), "lat": lat, "lon": lon,
             "phone": NSNull(), "url": NSNull(), "here": false]
        }
        let roads: [[String: Any]] = [
            ["name": "SS64", "distance_m": 59700, "duration_s": 3800, "tolls": false,
             "points": "oqsnG{jfdAv`EjlLf`NnzDn{KnlFvdH~gLfuKnfNv~JvtO", "via": []],
            ["name": "Via Pianoro", "distance_m": 71000, "duration_s": 4500, "tolls": false,
             "points": "oqsnG{jfdAnwHsiDniJv}HfnLfqHn{K~oRfjI~oRf`IfsQ", "via": [[44.398, 11.319]]],
            ["name": "Via Bazzano", "distance_m": 68400, "duration_s": 4250, "tolls": false,
             "points": "oqsnG{jfdAovAjeM~oR~iZnjQf`N~dPnbKfoNneB", "via": [[44.42, 11.13]]],
        ]
        return ["id": "m-00000001", "title": "Bologna to Porretta Terme", "mode": "car",
                "created": stamp(at), "computed_at": stamp(at),
                "start": place("Bologna Centrale station", 44.506, 11.3427),
                "end": place("Porretta Terme station", 44.1586, 10.9746),
                "road": 0, "via": [], "usual": NSNull(), "roads": roads, "stops": []]
    }

    static func question(at: Date) -> [String: Any] {
        ["key": "sdemo-question.md", "type": "sent", "file": "demo-question.md", "ts": stamp(at),
         "kind": "question", "read": false, "text": "Your reading list has 14 new articles this week. How should I send the digest?",
         "attachments": [], "choices": ["multiple": false, "options":
            ["Five-line summary", "A paragraph each", "Only the top three"].map { ["label": $0] }],
         "answer": NSNull(), "open": true, "from_cycle": false, "re": NSNull(), "rating": NSNull()]
    }

    /// Last week's digest, which wisp sent from a cycle: what From holds above its question.
    static func digest(at: Date) -> [String: Any] {
        ["key": "sdemo-digest.md", "type": "sent", "file": "demo-digest.md", "ts": stamp(at), "kind": "message",
         "read": true, "text": """
         **Last week's digest:** 11 articles saved, 3 worth your time.

         1. **Why small test suites fail slowly**: flaky tests cost more than slow ones. *6 min*
         2. **A field guide to caching builds**: what to cache, and what never to. *9 min*
         3. **Writing notes your future self can use**: one idea per note. *4 min*

         The other eight repeat these, so I left them out.
         """, "attachments": [], "choices": NSNull(), "answer": NSNull(), "open": false, "from_cycle": true,
         "re": NSNull(), "rating": NSNull()]
    }

    private static func readingCard(at: Date) -> [String: Any] {
        ["id": "demo-books", "title": "Weekend reading", "body": """
         | Book | Author |
         | --- | --- |
         | The Glass Orchard | Mira Crane |
         | A Map of Quiet Rivers | Julian Reed |
         | The Lantern Index | Nell Vale |
         """, "open": "", "rev": 1, "created": stamp(at), "updated": stamp(at),
         "state": "active", "closed_by": NSNull(), "closed_at": NSNull()]
    }

    static func feed(_ name: String, cid: String, title: String, at: Date) -> [String: Any] {
        var items: [[String: Any]]
        if name == "wisp" {
            items = [user("Can you keep an eye on my reading list and send me a weekly digest?", k: 0, mid: "demo-0",
                          at: at.addingTimeInterval(-1100)),
                     assistant("Yes. Every Sunday I'll go through what you saved that week, drop the duplicates and send you the digest here.",
                               k: 1, at: at.addingTimeInterval(-1040)),
                     question(at: at.addingTimeInterval(-180))]
        } else if name == "tundra" {
            items = [user("How did the build-time experiments go?", k: 0, mid: "demo-0", at: at.addingTimeInterval(-900)),
                     assistant(markdown, k: 1, at: at.addingTimeInterval(-840),
                               artifacts: [["slug": "build-times", "title": "Build times", "created": true]],
                               reactions: [["by": "operator", "emoji": "❤️"]]),
                     user("Great. Draft the cache change for me.", k: 2, mid: "demo-2", at: at.addingTimeInterval(-600),
                          reactions: [["by": "instance", "emoji": "👍"]]),
                     assistant("Done: **build-cache.md** is in Documents, with the config change and how to roll it back. I'll measure again after tonight's builds.",
                               k: 3, at: at.addingTimeInterval(-540))]
        } else {
            items = [user(cid == "ada-notes" ? "Write up what you learned this week." : "What's on your list for the weekly review?",
                          k: 0, mid: "demo-0", at: at.addingTimeInterval(-700)),
                     assistant(cid == "ada-notes" ? "The field notes are ready in Documents: three things that worked and two to try next."
                               : "Three items: close the open questions from Monday, re-check last week's numbers, and plan two experiments.",
                               k: 1, at: at.addingTimeInterval(-650))]
        }
        if cid == "ada-notes" {
            items.append(user("How can I drive from Bologna Centrale to Porretta Terme?", k: 2, mid: "demo-2",
                              at: at.addingTimeInterval(-240)))
            var answer = assistant("Here are three possible routes.", k: 3, at: at.addingTimeInterval(-180))
            answer["maps"] = [sampleMap(at: at)]
            items.append(answer)
        }
        return ["instance": name, "partial": false, "version": "1", "live": "", "reply": NSNull(),
                "chat": ["id": cid, "title": title, "state": "idle", "created": stamp(at.addingTimeInterval(-1200)), "ended": NSNull()],
                "archived": false, "earlier": 0, "items": items,
                "cards": name == "wisp" && cid == "wisp-chat" ? [readingCard(at: at.addingTimeInterval(-240))] : [],
                "queued": [], "pending_feedback": [],
                "pending_edits": [], "mids": items.compactMap { $0["mid"] as? String }, "last": stamp(at.addingTimeInterval(-180)),
                "can_stop": false, "can_end": true, "can_clear": true, "can_reopen": false]
    }

    static func commitments(_ name: String, now: Date) -> [String: Any] {
        let jobs: [[String: Any]]
        let promises: [[String: Any]]
        switch name {
        case "tundra":
            jobs = [
                ["plugin": "bench-runner", "description": "Collect nightly build timings and update the comparison.",
                 "every_minutes": 360, "now_every_minutes": 720, "can_wake": true, "long": false,
                 "publishes": ["notes/artifacts/build-times/"],
                 "last_run": stamp(now.addingTimeInterval(-5400)), "last_ok": stamp(now.addingTimeInterval(-36_000)),
                 "next_run": stamp(now.addingTimeInterval(3600)), "running_since": NSNull(), "fails": 2,
                 "last_error": "Baseline benchmark file was not found.", "state": "failing",
                 "recent": ["runs": 10, "failed": 2],
                 "runs": [["at": stamp(now.addingTimeInterval(-5400)), "outcome": "failed", "seconds": 4.2,
                           "delivered": false, "woke": false, "published": [], "error": "Baseline file missing"]]],
                ["plugin": "cache-probe", "description": "Check dependency cache hit rate on sample builds.",
                 "every_minutes": 60, "now_every_minutes": 60, "can_wake": false, "long": false,
                 "publishes": [], "last_run": stamp(now.addingTimeInterval(-1200)),
                 "last_ok": stamp(now.addingTimeInterval(-1200)), "next_run": stamp(now.addingTimeInterval(2400)),
                 "running_since": NSNull(), "fails": 0, "last_error": NSNull(), "state": "ok",
                 "recent": ["runs": 24, "failed": 0], "runs": []],
            ]
            promises = [
                ["id": "p-tundra-1", "promise": "Re-measure the cached build on a cold runner",
                 "due": stamp(now.addingTimeInterval(6 * 3600)), "status": "open", "made_to": "operator",
                 "criterion": "Median build time posted in Build speed", "self": false],
                ["id": "p-cache-1", "promise": "Send the rollout note",
                 "due": stamp(now.addingTimeInterval(3600)), "status": "open", "made_to": "operator",
                 "criterion": "Rollout note sent", "self": false],
                ["id": "p-own-1", "promise": "Review the local index",
                 "due": stamp(now.addingTimeInterval(24 * 3600)), "status": "open", "made_to": "self",
                 "criterion": "Index checked", "self": true],
            ]
        case "wisp":
            jobs = [
                ["plugin": "reading-feed", "description": "Scan newly saved articles for the weekly digest.",
                 "every_minutes": 1440, "now_every_minutes": 1440, "can_wake": true, "long": false,
                 "publishes": [], "last_run": stamp(now.addingTimeInterval(-7200)),
                 "last_ok": stamp(now.addingTimeInterval(-7200)), "next_run": stamp(now.addingTimeInterval(79_200)),
                 "running_since": NSNull(), "fails": 0, "last_error": NSNull(), "state": "ok",
                 "recent": ["runs": 14, "failed": 0], "runs": []],
            ]
            promises = [
                ["id": "p-wisp-1", "promise": "Send Sunday reading digest with top essays",
                 "due": stamp(now.addingTimeInterval(22 * 3600)), "status": "open", "made_to": "operator",
                 "criterion": "Digest delivered in Weekly digest", "self": false],
            ]
        default:
            jobs = [
                ["plugin": "notes-rollup", "description": "Collect weekly lessons into field-notes.md.",
                 "every_minutes": 10080, "now_every_minutes": 10080, "can_wake": false, "long": false,
                 "publishes": ["notes/docs/field-notes.md"], "last_run": stamp(now.addingTimeInterval(-2400)),
                 "last_ok": stamp(now.addingTimeInterval(-2400)), "next_run": stamp(now.addingTimeInterval(5 * 86_400)),
                 "running_since": NSNull(), "fails": 0, "last_error": NSNull(), "state": "ok",
                 "recent": ["runs": 6, "failed": 0], "runs": []],
            ]
            promises = []
        }
        return ["jobs_off": false, "jobs_error": "", "commitments_error": "", "not_run": [], "changing": [],
                "jobs": jobs, "commitments": promises]
    }

    static func upkeep(_ name: String, now: Date) -> [String: Any] {
        let goals: [String] = switch name {
        case "tundra": ["Pruned old build logs", "Refreshed dependency index", "Checked runner queue depth"]
        case "wisp": ["Deduplicated reading feed", "Checked broken bookmark links", "Archived read receipts", "Tidied digest notes"]
        default: ["Reviewed weekly notes index", "Verified document links"]
        }
        let rows: [[String: Any]] = goals.enumerated().map { index, goal in
            ["at": stamp(now.addingTimeInterval(-Double((index + 1) * 3200))), "goal": goal]
        }
        return ["count": rows.count, "rows": rows]
    }

    static func plan() -> [String: Any] {
        let now = Date()
        let clock = DateFormatter()
        clock.dateFormat = "HH:mm"
        return ["now": ["state": "idle", "since": NSNull(), "goal": NSNull()],
                "check": ["next": clock.string(from: now.addingTimeInterval(5400)), "skipped": "", "paused": false],
                "next_step": ["action": "Re-run the build benchmark after tonight's builds",
                              "revise_if": "The cache change is not merged yet", "at": stamp(now.addingTimeInterval(-600))],
                "unfinished": ["Compare the cached build on a cold runner"], "commitments": [], "commitments_error": "",
                "queue": ["state": "rows", "open": 2, "overdue": 0, "error": "", "rows": [
                    ["id": 1, "task": "Send the weekly digest", "due_at": stamp(now.addingTimeInterval(86_400)), "overdue": false],
                    ["id": 2, "task": "Ask before changing the test split", "due_at": NSNull(), "overdue": false,
                     "due_at_text": "when ready"]]],
                "projects": ["open": 1, "error": "", "rows": [
                    ["id": "demo-build", "name": "Faster builds", "success": "Median build under three minutes",
                     "status": "open", "opened_at": stamp(now.addingTimeInterval(-3 * 86_400)),
                     "deadline": stamp(now.addingTimeInterval(4 * 86_400)), "health": "on track", "hours_left": 96.0,
                     "calls": 18, "budget_calls": 60, "usd": 0.42, "budget_usd": 3.0, "evidence": NSNull(),
                     "closed_at": NSNull()]]],
                "goals": "Keep the build fast and the weekly digest worth reading.",
                "goals_error": "", "improvement": NSNull(), "improvement_error": ""]
    }

    /// One past cycle; `goal` picks its story (the three goals the cycles route lists).
    static func cycle(_ id: String, at: Date, goal: String) -> [String: Any] {
        let story: (ref: String, prediction: String, happened: String, seconds: Int, usd: Double, calls: Int,
                    surprises: [String], next: String)
        switch goal {
        case "Draft the cache change":
            story = ("chat, Build speed", "The change fits in one config file",
                     "Wrote build-cache.md with the config change, the measured gain and how to roll it back.",
                     540, 0.07, 6, [], "Measure again after tonight's builds")
        case "Write this week's field notes":
            story = ("weekly review", "At least one habit is worth keeping",
                     "Read this week's cycle records and wrote field-notes.md: three things that worked, two to try next.",
                     780, 0.11, 9, [], "Measure the digest's open rate")
        default:
            story = ("chat, Build speed", "Caching alone halves the build time",
                     "Ran the benchmark five times per change, kept the medians and wrote up the comparison.",
                     1260, 0.18, 14,
                     ["expected: splitting the suite helps most; observed: caching did; so what: cache first"],
                     "Draft the cache change")
        }
        return ["id": id, "at": stamp(at), "kind": "cycle", "content": NSNull(),
                "planned": ["goal": goal, "success_criterion": "A measured result the operator can act on",
                            "origin": "operator", "origin_ref": story.ref, "confidence": 0.7,
                            "predictions": [story.prediction],
                            "attention": ["source: build logs; why: the median, not one lucky run"]],
                "did": ["what_happened": story.happened, "duration_s": story.seconds, "usd": story.usd,
                        "tool_calls": story.calls, "ended_by": "answer", "wrapped_up": NSNull(),
                        "delivered_via": "message"],
                "result": ["claim": "yes", "surprises": story.surprises, "doubts": [], "judge_error": "",
                           "judge": ["verdict": "yes", "claim_supported": true, "first_error": NSNull(),
                                     "reasoning": "The work is measured, written down and states its next step.",
                                     "model": "judge", "error": ""],
                           "second": NSNull()],
                "left": ["unfinished": [], "next_action": ["action": story.next, "revise_if": NSNull()],
                         "next_goal": story.next]]
    }
}
