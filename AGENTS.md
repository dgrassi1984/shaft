# SHAFT coding guide

SHAFT is a macOS supervisor for persistent AI agent instances. It runs their tools,
conversations, autonomous cycles, evaluation, and access grants. Read README.md first.

## Layout

- `supervisor/`: supervisor code and `supervisor/tests/`. Python standard library.
- `apps/`: client apps.
- `docs/`: operator reference and architecture.
- `template` branch: agent code, checked out in `template/` by setup.
- `bin/shaft`: CLI entry point.

`main` holds the supervisor. Template changes belong on a branch based on `template`.
Instance branches contain private code and history. Never push `instance/*`.

## Setup and checks

Clone with the `template` branch available, then run from the repository root:

```sh
bin/shaft setup
python3 -m venv .venv-ui
.venv-ui/bin/pip install -r requirements-ui.txt
python3 -m unittest discover -s supervisor/tests -t .
```

For separate worktrees, follow `docs/worktrees.md`. Do not copy runtime state.
Before a merge, commit and run `bin/shaft gate budget`. It checks committed code,
not uncommitted edits. It rejects failed parts, an instance part over half the gate
timeout, a shared part over its derived limit (printed), tests over 10 seconds, and
duplicate tests. The default gate timeout is 300 seconds.

## Invariants

- Instances build their own plugins with `plugin.json` and `main.py`, testable
  through broker `run`. Preserve this path before adding supervisor tools.
- Judges grade effectiveness first. Useful and correct beats resemblance.
- The supervisor never imports agent code. Instances never see secrets.
- The API is reachable on the tailnet only, or on loopback for the native app on
  the same Mac with a paired device's bearer (`/app/v1` only, never the web pages).
- Conversations hold the instance only while it replies. While Talk is open its cycles never hold it: they go on beside the talk (`alongside.py`) or wait. Keep open conversations
  registered. Never write them up while they are still going on.
- Apple Reminders go only through broker tools and the signed SHAFT reader. Check list grants on every call and write.
- Trial replays never settle, commit, deliver, or send. Record simulated writes.
  Trials never take an instance's time on the local model.
- Operator mail, Drive, Google Chat, Signal and WhatsApp go only through broker tools. Instances hold no account
  credentials. Check label grants on every returned, read, or downloaded mail thread.
  Check Drive grants and reach on every file. For Google Docs proposals, check the per-document grant and write
  only on the operator's Apply, against the displayed paragraphs and the revision just read.
- Instances reach the document archive only through broker tools. Check section grants on every call through `archive_access.py`.
- An instance reaches only the SSH hosts the operator grants, through the broker's SSH tools. It never holds the key.
  A new host asks on a card before every command or copy, and each approval can run that request once. The sandbox has no SSH of its own.
- An instance runs commands on another Mac of the operator's only through the SHAFT app there. Only that Mac turns
  it on, per instance, with a card each time or freely. The supervisor signs each request. The Mac checks the
  signature, freshness, target Mac and grant before running it. SHAFT's own Mac is excluded. No device or instance
  can widen the grant from elsewhere.

## Hard boundaries

Never read `.env`, `instances/`, `.supervisor/`, or `secrets/`.
Never include runtime data, credentials, or real mail in issues, PRs, or fixtures.
Use `.env.example` for configuration examples. Never bypass the instance push guard.
Security reports go through private advisories described in `SECURITY.md`.

## Documentation

`supervisor/runner.py` `DOCS_SOURCES` copies README.md and every top-level `docs/*.md`
into each instance's `shaft-docs/`. Do not rename or move README.md or the referenced
`docs/architecture.md`, `docs/cli.md`, `docs/configuration.md`, `docs/integrations.md`,
`docs/local-model.md`, `docs/safety.md`, and `docs/web-and-api.md`. The template's
`skills/helping-the-operator-configure.md` names them.
Keep the README heading that produces `#quickstart-cloud-only`.
Keep relative links and GitHub anchors valid.
`docs/CODEMAP.md` is generated and need not be edited by hand.

Use plain declarative English, short sentences, and honest statements of limits.
Say "the operator". Examples use `<name>` or `example`; never name a real instance or say what one does. In docs, cite modules and symbols, not line numbers.
