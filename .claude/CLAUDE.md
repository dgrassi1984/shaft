# SHAFT — project rules

- **Instances build their own tools and plugins.** `plugins/<name>/plugin.json` + `main.py`
  (`run(**args) -> str`, may call supervisor tools via `broker.call`), checked by the gate and testable
  in-sandbox with the broker `run` tool. No change to the sandbox, broker, gate, tool registry or
  prompts may weaken that path; before adding a supervisor tool, ask whether an instance could build it.
- **Judges grade effectiveness first** (useful/correct beats "sounds like the instance").
- **Clean up after a merge.** A thread whose PR merged removes its own worktree(s), nested `template/`,
  local branch and the temporary build folders it made before reporting done
  (`bin/clean-worktrees --apply --branches`, docs/worktrees.md). Anything dirty or unmerged is kept and
  named, never forced.
- The supervisor never imports agent code; instances never see secrets; the API is reachable on the tailnet only,
  or on loopback (127.0.0.1) for the native app on the same Mac with a paired device's bearer — `/app/v1` only,
  never the web UI pages.
- A conversation holds the instance only while it replies; open conversations are registered
  (`runner.open_conversations`) and are never written up while still going on.
- Trial replays (supervisor/trial.py) never settle, commit, deliver or send: the ReplayBroker answers writes as
  a real cycle would and records them; a trial never takes an instance's time on the local model.
- An instance reads the operator's mail only through the broker's mail tools: it never holds a mail credential, and the
  supervisor checks the granted label (or the whole-mailbox grant, `*`) on every thread it returns, reads or downloads from.
- An instance reads the operator's Drive only through the broker's Drive tools: it never holds a Drive credential on
  the operator's account, and the supervisor checks the grant and reach on every file.
- An instance reads the operator's Google Chat only through the broker's Chat tools: it never holds a Chat credential on the operator's account, and the supervisor checks the grant on every call and marks every message as written by its sender.
- Design history (plans, reviews, bake-off results) lives in the gitignored private/ folder (private/docs/plans/ for
  the plans). Tracked files never cite it, name a real instance or describe what the operator uses SHAFT for
  (test_public_tree checks).
- Model choice for an instance (bake-offs, `shaft trial models`): read docs/bakeoffs/README.md (the procedure) and
  private/bakeoffs/LEDGER.md (gitignored: past results, cycle sets, candidate screen, leaderboard) first. Reuse them;
  re-run a settled model only when its version, the instance's loop or the budget changed. Every new bake-off adds its
  report and ledger row under private/bakeoffs/.
