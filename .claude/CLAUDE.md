# SHAFT — project rules

- **Instances build their own tools and plugins.** `plugins/<name>/plugin.json` + `main.py`
  (`run(**args) -> str`, may call supervisor tools via `broker.call`), checked by the gate and testable
  in-sandbox with the broker `run` tool. No change to the sandbox, broker, gate, tool registry or
  prompts may weaken that path; before adding a supervisor tool, ask whether an instance could build it.
- **Judges grade effectiveness first** (useful/correct beats "sounds like the instance").
- The supervisor never imports agent code; instances never see secrets; the API is reachable on the tailnet only,
  or on loopback (127.0.0.1) for the native app on the same Mac with a paired device's bearer — `/app/v1` only,
  never the web UI pages.
- A conversation holds the instance only while it replies, and while the operator talks with it aloud its cycles
  never hold it (`api.TalkHolds`: until Talk closes, or `SHAFT_TALK_HOLD_S` of silence): one on a cloud model goes on beside
  the talk (`supervisor/alongside.py`), any other waits. It goes on beside a typed reply in
  the apps and web chat too, while that is answered; open conversations are registered
  (`runner.open_conversations`) and are never written up while still going on.
- Trial replays (supervisor/trial.py) never settle, commit, deliver or send: the ReplayBroker answers writes as
  a real cycle would and records them; a trial never takes an instance's time on the local model.
- An instance reads the operator's mail only through the broker's mail tools: it never holds a mail credential, and the
  supervisor checks the granted label (or the whole-mailbox grant, `*`) on every thread it returns, reads or downloads from.
- An instance never sends email from the operator's address: a Gmail draft goes out only when the operator presses Send, on
  its card (`mail_card.send`, reached only from the card's answer) or in Gmail, and the card sends only what it shows.
- An instance reads the operator's Drive only through the broker's Drive tools: it never holds a Drive credential on
  the operator's account, and the supervisor checks the grant and reach on every file.
- An instance reads and proposes changes to the operator's chosen Google Docs through the broker's Docs tools.
  Only the operator's Apply on the full card writes. The supervisor rechecks the grant, paragraphs and revision.
- An instance reads the operator's Google Chat only through the broker's Chat tools: it never holds a Chat credential on the operator's account, and the supervisor checks the grant on every call and marks every message as written by its sender.
- An instance reads and changes the operator's Apple Reminders only through the broker and the signed SHAFT reader, checking list grants on every call and write.
- An instance reaches a device only through its maker's cloud, never on a local network, not even in the background: the
  supervisor builds every message from the recipe the operator approved (`supervisor/cloud.py`), checks the device, the
  action and the public address on every call, and keeps commands apart from reads, off by default.
- An instance reads the operator's Signal and WhatsApp only through the broker's messenger tools: the supervisor reads the desktop apps' archives through the SHAFT app's reader, never writes to them, checks the grant on every call and marks every message as written by its sender.
- An instance reaches only the SSH hosts the operator grants, through the broker's SSH tools. It never holds the key.
  A new host asks on a card before every command or copy, and each approval can run that request once, or, when
  the operator chooses it on the card, exactly that request for a limited time and number of runs (`supervisor/allowances.py`). The sandbox has no SSH of its own.
- An instance runs commands on another Mac of the operator's only through the SHAFT app there. Only that Mac turns
  it on, per instance, with a card each time or freely. The supervisor signs each request. The Mac checks the
  signature, freshness, target Mac and grant before running it. SHAFT's own Mac is excluded. No device or instance
  can widen the grant from elsewhere.
- An instance reads the operator's open browser tabs only through the broker's browser tools: the supervisor checks the switch and the never list on every call, marks every page as written by its site. The only page it opens is a public http(s) address, never local, private or tailnet, in a new background tab that is never selected or focused; the address it lands on is checked again and the tab closed if refused, and it closes only tabs it opened that the operator never selected. With the switch on, a tab that shows mail, Drive, Chat or messages is read outside those grants: the operator's explicit choice, off by default.
- An instance clicks and types in the operator's browser only with its own switch, off by default, and only while it answers
  the operator: in tabs it opened, or in the operator's own when their words in that conversation ask for it. The supervisor decides
  from what the extension reports, never from page text: sending, publishing, buying, deleting, account changes and anything
  unclear wait for the operator's card, which acts once and only if the page is still as the card showed it; bank and payment pages are read only;
  the operator handles their own passwords, cards, codes and files. SHAFT generates and stores passwords for an instance's
  own accounts. Only the extension receives the value when it checks or fills the field. The supervisor marks it used
  before dispatch. Account creation, changes and use on a new host require approval. The tab shows who is using it,
  with a Stop that holds for that run.
- An instance writes in a folder of the operator's only where the operator allowed it for that folder (`shaft share --write`), never elsewhere:
  read-only is the default, only the operator changes it, and the sandbox enforces it (`sandbox._shared`).
- Changes an instance should know about ship an instance notice in the same PR (docs/deploy.md, "Cutting a release").
- Design history (plans, reviews, bake-off results) lives in the gitignored private/ folder (private/docs/plans/ for
  the plans). Tracked files never cite it, name a real instance or describe what the operator uses SHAFT for
  (test_public_tree checks).
- Model choice for an instance (bake-offs, `shaft trial models`): read docs/bakeoffs/README.md (the procedure) and
  private/bakeoffs/LEDGER.md (gitignored: past results, cycle sets, candidate screen, leaderboard) first. Reuse them;
  re-run a settled model only when its version, the instance's loop or the budget changed. Every new bake-off adds its
  report and ledger row under private/bakeoffs/.
