"""SHAFT supervisor — the part of the system the agents cannot edit.

It runs any number of SHAFT instances, each inside its own macOS sandbox, lends each
run a broker (web, messages) that holds the secrets the instances never see, enforces
budgets and invariants, gates changes an instance makes to its own code (tests pass or
the change is reverted; kept changes go on probation), judges autonomous cycles,
commits each instance's code and skills to its own branch and its mind to its private
mind store, and owns the schedule and the pause switch. It never imports agent code.

Git layout: `main` holds the supervisor; the `template` branch holds the pristine agent
(worktree: template/); each instance lives on its own branch `instance/<name>`, forked
from `template` (worktree: instances/<name>/). Its mind (self/, memory/, notes/, inbox/)
is never in this repository: it is versioned in .supervisor/minds/<name>.git (supervisor/mind.py).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from . import actions, autonomy, core, evolution, finetune, gate, messages, metrics, mind, runner, surprise, update_retry, version
from .core import say as core_say
from .core import (jsonl_lines, DEFAULT_INSTANCE, HOME, PYTHON, INSTANCES, MIND_PATHS, add_all_but_mind, NAME_RE, PROJECT, SUP_DIR, TEMPLATE, commit_state,
                   git, git_wt, instance_config, instance_names, instance_root, journal_entries, journal_note, log, paused,
                   safe_mkdir, safe_read, safe_write, set_paused, set_update_queued, update_queued)
from .runner import (MEASURING, Busy, busy_with, is_busy, model_server, request_yield, run_agent, run_lock, sharing_model,
                     spawn_recover)


# -- instances -------------------------------------------------------------------
def _seed_paths(operator: str) -> tuple[str, str]:
    return f"memory/people/{operator.lower().replace(' ', '-')}.md", "memory/facts.md"   # as the agent's sleep names it


def _seed_files(source: str) -> tuple[str, dict[str, str]]:
    """What `new --seed` copies from the parent's mind (its store's HEAD, not its worktree, which a cycle may be
    writing): what it knows about the operator — memory/people/<operator>.md and memory/facts.md — and nothing of
    itself. Returns the operator's name and {path: text} of the files it has. Raises ValueError if it cannot."""
    operator = instance_config(source).get("OPERATOR_NAME", "")
    if not operator:
        raise ValueError(f"{source}'s config.env sets no OPERATOR_NAME: whose people file to seed is unknown")
    head = mind.head(source)
    if head is None:
        raise ValueError(f"{source} has no mind store at {mind.store(source)} to seed from")
    return operator, {p: text for p in _seed_paths(operator) if (text := mind.show(source, head, p))}


def _seeded(text: str, source: str, operator: str) -> str:
    """A seeded file with where it came from, under its heading: the parent wrote it, in its own voice ("me" in it
    is the parent), citing a journal the child cannot read."""
    note = (f"> Seeded {date.today():%Y-%m-%d} from {source}'s memory: {source}'s beliefs about {operator}, written in "
            f"{source}'s voice (\"I\" and \"me\" here mean {source}, not me). A [YYYY-MM-DD HH:MM] citation refers to "
            f"{source}'s journal, which I cannot read: re-check a claim before relying on it.\n")
    first, _, rest = text.partition("\n")
    return f"{first}\n\n{note}{rest}" if first.startswith("# ") else f"{note}\n{text}"


def _git_identity_problem() -> str | None:
    """None when git resolves an author and committer in PROJECT (env, repo-local or global config: the same test the
    commit makes), else the message. Checked first, so `new` never fails at its commit with a worktree half made."""
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if git("var", var, check=False).returncode != 0:
            return core_say("git has no identity here, so the instance's first commit would fail: run `shaft install` "
                            "(it sets one for this project) or `git config user.name` and `git config user.email`, "
                            "then try again",
                            "SHAFT has no name to sign the instance's first commit with: go back to Install and run it "
                            "again (it sets one), then Try again.")
    return None


def cmd_first_reply(name: str, then: str, as_json: bool = False) -> int:
    """`shaft first-reply NAME resume|stay`: change what the operator's first answered reply does to an instance made
    with `new --paused-until-first-reply` (the Mac app's "How it works alone" step). Under `core.first_reply_lock`,
    which the web service's first reply holds too while it reads, acts on and removes the marker: the marker is read
    and replaced in place (temporary file, then os.replace: never a moment without it), keeping when it was made.
    Refused (exit 1) when there is no marker: the first reply has happened already, or the instance was not created
    waiting for one — never a marker after the fact, which would resume the instance at some later reply."""
    from .core import first_reply_lock

    def say(ok: bool, message: str, code: int) -> int:
        if as_json:
            print(json.dumps({"ok": True, "name": name, "then": then} if ok else {"ok": False, "error": message}))
        else:
            print(message, file=sys.stdout if ok else sys.stderr)
        return code

    if not NAME_RE.match(name) or name == "operator":
        return say(False, f"no instance named {name!r}", 2)
    path = SUP_DIR / f"first-reply-{name}"
    try:
        with first_reply_lock(name):
            try:
                created = json.loads(path.read_text()).get("created")
            except FileNotFoundError:
                return say(False, core_say(
                    f"{name} is not waiting for its first reply (it was answered already, or {name} was not created "
                    f"waiting for one): use shaft pause {name} or shaft resume {name} instead",
                    f"{name} is not waiting for its first reply any more (it was answered already): pause or resume it "
                    f"from its settings instead."), 1)
            except (ValueError, AttributeError):
                created = None                 # unreadable: replaced whole, as the consumer would have left it
            core.write_first_reply(name, then, created if isinstance(created, str) else None)
    except OSError as e:
        return say(False, f"could not change {name}'s first-reply marker: {e}", 1)
    return say(True, f"{name}: after your first reply it will "
                     + ("work on its own" if then == "resume" else "stay paused, answering only when you talk to it"), 0)


def cmd_new(name: str, source: str | None, seed: bool = False, as_json: bool = False,
            paused_until_first_reply: str | None = None) -> int:
    """Create instance/<name> forked from `template` (or from another instance's branch).

    A fork inherits code, skills and plugins (its "genes"), never the parent's mind:
    self-model, personality, goals, journal, episodes and notes start fresh. The lineage
    stays in git history. With `seed`, it also starts knowing what the parent knows about the operator
    (its people file and facts, marked as the parent's), never what the parent is.
    With `paused_until_first_reply` ("resume" or "stay") it is also paused, with a marker the app reads once the
    operator has answered its welcome. With `as_json` stdout is one JSON object; refusals exit 2, failures 1.
    """
    def refuse(message: str, code: int = 2) -> int:
        if as_json:
            print(json.dumps({"ok": False, "error": message}))
        else:
            print(message, file=sys.stderr)
        return code

    if not NAME_RE.match(name) or name == "operator":
        return refuse("instance names: lowercase letters, digits and '-', starting with a letter (not 'operator')")
    root = INSTANCES / name
    if root.exists() or git("rev-parse", "--verify", "-q", f"refs/heads/instance/{name}", check=False).stdout:
        return refuse(f"instance {name!r} already exists")
    if mind.exists(name):
        return refuse(f"a mind store for {name!r} already exists at {mind.store(name)} (an earlier instance of that "
                      "name); move it away first")
    if seed and not source:
        return refuse("--seed copies from a parent instance: name it with --from")
    if source:
        try:
            instance_root(source)
        except SystemExit as e:        # an unknown parent is a usage refusal, not an exit from inside the verb
            return refuse(str(e.code))
    if seed:
        try:
            operator, seeds = _seed_files(source)
        except ValueError as e:
            return refuse(f"cannot seed from {source}: {e}")
    if (problem := _git_identity_problem()):
        return refuse(problem)
    base = f"instance/{source}" if source else "template"
    paused = bool(paused_until_first_reply)
    made = []        # the pause files this call created, removed again if the creation fails before any worktree exists
    from . import notices
    notices.baseline(name)
    from . import archive
    archive.forget_generation(name)     # what the archive keeps of an earlier instance of this name stays apart
    try:
        if paused:     # before the worktree exists: the scheduler finds an instance by its `shaft` folder
            made = [f for f in (SUP_DIR / f"paused-{name}", SUP_DIR / f"first-reply-{name}") if not f.exists()]
            set_paused(name, True, reason="waiting for the operator's first reply", note=False)
            core.write_first_reply(name, paused_until_first_reply)
        INSTANCES.mkdir(exist_ok=True)
        git("worktree", "add", "-q", "-b", f"instance/{name}", str(root), base)
        git_wt(root, "rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", *MIND_PATHS)   # a parent's, pre-cutover
        for d in MIND_PATHS:
            shutil.rmtree(root / d, ignore_errors=True)
        for d in ("self", "memory", "notes", "skills"):
            safe_mkdir(root, d)
        safe_write(root, "self/self.md", 
            f"# Self-Model\n\nI am {name}. I have just been created and have no experiences yet; "
            "this self-model is for me to write.\n")
        safe_write(root, "self/goals.md", "# Goals & Open Questions\n\n(none yet — mine to set)\n")
        origin = f"forked from {source} (code, skills and plugins only, not its memories)" if source \
            else "from the SHAFT template"
        if seed:
            for path, text in seeds.items():
                safe_write(root, path, _seeded(text, source, operator))
            origin = (f"forked from {source} (code, skills and plugins; of its memories only what it knows about "
                      f"{operator}: {', '.join(seeds) or 'none, it had neither file'})")
        safe_write(root, "memory/journal.md", f"# {name} — journal\n")
        journal_note(root, "Created", f"I was created by the supervisor {origin}. My memory starts here."
                     + (f" The seeded files are {source}'s beliefs, in {source}'s voice; my own sleeps will make them mine."
                        if seed and seeds else ""))
        message = f"{name}: created {origin}"
        add_all_but_mind(root)
        git_wt(root, "commit", "-q", "--allow-empty", "-m", message)   # from the template: no code change, the lineage
        mind.init(name)
        mind.commit(name, message, root)
        log(f"created instance {name} on instance/{name} {origin}, its mind in {mind.store(name)}")
    except (subprocess.CalledProcessError, OSError, mind.MindError) as e:
        detail = (getattr(e, "stderr", None) or "").strip() or str(e)
        if root.exists():     # by the filesystem, not git's return: a hook can fail after the worktree was made
            return refuse(core_say(f"{name} is half-created{' and paused' if paused else ''} ({detail}); remove it "
                                   f"with `shaft delete {name}`",
                                   f"{name} was only partly created ({detail}). Choose another name: {name} stays "
                                   f"paused and never runs."), 1)
        notices.discard_baseline(name)
        for f in made:
            try:
                f.unlink(missing_ok=True)
            except OSError as err:
                detail += f"; could not remove {f}: {err}"
        return refuse(f"could not create {name}: {detail}", 1)
    if paused:     # the instance exists now: the note the pause owes its journal (best effort, like every pause)
        set_paused(name, True, reason="waiting for the operator's first reply", write_flag=False)
    if as_json:
        print(json.dumps({"ok": True, "name": name, "branch": f"instance/{name}", "worktree": str(root),
                          "paused": paused}))
        return 0
    print(f"created {name} (branch instance/{name}, worktree {root.relative_to(PROJECT)})")
    if seed:
        missing = [p for p in _seed_paths(operator) if p not in seeds]
        print(f"seeded from {source}: {', '.join(seeds) or 'nothing'}"
              + (f" ({source} has no {', '.join(missing)})" if missing else ""))
    return 0


def cmd_delete(name: str, yes: bool, keep_archive: bool, unsaved: str = "") -> int:
    """`shaft delete`: the confirmation, then delete.delete. What the document archive does not have is listed first, and
    with --yes only the token of that very list (--unsaved) agrees to it."""
    from . import archive, delete
    try:
        left = archive.unsaved(name) if core.NAME_RE.match(name) else []
    except archive.Refused as e:
        print(f"not deleted: {e}", file=sys.stderr)
        return 2
    if left and not (yes and unsaved == archive.token(left)):
        print("Not in the document archive, or not up to date there:", file=sys.stderr)
        for d in left:
            print(f"  {d['path']}: {d['why']}", file=sys.stderr)
        if yes:
            print(f"not deleted: {archive.Unsaved(name, left)}. To delete {name} all the same: "
                  f"shaft delete {name} --yes --unsaved {archive.token(left)}", file=sys.stderr)
            return 2
        unsaved = archive.token(left)
    if not yes:
        if not sys.stdin.isatty():
            print(f"deleting {name} needs a confirmation: run it in a terminal, or add --yes", file=sys.stderr)
            return 2
        found = delete.find(name)
        if found.anything():
            print(f"This removes {name}: " + ", ".join(found.describe()) + ".\n"
                  + (f"An archive is kept in .supervisor/{delete.ARCHIVES}/." if keep_archive
                     else "NO archive is kept (--no-archive): its mind is gone for good."))
        try:
            typed = input(f"Type {name} to delete it: ").strip()
        except (EOFError, KeyboardInterrupt):   # Ctrl-D, Ctrl-C: a no
            typed = ""
        if typed != name:
            print(f"\nnot deleted (you typed {typed!r}, not {name})", file=sys.stderr)
            return 1
    try:
        return delete.delete(name, keep_archive=keep_archive, unsaved=unsaved)
    except delete.Refused as e:
        print(f"not deleted: {e}", file=sys.stderr)
        return 2


def _env_values(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v
    return out


def _resolve_config_conflict(root) -> bool:
    """A conflict only in config.env: take the template's file, keep each value the instance changed.
    (wisp's Haiku model conflicted with every template change near those lines.)"""
    conflicted = git_wt(root, "diff", "--name-only", "--diff-filter=U").stdout.split()
    if conflicted != ["config.env"]:
        return False
    show = lambda rev: git_wt(root, "show", f"{rev}:config.env", check=False).stdout  # noqa: E731
    base_rev = git_wt(root, "merge-base", "HEAD", "template").stdout.strip()
    base, mine, theirs = _env_values(show(base_rev)), _env_values(show("HEAD")), show("template")
    own = {k: v for k, v in mine.items() if base.get(k) != v}          # what the instance customised
    lines = []
    for line in theirs.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        lines.append(f"{key}={own.pop(key)}" if key in own else line)
    lines += [f"{k}={v}" for k, v in own.items()]                        # customised keys the template dropped
    safe_write(root, "config.env", "\n".join(lines) + "\n")
    git_wt(root, "add", "config.env")
    return True


def _fails_without_merge(name: str, root: Path, pre_merge: dict | None, test_log) -> list[str]:
    """A template merge whose only failing check is the instance's own tests (gate.Output.own_only): its failing tests
    when each one fails the same way (gate.failure_signatures) on its code before the merge as on the merged code — a
    test of its live data (an undated row in a notes file rolled back six merges in a week, #243), not of the merged
    code — else []. Either run unreadable: [] (the gate's verdict stands)."""
    from . import protected
    failing = set(getattr(test_log, "failing", ()))
    if pre_merge is None or not getattr(test_log, "own_only", False) or not failing:
        return []
    try:
        after = gate.own_tests_failures(root, HOME, env_root=root)
        with protected.copy(pre_merge, SUP_DIR / "protected" / name, name,
                            runner.safe_read_bytes(root, "config.env", b""), instance=root) as tree:
            before = gate.own_tests_failures(tree, HOME, env_root=root, data_root=root)
            before = None if before is None else {k: v.replace(str(tree), str(root)) for k, v in before.items()}
    except Exception as e:   # no answer: the gate's verdict on the merge stands
        log(f"{name}: its own tests could not be compared with its pre-merge code: {type(e).__name__}: {e}")
        return []
    if not after or not before or set(after) != failing:
        return []
    return sorted(failing) if all(before.get(n) == after[n] for n in failing) else []


def _note_update(name: str, root, before: str) -> None:
    """Tell the instance its code changed: a journal note naming the template commits just merged (their
    subjects), committed right after the merge. Without it an instance never learned of an update, and its
    self-model kept describing code it no longer ran (shaft, 2026-10-13: "no embeddings", "every 2 hours")."""
    subjects = git_wt(root, "log", "--no-merges", "--format=%h %s", f"{before}..HEAD").stdout.splitlines()
    if not subjects:
        return
    journal_note(root, "My code was updated",
                 "The operator merged these template changes into my code:\n\n"
                 + "\n".join(f"- {s}" for s in subjects)
                 + "\n\nWhat I believe about my own code (self-model, notes) may now be out of date.")
    commit_state(name, "update", [], root=root)


def cmd_update(names: list[str]) -> int:
    """Merge `template` into instances — only while holding each instance's run lock, so an
    operator update is never mistaken for a change the instance made to itself mid-run.

    Never on uncommitted changes to tracked files: the gate would test code that is not committed, and
    the rollback of a failed merge must undo only the merge (wisp and kiln both had an uncommitted
    config.env while updates ran, 2026-10-13, and the old `reset --hard` would have discarded it).
    An operator's config.env edit is first committed on its own, as a run would (between runs every
    config.env change is the operator's); anything else uncommitted stops the update for the operator.
    Untracked files are safe: the merge refuses to overwrite one and the rollback never touches one.

    A busy instance's update is queued, not refused: the scheduler runs it once the instance is idle and the operator
    has not talked with it for a few minutes (autonomy.in_conversation), before its next wake after that (autonomy.update_jobs). Retrying by hand lost the race to the next cycle, which starts
    as soon as the last one ends (2026-10-25). Every outcome is also logged, since a queued run has no terminal.
    If only held on-code files are dirty, the update stays queued until they settle; wakes continue meanwhile.

    A merge no check of which failed, but one ran out of time, is rolled back and tried again by the scheduler later,
    with more time at each try, update_retry.TRIES in all: under a heavy load an instance's own tests took
    over three times their usual time and it stayed on the old template (2026-12-11)."""
    worst = 0
    for name in names:
        root = instance_root(name)
        try:
            with run_lock(name, wait=False, kind="update"):
                if runner.waiting_replies(name):   # it came as this one started: it would wait minutes for the gate
                    raise Busy(name)
                runner._commit_outside_config(name, root, [])
                runner._commit_outside_drive(name, root)
                dirty = git_wt(root, "status", "--porcelain", "--untracked-files=no").stdout.rstrip()
                if dirty:
                    from . import gate_held
                    if autonomy.scheduler_installed() and gate_held.only_held_dirty(name, root):   # who would run it
                        message = f"{name}: update queued — waiting for held code changes to settle"
                        if update_retry.defer_held(name):
                            log(message)
                        print(message)
                        continue
                set_update_queued(name, False)   # it runs now, whatever comes of it: never retried in a loop
                update_retry.forget_held(name)
                template = git_wt(root, "rev-parse", "template").stdout.strip()
                late = update_retry.late(name, template)   # tries of this merge that ran out of time
                update_retry.forget(name)
                if dirty:
                    _said(f"{name}: uncommitted changes in its worktree, not updated — commit or discard them "
                          f"first (git -C {root} diff):\n{dirty}")
                    worst = max(worst, 1)
                    continue
                before = git_wt(root, "rev-parse", "HEAD").stdout.strip()
                try:   # its own tests run on it again if only they fail the merge (#243)
                    pre_merge = gate.snapshot(root)
                except core.TreeTooBig as e:   # no comparison then: the gate's verdict on the merge stands alone
                    log(f"{name}: no copy of its code before the merge ({e}): a failed gate rolls the merge back")
                    pre_merge = None
                r = git_wt(root, "-c", "user.name=SHAFT supervisor", "-c", "user.email=supervisor@shaft.localhost",
                           "merge", "--no-edit", "-m", f"{name}: merge template (operator update)", "template",
                           check=False)
                if r.returncode != 0 and not _resolve_config_conflict(root):
                    git_wt(root, "merge", "--abort", check=False)
                    _said(f"{name}: merge conflict with template, nothing changed:\n{(r.stdout + r.stderr)[-800:]}")
                    worst = 1
                    continue
                if r.returncode != 0:
                    git_wt(root, "-c", "user.name=SHAFT supervisor", "-c", "user.email=supervisor@shaft.localhost",
                           "commit", "-q", "--no-edit", "-m",
                           f"{name}: merge template (config.env merged key by key, its own settings kept)")
                if "Already up to date" in r.stdout:
                    print(f"{name}: already up to date")
                    continue
                runner.end_warm(name)   # a quiet voice session's process runs the old code: ended (it holds no lock)
                ok, test_log = gate.run_tests(root, HOME, **({"patience": late + 1} if late else {}))
                if getattr(test_log, "refused", False):
                    from .runner import RunRefused, _refused
                    # HEAD is approved code at the next launch. Uncommit the untested merge, keeping its files.
                    undo = git_wt(root, "reset", "-q", "--mixed", before, check=False)
                    why = test_log.why
                    if undo.returncode:
                        why += f"; could not uncommit the untested merge: {undo.stderr.strip()}"
                    worst = _refused(name, RunRefused(why))
                    continue
                # Deploy can still have the previous release's gate module loaded.
                if not ok and getattr(test_log, "shared_only", False):
                    failures = gate.failing_tests(test_log) if test_log.waits else test_log.failing
                    names_failed = [line.partition(": ")[2] for line in failures]
                    if test_log.waits:
                        reason = "the shared SHAFT tests ran out of time on this Mac, and they do not read the instance"
                    else:
                        count = len(names_failed)
                        tests = f"{count} shared SHAFT tests fail" if count else "the shared SHAFT tests fail"
                        if count == 1:
                            tests = "1 shared SHAFT test fails"
                        reason = f"{tests} on this Mac, and they do not read the instance"
                    if names_failed:
                        reason += ": " + ", ".join(names_failed)
                    log_line = test_log.rsplit("\n", 1)[-1]
                    _said(f"{name}: merged template kept: {reason}. {log_line}")
                    ok = True
                if not ok and (unrelated := _fails_without_merge(name, root, pre_merge, test_log)):
                    log(f"{name}: merged template kept: its own tests {', '.join(unrelated)} fail on its code before "
                        "the merge too, so not because of it")
                    journal_note(root, "Supervisor: template merged with my own tests failing",
                                 "The operator's template update was merged although my own tests fail, because they "
                                 "fail the same way on my code before the merge (they read my live data, not the "
                                 "merged code):\n" + "\n".join(f"- {n}" for n in unrelated))
                    ok = True
                if not ok:
                    checks = "; ".join(getattr(test_log, "failed_checks", ())) or getattr(test_log, "why", "")
                    checks = checks.replace("that read my code", "that read the instance").replace(
                        "my own tests", "the instance's own tests")
                    diagnosis = f"{checks}; " if checks else ""
                    names_failed = getattr(test_log, "failing", ()) or gate.failing_tests(test_log)
                    detail = "\n".join([*names_failed, test_log[-800:]])
                    # --keep, not --hard: it undoes only the merge and refuses rather than discard a file
                    # that something changed while the gate ran.
                    undo = git_wt(root, "reset", "-q", "--keep", before, check=False)
                    if undo.returncode != 0:
                        _said(f"{name}: {diagnosis}merged template failed the gate and could not roll back — "
                              "a merged file changed while the gate ran, so it is still at the merge "
                              f"({git_wt(root, 'rev-parse', '--short', 'HEAD').stdout.strip()}); undo it with "
                              f"`git -C {root} reset --keep {before[:12]}` once the change is saved.\n"
                              f"git said: {undo.stderr.strip()}\n{detail}")
                    elif getattr(test_log, "late", False) and late + 1 < update_retry.TRIES \
                            and autonomy.scheduler_installed():
                        at = datetime.fromtimestamp(update_retry.wait(name, template, late + 1))
                        _said(f"{name}: {diagnosis}no check failed. The template merge is rolled back, and the "
                              f"scheduler tries it again at {at:%H:%M} with more time (try {late + 2} of {update_retry.TRIES})")
                        continue
                    else:
                        _said(f"{name}: {diagnosis}merged template failed the gate; rolled back:\n{detail}")
                    worst = 1
                    continue
                _note_update(name, root, before)
                log(f"{name}: updated from template")
                print(f"{name}: updated from template ({git_wt(root, 'rev-parse', '--short', 'HEAD').stdout.strip()})")
        except Busy:
            if not autonomy.scheduler_installed():
                print(f"{name} is busy ({busy_with(name)}); update it when it is idle.")
                worst = max(worst, 3)
                continue
            set_update_queued(name, True)
            log(f"{name}: update queued — busy ({busy_with(name)})")
            print(f"{name} is busy ({busy_with(name)}): update queued. The scheduler runs it once {name} is "
                  f"idle and you have not talked with it for 5 minutes (30 at most); the outcome is in the supervisor log and `shaft status`.")
    return worst


def _said(text: str) -> None:
    """An update's outcome, on the terminal and (its first line) in the supervisor log."""
    print(text)
    log(text.splitlines()[0])


def cmd_setup() -> int:
    """Recreate missing worktrees from branches — e.g. after a fresh clone — and install the push guard.
    A failing git (not a repository, no identity) says so and returns 1, never a traceback."""
    try:
        return _setup()
    except subprocess.CalledProcessError as e:
        print(f"setup failed: {(e.stderr or e.stdout or str(e)).strip()}", file=sys.stderr)
        return 1


def _setup() -> int:
    branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads/template",
                   "refs/heads/instance/").stdout.split()
    remote = git("for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/template",
                 "refs/remotes/origin/instance/").stdout.split()
    for ref in remote:
        local = ref.removeprefix("origin/")
        if local not in branches:
            git("branch", "-q", "--track", local, ref)
            branches.append(local)
    git("worktree", "prune")
    for branch in sorted(branches):
        path = TEMPLATE if branch == "template" else INSTANCES / branch.removeprefix("instance/")
        if (path / ".git").exists():
            print(f"ok      {branch:24} {path.relative_to(PROJECT)}")
            continue
        path.parent.mkdir(exist_ok=True)
        git("worktree", "add", "-q", str(path), branch)
        print(f"created {branch:24} {path.relative_to(PROJECT)}")
    # A fresh clone has no hooks: until `shaft mind guard` ran, nothing stopped `git push --all` from publishing the
    # instance branches, whose history holds the minds of the past.
    try:
        print(f"guarded {mind.guard_project()}: instance/* branches are refused on push")
    except mind.MindError as e:
        print(f"worktrees ready, but the push guard is not installed: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_status(names: list[str]) -> int:
    pending = messages.pending()
    questions = [m for m in pending if m["kind"] == "question"]
    print(f"SHAFT supervisor · {len(names)} instance(s) · "
          f"{'ALL PAUSED' if (SUP_DIR / 'paused').exists() else 'running'} · "
          f"operator inbox: {len(questions)} question(s), {len(pending) - len(questions)} note(s)")
    if (line := autonomy.drain_line()):
        print(line)
    today = date.today().isoformat()
    for name in names:
        root = INSTANCES / name
        calls = errors = tokens = 0
        for line in jsonl_lines(safe_read(root, "logs/llm_usage.jsonl", "", errors="replace")):   # never via a link
            rec = json.loads(line)
            if rec["ts"].startswith(today):
                calls, errors = calls + 1, errors + bool(rec.get("error"))
                tokens += rec.get("completion_tokens") or 0
        entries = journal_entries(root)
        js = metrics.judgments_for_stats(name)
        rate = (sum(metrics.SCORE[j["criterion_met"]] for j in js) / len(js)) if js else None
        rated = [v for v in map(metrics.cycle_value, js) if v is not None]
        worth = metrics.mean_value(metrics.valued(js)[-20:])
        try:
            last_self = mind.log(name, "-1", "--format=%cr", "--", "self/self.md").strip() or "never"
        except mind.MindError:
            last_self = f"unknown: no mind store (shaft mind cutover {name})"
        convs = runner.open_conversations(name)
        from .core import disabled_tools
        tools_off = disabled_tools(name)
        queued, retry = update_queued(name), (update_retry.read(name) or {}).get("at")
        flags = [f for f, on in (("paused", paused(name)), ("busy", is_busy(name)),
                                 (f"update queued since {(queued or '')[11:16]}", queued),
                                 (f"update tried again at {datetime.fromtimestamp(retry or 0):%H:%M}", retry),
                                 (f"{len(convs)} conversation(s) open", convs)) if on]
        print(f"\n■ {name}{' (' + ', '.join(flags) + ')' if flags else ''}  ·  branch instance/{name}")
        print(f"  journal     {len(entries)} entries · self-model last changed {last_self}")
        print(f"  judged      {len(js)} cycles" + (f" · success {rate:.0%}" if rate is not None else "")
              + (f" · achieved difficulty {5 * sum(rated[-20:]) / len(rated[-20:]):.1f}/5 (last {len(rated[-20:])})"
                 if rated else "")
              + (f" · value {worth:.1f}/5 (last {len(metrics.valued(js)[-20:])})" if worth is not None else ""))
        print("  " + metrics.delivery_line(metrics.valued(js)[-20:]))
        for line in metrics.self_audit_lines(js):
            print("  " + line)
        print(f"  LLM today   {calls} calls · {tokens} completion tokens · {errors} errors")
        print(f"  versions    {version.describe(name)}")
        if tools_off:
            print(f"  tools off   {', '.join(sorted(tools_off))} (shaft tools {name} on <tool>)")
        from .core import shared_folders, shared_writable, write_refused
        writable = {label for label in shared_writable(name) if not write_refused(shared_folders(name).get(label, ""))}
        for label, folder in shared_folders(name).items():
            print(f"  {'may change ' if label in writable else 'may read   '} {folder} as shared/{label}/{'' if folder.is_dir() else ' (MISSING: left out of its runs)'} "
                  f"(shaft share {name} off {label})")
        from .core import calendar_grants, gdocs_grants, gdrive_grants, gchat_grants, mail_grants, messenger_grants
        if (grants := mail_grants(name)):
            labels = ", ".join(g["account"] + "/" + g["label"] + (" [drafts]" if g.get("draft") else "")
                               for g in grants)
            print(f"  mail        {labels} (shaft mail {name} off)")
        if (grants := gdrive_grants(name)):
            print(f"  gdrive      {', '.join(g['account'] + ' (' + g['reach'] + ')' for g in grants)} (shaft gdrive {name} off)")
        if (grants := gdocs_grants(name)):
            print(f"  gdocs       {len(grants)} (shaft gdocs {name} off)")
        if (grants := gchat_grants(name)):
            print(f"  gchat       {', '.join(g['account'] for g in grants)} (shaft gchat {name} off)")
        if messenger_grants(name):
            print(f"  messenger   {_messenger_line(name)} (shaft messenger {name} off)")
        if (grants := calendar_grants(name)):
            print(f"  calendar    {'; '.join(g['account'] + '/' + g['name'] for g in grants)} (shaft calendar {name} off)")
        from .core import claude_notes
        if claude_notes(name):
            print(f"  claude      takes notes from your Claude sessions (shaft claude-notes {name} off)")
        from .core import reminders_enabled
        if reminders_enabled(name):
            print(f"  reminders   may set reminders shown in your apps (shaft reminders {name} off)")
        from .core import event_threads_enabled, plan_fallback, wake_on_messages
        if event_threads_enabled(name):
            print(f"  events      prepares a thread for each relevant calendar event (shaft event-threads {name} off)")
        if wake_on_messages(name):
            print(f"  messages    wakes on messages from other instances at interval 0 (shaft wake-on-messages {name} off)")
        if not plan_fallback(name):
            print(f"  plan        fallback off (shaft plan-fallback {name} on)")
        if actions.asks_first(name):
            print(f"  ask-first   asks before actions that are hard to undo (shaft ask-first {name} off)")
        from .core import location_enabled
        if location_enabled(name):
            print(f"  location    sees where you are, as your iPhone and Mac share it (shaft location {name} off)")
        from .core import apple_reminders_grants
        if apple_reminders_grants(name):
            print(f"  Apple Reminders  " + ", ".join(g["name"] for g in apple_reminders_grants(name)))
        from .core import remarkable_enabled
        if remarkable_enabled(name):
            print(f"  remarkable  sends documents to your reMarkable and reads your notes (shaft remarkable {name} off)")
        if entries:
            lines = entries[-1].splitlines()
            print("  latest:     " + lines[0].lstrip("# "))
            for line in lines[1:8]:
                print("    " + line[:160])
            if len(lines) > 8:
                print("    …")
    return 0


def cmd_listen(action: str, force: bool = False) -> int:
    """`shaft listen on` makes or updates the worker's environment first (listen_setup: the app's uv, pinned engines,
    an ffmpeg of its own), then installs the service and queues again the meetings that failed only for want of it.
    A plist pointing at a missing .venv-listen used to leave every meeting queued with no word (issue #58)."""
    from . import listen_pipeline, listen_setup, meetings
    if action == "on":
        try:
            for line in listen_setup.setup():
                print(line)
        except RuntimeError as e:   # SetupFailed, or no uv (pyenv.uv_binary says which install it is and the fix)
            print(f"shaft listen on: {e}", file=sys.stderr)
            return 1
        # The guard ran before setup; a worker idle then may have taken a meeting while uv worked (review 2026-11-28).
        if refused := actions.cli_guard("listen", "on", force):
            print(f"{refused}\nThe environment is ready; run `shaft listen on` again to restart the worker.",
                  file=sys.stderr)
            return 1
        if not core.secrets_env().get("HF_TOKEN"):
            print("HF_TOKEN is not set: uploaded meetings wait, marked failed with that reason, until you accept the "
                  "diarisation model's conditions, run `shaft secrets set HF_TOKEN` and `shaft listen on` again "
                  "(docs/meetings.md)", file=sys.stderr)
    code = autonomy.service("listen", action)
    if action == "status":
        try:
            ffmpeg = listen_pipeline.ffmpeg()
        except listen_pipeline.FfmpegMissing as e:
            ffmpeg = str(e)
        print(f"environment      {listen_setup.VENV} · "
              + ("ready" if listen_setup.python().exists() else "missing (`shaft listen on` makes it)"))
        print(f"ffmpeg           {ffmpeg}")
    if action == "on" and code == 0 and (ids := meetings.requeue_waiting()):
        print(f"queued again: {', '.join(ids)}")
    return code


def cmd_alerts(action: str | None, ids: list[str]) -> int:
    """The control panel's open alerts (panel.extras, as shaft top and the web UI show them), or dismiss some."""
    from . import dashboard, panel
    if action == "dismiss":
        if not ids:
            print("dismiss which? shaft alerts lists the ids")
            return 1
        panel.dismiss(ids)
        print(f"dismissed {len(ids)} alert(s)")
        return 0
    snap = panel.extras({"instances": [], "services": dashboard.services()})
    for a in snap.get("alerts") or []:
        print(f"{a['id']}  {a['text']}")
    if not snap.get("alerts"):
        print("no open alerts")
    return 0


def cmd_limits(name: str | None, limit: str | None, value: str | None) -> int:
    """Show the wake interval and show or set the operator's daily cloud and consult caps for an instance."""
    from . import autonomy, cloudllm, consult
    from .core import _update_tool_settings
    if limit and not (name and value):
        print("usage: shaft limits <name> cloud-cap <dollars>|off "
              "· shaft limits <name> consult-cap <dollars>|off",
              file=sys.stderr)
        return 2
    if limit:
        instance_root(name)
        key = {"cloud-cap": "cloud_daily_usd", "consult-cap": "consult_daily_usd"}[limit]
        from .core import limit_value
        try:
            new = limit_value(limit, value)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        _update_tool_settings(name, **{key: new})
        log(f"{name}: {limit} set to {value} by the operator")
    for n in ([name] if name else instance_names()):
        interval = autonomy.wake_interval(n)
        cap = cloudllm.daily_cap(n)
        print(f"{n}: wakes every {int(interval.total_seconds() // 60) if interval else 'never'} min"
              f" · cloud cap ${cap:.2f}"
              f"{' (yours)' if cap != cloudllm.DAILY_USD else ' (default)'} · spent today ${cloudllm.spent_today(n):.2f}"
              f" · consult cap ${consult.daily_cap(n):.2f}"
              f"{' (yours)' if consult.daily_cap(n) != consult.DAILY_USD else ' (default)'}"
              f" · consult spent today ${consult.spent_today(n):.2f}")
    return 0


def cmd_jobs(name: str | None, action: str | None) -> int:
    """Scheduled jobs: an instance's own plugins, run on the timer their manifest declares."""
    from . import jobs
    if action and not name:
        print("usage: shaft jobs <name> on|off", file=sys.stderr)
        return 2
    if action:
        instance_root(name)
        jobs.set_jobs_off(name, action == "off")
        log(f"{name}: scheduled jobs switched {action} by the operator")
    for n in ([name] if name else instance_names()):
        print(jobs.describe(n))
    return 0


def cmd_tools(name: str, action: str | None, tool: str | None) -> int:
    from .broker import SPECS
    from .core import disabled_tools, set_tool
    instance_root(name)
    if action:
        if tool not in SPECS:
            print(f"unknown tool {tool!r}; supervisor tools: {', '.join(sorted(SPECS))}", file=sys.stderr)
            return 2
        set_tool(name, tool, action == "on")
        log(f"{name}: supervisor tool {tool} switched {action} by the operator")
    off = disabled_tools(name)
    for t in sorted(SPECS):
        print(f"{t:18} {'off' if t in off else 'on'}")
    if action:
        print(f"(takes effect from {name}'s next run or conversation)")
    return 0


def cmd_channel(name: str, value: str | None) -> int:
    """Where this instance's messages to you alert you: auto (where you last wrote
    to it), web or telegram. An open conversation's channel comes first either way."""
    from . import channel
    instance_root(name)
    if value:
        channel.set_preference(name, value)
        log(f"{name}: operator channel set to {value} by the operator")
    print(channel.describe(name))
    return 0


def cmd_urgent_alerts(name: str, action: str | None, value: list[str], as_json: bool = False) -> int:
    from . import urgent_alerts

    def fail(code, message, status=1):
        if as_json:
            print(json.dumps({"ok": False, "code": code, "error": message}))
        else:
            print(f"refused: {message}", file=sys.stderr)
        return status

    try:
        instance_root(name)
    except SystemExit as e:
        if not as_json:
            raise
        return fail("not_found", str(e))
    try:
        if action == "cancel":
            if len(value) != 1 or not urgent_alerts.ID.fullmatch(value[0]):
                return fail("bad_request", f"which alert? e.g. shaft alerts {name} cancel u1", 2)
            urgent_alerts.end(name, value[0], "operator")
        elif action not in (None, "list") or value:
            return fail("bad_request", "use list or cancel ID", 2)
    except urgent_alerts.Missing as e:
        return fail("not_found", str(e))
    except ValueError as e:
        return fail("refused", str(e))
    data = urgent_alerts.snapshot(name)
    if as_json:
        print(json.dumps({"ok": True, **data}))
    else:
        for row in data["alerts"] + data["ended"]:
            print(f"{row['id']}: {row['event']}; words: {', '.join(row['words'])}; until {row['expires_at']}; "
                  f"{row['sent_count']} sent" + (f"; ended: {row['ended_by']}" if row["ended_by"] else ""))
        print(urgent_alerts.device_line())
    return 0


def cmd_orders(name: str, action: str | None, value: list[str], via: str = "cli", as_json: bool = False) -> int:
    """List orders and refusal counts, add an operator order, or drop any order by id."""
    from . import orders, superseded

    def fail(code, message, status=1):
        if as_json:
            print(json.dumps({"ok": False, "code": code, "error": message}))
        else:
            print(f"refused: {message}", file=sys.stderr)
        return status

    try:
        root = instance_root(name)
    except SystemExit as e:
        if not as_json:
            raise
        return fail("not_found", str(e))
    try:
        if action == "add":
            try:
                text = orders.clean(" ".join(value))
            except ValueError as e:
                return fail("bad_request", str(e), 2)
            previous = orders.in_force(orders.listing(name), text)
            order, new = orders.add(name, text, "operator", via, takeover=not as_json)
            if new:
                log(f"{name}: standing order {order['id']} added by the operator ({via}): {order['text'][:200]}")
            action_text = "took over" if new and previous else "added" if new else "already in force:"
            if not as_json:
                print(f"{action_text} {orders.line(order)}")
        elif action == "drop":
            if len(value) != 1 or not orders.ID.fullmatch(value[0]):
                return fail("bad_request", f"which order? e.g. shaft orders {name} drop o3", 2)
            order = orders.drop(name, value[0], by="operator", source=via)
            log(f"{name}: standing order {order['id']} dropped by the operator ({via}): {order['text'][:200]}")
            if not as_json:
                print(f"dropped {order['id']}: {order['text']}")
    except orders.Missing as e:
        return fail("not_found", str(e))
    except ValueError as e:
        return fail("refused", str(e))
    if as_json:
        print(json.dumps({"ok": True, **orders.snapshot(name)}))
        return 0
    if action in ("add", "drop"):
        return 0
    every = orders.listing(name, dropped=True)
    counts = orders.violations(name)
    for o in every:
        state = f"dropped {o['dropped_at'][:16].replace('T', ' ')}" if o.get("dropped_at") else "in force"
        print(f"{o['id']:5} {state:22} by {o['by']:8} {o['added_at'][:16].replace('T', ' ')}"
              + (f" ({o['source']})" if o.get("source") else "") + f": {o['text']}"
              + f" ({counts.get(o['id'], 0)} message(s)/action(s) refused)")
        if o.get("dropped_at"):
            print(f"  dropped by {o.get('dropped_by') or 'operator'}"
                  + (f" because you asked: «{o['asked']}»" if o.get("asked") else "")
                  + (f"; replaced by {o['replaced_by']}" if o.get("replaced_by") else ""))
    for c in orders.corrections(name, root):
        print(f"{c['id']} still checked on its messages to you ({c['passes']} of {orders.CORRECTION_PASSES} passed): "
              f"{c['what_operator_said']}")
    for s in superseded.history(name)[:20]:
        print(f"{s['id']} did not hold for {s['covers'] or 'one action'} ({s['tool']}, {s['at'][:16].replace('T', ' ')}): "
              f"you wrote «{s['words']}» on {s['said_at'][:16].replace('T', ' ')}")
    if not every:
        print(f"{name} has no standing orders")
    return 0


def _print_cloud(now: dict) -> None:
    """What a cloud login does, before the operator approves it or picks its devices."""
    print(f"servers: {', '.join(now['servers'])}, over the internet only")
    for a in now["actions"]:
        print(f"  {a['kind']} {a['name']}: {a['about']}\n    sends {a['sends']}"
              + ("\n    called a read, but what it sends may do more than ask: check it" if a["unsure"] else ""))
    print("what else is sent, and how:")
    for line in now["wire"]:
        print(f"  {line}")


def cmd_secret(args) -> int:
    """Give an instance a key without it passing through a conversation (and so through transcripts, journal
    write-ups and, for a cloud-brained instance, the provider's prompt)."""
    from .core import (GoogleKeyRefused, KeyExists, KeyStoreUnreadable, UnsafePath, SECRET_NAME_RE,
                       delete_secret, describe_key, is_google_key, read_secrets, store_secret, validate_secret)
    from . import accounts, cloud, logins

    def fail(code, message, status=1):
        if args.json:
            print(json.dumps({"ok": False, "code": code, "error": message}))
        else:
            print(message, file=sys.stderr)
        return status

    def listing(warning=None):
        store = read_secrets(root, strict=True)
        if args.json:
            def account_row(k, entry):
                row = accounts.shown(entry)
                return {"name": k, "kind": "account", "address": row["username"], "hosts": row["hosts"],
                        "header": "Authorization", "scheme": "Bearer", "created": row["created"],
                        "account": {"state": row["state"]}}

            print(json.dumps({"ok": True, **({"warning": warning} if warning else {}), "keys": [
                account_row(k, e) if accounts.is_account(e) else
                {"name": k, "kind": "google" if is_google_key(e) else "login" if logins.is_login(e) else "key",
                 "hosts": e.get("hosts", []),
                 "header": e.get("header", "Authorization"), "scheme": e.get("scheme", "Bearer"),
                 "address": e.get("address") if is_google_key(e) else e.get("username") if logins.is_login(e) else None,
                 **({"login": logins.shown(e)} if logins.is_login(e) else {}),
                 "created": e.get("created") if isinstance(e.get("created"), str) else None}
                for k, e in sorted(store.items())]}))
        else:
            for k, e in sorted(store.items()):
                print(describe_key(k, e))
            if not store:
                print(f"{args.name} has no keys")
        return 0

    def trouble(e):
        """A sign-in that did not work: kept as the login's problem, or said once when nothing is wrong with it."""
        if not args.json:
            print("saved, but " * (args.action == "login") + str(e), file=sys.stderr)
            return 1
        kept = (read_secrets(root).get(args.key) or {}).get("problem")
        return listing(None if kept and not isinstance(e, (logins.NoAnswer, logins.TooSoon, cloud.Unavailable)) else str(e))

    def signed_in(enter):
        """Sign in now, so a wrong value shows here and not in the instance's next run."""
        try:
            enter()
            if on_cloud := bool(cloud.live(read_secrets(root).get(args.key))):
                cloud.ready(args.name, root, args.key)
            else:
                logins.session(args.name, root, args.key)
        except (logins.NotReady, cloud.Unavailable) as e:
            return trouble(e)
        if args.json:
            return listing()
        if on_cloud:
            print(f"stored: now choose the devices, with shaft secret {args.name} devices {args.key}")
            return 0
        print(f"stored: {args.name} can use it as http_request(auth={args.key!r}); it never sees the password")
        return 0

    def code_step(send, ask):
        """The one-time code of a login: `send` has the service send one; `ask` reads it from the terminal."""
        import getpass
        try:
            if send:
                logins.send_code(args.name, root, args.key)
                log(f"{args.name}: operator asked for a code for its login {args.key}")
                if ask:
                    print("the service has sent you a code")
            if not ask:
                return listing() if args.json else 0
            sends = logins.shown(read_secrets(root).get(args.key) or {}).get("code", {}).get("sends")
            try:
                typed = getpass.getpass("code (not echoed" + ("; blank asks for a new one" if sends else "") + "): ").strip()
            except EOFError:
                return fail("bad_request", f"no code entered: shaft secret {args.name} code {args.key} asks again")
            if not typed and sends:
                return code_step(True, True)
        except (logins.NotReady, cloud.Unavailable) as e:
            return trouble(e)
        return signed_in(lambda: logins.enter_code(args.name, root, args.key, typed))

    try:
        root = instance_root(args.name)
    except SystemExit as e:
        if not args.json:
            raise
        return fail("not_found", str(e))
    try:
        if args.action == "list":
            return listing()
        if not args.key:
            return fail("bad_request", "A valid key name is required.", 2)
        if args.action in ("account", "show"):
            if not SECRET_NAME_RE.fullmatch(args.key) or args.address:
                return fail("bad_request", "Give only a valid key name.", 2)
            if args.action == "show":
                if args.json or not sys.stdout.isatty():
                    return fail("bad_request", "Show requires a terminal and no --json.", 2)
                entry = accounts.get(root, args.key)
                if entry is None:
                    return fail("not_found", "There is no account with that name.")
                log(f"{args.name}: operator showed the password for its account {args.key}")
                print(entry["password"])
                return 0
            try:
                typed = json.load(sys.stdin)
                if not isinstance(typed, dict) or set(typed) - {"username", "password"} or not all(
                        isinstance(v, str) for v in typed.values()):
                    raise ValueError
            except ValueError:
                return fail("bad_request", "An account change takes username and password as JSON on stdin.", 2)
            try:
                accounts.change(root, args.key, **typed)
            except KeyError:
                return fail("not_found", "There is no account with that name.")
            log(f"{args.name}: operator saved its account {args.key}")
            if args.json:
                return listing()
            print(f"saved account {args.key}")
            return 0
        if args.action == "delete":
            if args.json and not SECRET_NAME_RE.fullmatch(args.key):
                return fail("bad_request", "A valid key name is required.", 2)
            if not delete_secret(root, args.key):
                if args.json:
                    return fail("not_found", f"{args.name} has no key {args.key}.")
                print(f"{args.name} has no key {args.key}")
                return 1
            if args.json:
                return listing()
            print(f"deleted {args.name}'s key {args.key}")
            return 0
        if args.action == "google":
            return _secret_google(args, root)
        import getpass
        if args.action == "login":
            entry = read_secrets(root, strict=True).get(args.key)
            if not logins.is_login(entry):
                return fail("not_found", f"{args.name} has asked for no login named {args.key}.")
            asked = logins.shown(entry)
            approved = args.digest or asked["digest"]
            if args.json and asked.get("cloud") and not args.cloud:   # an older app cannot show what it would approve
                return fail("refused", "This login is for cloud devices: update the SHAFT app to read what it does before "
                                       "you approve it.")
            if args.json and asked.get("account") and not args.account:
                return fail("refused", "This login uses a saved account: update the SHAFT app to read which one before "
                                       "you approve it.")
            if sys.stdin.isatty():
                print(f"{args.name}'s login {args.key} would send, only to {', '.join(asked['hosts'])}:")
                for line in asked["uses"]:
                    print(f"  {line}" + (f", to {asked['url']}" if asked["url"] and ", to http" not in line else ""))
                if asked.get("cloud"):
                    _print_cloud(asked["cloud"])
                if asked.get("account"):         # nothing to type: without this question, reading it would approve it
                    saved = accounts.get(root, asked["account"])
                    print(f"It sends the user name and password of the saved account {asked['account']}"
                          + (f", allowed on {', '.join(saved['hosts'])}." if saved else ", which is gone."))
                    if input("Approve? [y/N] ").strip().lower() not in ("y", "yes"):
                        print("nothing approved")
                        return 1
                keep = "; blank keeps the one stored" if entry.get("recipe") else ""
                typed = {"username": input(f"user name{keep}: ") if "username" in asked["needs"] else "",
                         "password": getpass.getpass(f"password (not echoed{keep}): ") if "password" in asked["needs"] else ""}
            else:
                try:
                    typed = json.loads(sys.stdin.read())
                    if not isinstance(typed, dict) or set(typed) - {"username", "password"}:
                        raise ValueError
                except ValueError:
                    return fail("bad_request", "A login takes username and password, as JSON on stdin.", 2)
            try:
                logins.fill(root, args.key, typed.get("username"), typed.get("password"), approved)
            except KeyError:                     # deleted while he typed
                return fail("not_found", f"{args.name} has asked for no login named {args.key}.")
            log(f"{args.name}: operator filled in its login {args.key} for {', '.join(asked['hosts'])}")
            if asked.get("code"):                # the digest just approved covers it
                return code_step(asked["code"]["sends"], sys.stdin.isatty())
            return signed_in(lambda: None)
        if args.action == "code":
            entry = read_secrets(root, strict=True).get(args.key)
            if not logins.is_login(entry) or not logins.sound(entry) or not entry.get("recipe") \
                    or not logins.by_code(entry["recipe"]):
                return fail("not_found", f"{args.name} has no login named {args.key} that takes a code.")
            if sys.stdin.isatty():
                return code_step(False, True)
            try:
                typed = json.loads(sys.stdin.read())
                if not isinstance(typed, dict) or set(typed) - {"code"}:
                    raise ValueError
            except ValueError:
                return fail("bad_request", "A code is JSON on stdin: {\"code\": \"…\"}, or {} to ask for one.", 2)
            if "code" not in typed:
                return code_step(True, False)
            return signed_in(lambda: logins.enter_code(args.name, root, args.key, typed["code"]))
        if args.action == "devices":
            entry = read_secrets(root, strict=True).get(args.key)
            if not cloud.live(entry):
                return fail("not_found", f"{args.name} has no approved cloud login named {args.key}.")
            if args.allow is None:
                if args.commands:
                    return fail("bad_request", "--commands goes with --allow.", 2)
                warning = None
                try:
                    cloud.ready(args.name, root, args.key, look=True)
                except (logins.NotReady, cloud.Unavailable) as e:
                    warning = str(e)
                if args.json:
                    return listing(warning)
                if warning:
                    print(warning, file=sys.stderr)
                now = cloud.shown(read_secrets(root)[args.key])
                if not now:
                    return fail("not_found", f"{args.name} has no approved cloud login named {args.key}.")
                _print_cloud(now)
                for d in now["devices"]:
                    print(f"[{'x' if d['allowed'] else ' '}] {d['id']}  {d['name']}")
                print(f"commands: {'allowed' if now['commands'] else 'not allowed'}")
                return 1 if warning else 0
            ids = [] if args.allow.strip() in ("", "none") else [i.strip() for i in args.allow.split(",") if i.strip()]
            try:
                cloud.set_grant(root, args.key, ids, args.commands == "on", args.digest or logins.digest(entry["recipe"]))
            except KeyError:
                return fail("not_found", f"{args.name} has no approved cloud login named {args.key}.")
            log(f"{args.name}: operator allowed {len(ids)} device{'s' * (len(ids) != 1)} of its login {args.key}, commands "
                f"{'on' if args.commands == 'on' else 'off'}")
            if args.json:
                return listing()
            print(f"{args.name} may use {', '.join(ids) or 'no device'} of {args.key}, "
                  + ("commands too" if args.commands == "on" else "to read only"))
            return 0
        value = getpass.getpass(f"value for {args.name}'s key {args.key} (not echoed): ") if sys.stdin.isatty() \
            else sys.stdin.read().removesuffix("\n").removesuffix("\r")
        value, hosts = validate_secret(args.key, value, args.hosts.split(","), args.header, args.scheme)
        store_secret(root, args.key, value, hosts, args.header, args.scheme,
                     refuse_existing=args.refuse_existing, protect_google=args.protect_google)
        shown_hosts = ",".join(hosts)
        log(f"{args.name}: operator gave it a key named {args.key} for {shown_hosts}")
        if args.json:
            return listing()
        print(f"stored: {args.name} can use it as http_request(auth={args.key!r}) to {shown_hosts}; it never sees the value")
        return 0
    except KeyExists as e:
        return fail("exists", str(e))
    except logins.Changed as e:
        return fail("changed", str(e))
    except (KeyStoreUnreadable, GoogleKeyRefused) as e:
        return fail("refused", str(e))
    except (OSError, UnsafePath):
        return fail("refused", "Cannot access the key store.")
    except ValueError as e:
        return fail("bad_request", str(e), 2)


def _secret_google(args, root) -> int:
    """`shaft secret <name> google <key> <address> --client <c> [--scope gmail.modify|drive]`: the instance's own
    Google account, signed in by the operator in the browser; the broker
    refreshes it per run."""
    from . import google
    from .core import secrets_env, store_google_key
    env = secrets_env()
    clients = sorted({k[len("GMAIL_"):-len("_CLIENT_ID")].lower().replace("_", "-") for k in env
                      if k.startswith("GMAIL_") and k.endswith("_CLIENT_ID")})
    if not (args.address and args.client):
        print(f"usage: shaft secret {args.name} google <key> <address> --client <name> [--scope "
              f"{'|'.join(google.KEY_SCOPES)}] (e.g. shaft secret tundra google drive assistant@example.com --client "
              f"personal --scope drive); the OAuth clients in .env: {', '.join(clients) or 'none'}", file=sys.stderr)
        return 2
    try:
        data = google.instance_key_login(args.address, args.client, args.scope, env)
        if args.hosts:
            data["hosts"] = args.hosts.split(",")
        store_google_key(root, args.key, data)
    except (google.AccountError, ValueError) as e:
        print(e, file=sys.stderr)
        return 2
    hosts = ", ".join(sorted({h.strip().lower() for h in data["hosts"]}))
    log(f"{args.name}: operator gave it a Google key named {args.key} for {data['address']} ({args.scope}, client "
        f"{data['client']}) for {hosts}")
    print(f"stored: {args.name} can use {data['address']} ({args.scope}) as http_request(auth={args.key!r}) to "
          f"{hosts}; the supervisor refreshes it, and {args.name} never sees a token")
    return 0


def cmd_share(name: str, folders: list[str], write: bool | None = None) -> int:
    """The operator's folders an instance may read, and change with --write, each seen by it as shared/<label>/:
    `shaft share <name> [--write|--read-only] <folder>…` adds (or sets it for one already shared), `shaft share <name> off [<folder or label>]` removes one, or every one."""
    from .core import add_shared_folder, remove_shared_folder, shared_folders, shared_writable, write_refused
    instance_root(name)
    try:
        if write is not None and (not folders or folders[0] == "off"):
            raise ValueError("--write and --read-only go with the folders to share")
        if folders[:1] == ["off"]:
            if len(folders) > 2:
                raise ValueError("off takes one folder (its path or its shared/ label), or none for all")
            for path in remove_shared_folder(name, folders[1] if len(folders) == 2 else None):
                log(f"{name}: shared folder {path} removed by the operator")
        else:
            for folder in folders:
                mode = {None: "", True: " for reading and writing", False: " read-only"}[write]
                log(f"{name}: shared folder {add_shared_folder(name, folder, write)} added by the operator{mode}")
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    current, writable = shared_folders(name), shared_writable(name)
    for label, path in current.items():
        why = write_refused(path) if label in writable else None
        print(f"{name} may read {path} as shared/{label}/ (read-only{' for now: ' + why if why else ''})"
              if why or label not in writable else f"{name} may read and change {path} as shared/{label}/")
    if not current:
        print(f"{name} has no shared folder")
    if folders:
        print(f"(takes effect from {name}'s next run or conversation)")
    return 0


def cmd_google(action: str | None, alias: str | None, address: str | None, client: str = "",
               as_json: bool = False) -> int:
    """The operator's Google accounts, shared by mail, calendar, Drive and Chat: keep an OAuth client from the JSON
    Google Cloud downloads, log one in (one consent), list them with their clients and granted scopes, or move the
    account files out of the old mail folder."""
    from . import google
    from .core import secrets_env
    if as_json and action not in ("client", "login"):
        print("shaft google" + (f" {action}" if action else "") + " has no --json (only client and login)",
              file=sys.stderr)
        return 2
    if action == "client":
        return _google_client(alias, as_json)
    if action == "login" and as_json:
        return _google_login_json(alias, address, client)
    if action == "login":
        if not (alias and address):
            print("usage: shaft google login <alias> <address> [--client <name>]  (e.g. shaft google login work "
                  "operator@work.example; the client defaults to the alias: GMAIL_<CLIENT>_CLIENT_ID/_SECRET in .env)",
                  file=sys.stderr)
            return 2
        try:
            saved = google.login(alias, address, secrets_env(), client=client)
        except google.AccountError as e:
            print(e, file=sys.stderr)
            return 2
        got = google.scope_text(saved)
        log(f"Google account {alias} logged in as {saved['address']} (client {saved['client']}, granted {got}) by the "
            "operator")
        print(f"logged in: Google account {alias} is {saved['address']} (mail, calendar, Drive and Chat; client {saved['client']}). "
              f"Granted: {got}.")
        missing = [google.SCOPE_NAMES[s] for s in google.SCOPES
                   if s not in google.LATER_SCOPES and s not in google.scopes(saved)]
        for s, needs in google.LATER_SCOPES.items():
            if s not in google.scopes(saved):
                print(needs + google.missing_scope_message(alias, saved, s), file=sys.stderr)
        if missing:
            print(f"NOT granted: {', '.join(missing)} (unticked on Google's consent page, or not on the app's Data "
                  f"Access list): the tools that need it refuse, naming this login. To add it, run this login again "
                  "and tick it.", file=sys.stderr)
        print(f"Grant with shaft mail <instance> grant {alias} <label> · shaft calendar <instance> grant {alias} "
              f"<calendar> · shaft gdrive <instance> grant {alias} · shaft gchat <instance> grant {alias}")
        return 0
    if action == "migrate":
        try:
            lines = google.migrate()
        except google.AccountError as e:
            print(e, file=sys.stderr)
            return 2
        log("Google account files migrated by the operator: " + "; ".join(lines))
        print("\n".join(lines))
        return 0
    if action:
        print(f"unknown google action {action!r}: client, login or migrate (alone: list the accounts)", file=sys.stderr)
        return 2
    accts = google.accounts()
    for a, d in accts.items():
        print(f"{a:10} {d.get('address', '?')} · client {d.get('client') or 'NONE: log in again'} · granted "
              f"{google.scope_text(d)} · since {d.get('created', '?')[:10]}")
    if not accts:
        print("no Google accounts (shaft google login <alias> <address> [--client <name>])")
    if (left := google.unmigrated()):
        print(f"NOT READ: {', '.join(left)} still in {google.old_accounts_dir()} (shaft google migrate)", file=sys.stderr)
    return 0


def _google_client(name: str | None, as_json: bool) -> int:
    """`shaft google client NAME [--json]`: the Desktop app OAuth client from the JSON Google Cloud downloads, read on
    stdin, kept as GMAIL_<NAME>_CLIENT_ID / _CLIENT_SECRET in .env (core.set_secret_env). Neither value is printed or
    logged. One line: `{"ok": true, "client", "login_again": [aliases]}` or `{"ok": false, "error"}`."""
    from . import google

    def say(ok: bool, text: str, **extra) -> int:
        if as_json:
            print(json.dumps({"ok": ok, **({} if ok else {"error": text}), **extra}))
        else:
            print(text, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if not name:
        usage = "usage: shaft google client <name> [--json] < client.json  (the Desktop app client's JSON on stdin)"
        if as_json:
            print(json.dumps({"ok": False, "error": usage}))
        else:
            print(usage, file=sys.stderr)
        return 2
    try:
        text = sys.stdin.read(google.CLIENT_JSON_MAX + 1)
        with google.client_write_lock():
            again = google.save_client(name, text)
    except google.AccountError as e:
        return say(False, f"not saved: {e}")
    except (ValueError, OSError) as e:
        return say(False, f"not saved: {e}")
    id_key, secret_key = google.client_keys(name)
    log(f"Google OAuth client {name} saved from its JSON ({id_key}, {secret_key}) by the operator"
        + (f"; {', '.join(again)} must log in again" if again else ""))
    text = f"saved: Google client {name} ({id_key} and {secret_key} in .env)" + (
        f". {', '.join(again)} logged in with its earlier ID: run shaft google login for "
        f"{'it' if len(again) == 1 else 'each'} again" if again else "")
    return say(True, text, client=name, login_again=again)


def _google_login_json(alias: str | None, address: str | None, client: str) -> int:
    """`shaft google login ALIAS ADDRESS [--client NAME] --json`, for the Mac app: `{"url"}` (Google's consent page;
    the app opens it, nothing here opens a browser) as soon as the loopback listener waits, then
    `{"ok": true, "alias", "address", "client", "granted": [scope names], "missing": [scope names]}` or
    `{"ok": false, "error"}` with the real reason (300 s without an answer from the browser among them). SIGTERM (the
    app's Cancel) ends it with nothing saved."""
    from . import google
    from .core import secrets_env

    def emit(row: dict) -> None:
        print(json.dumps(row), flush=True)
    if not (alias and address):
        emit({"ok": False, "error": "usage: shaft google login <alias> <address> [--client <name>] --json"})
        return 2
    try:
        saved = google.login(alias, address, secrets_env(), client=client,
                             open_url=lambda url: emit({"url": url}), announce=False)
    except BrokenPipeError:
        return 1                                     # nobody reads the answer any more
    except google.AccountError as e:
        error = str(e)
    except (OSError, ValueError) as e:              # the token exchange could not reach Google
        error = f"the Google login failed: {e}"
    else:
        granted = google.scopes(saved)
        names = [google.SCOPE_NAMES[s] for s in google.SCOPES if s in granted]
        missing = [google.SCOPE_NAMES[s] for s in google.SCOPES if s not in granted]
        log(f"Google account {alias} logged in as {saved['address']} (client {saved['client']}, granted "
            f"{google.scope_text(saved)}) by the operator, from the app")
        try:
            emit({"ok": True, "alias": alias, "address": saved["address"], "client": saved["client"],
                  "granted": names, "missing": missing})
        except BrokenPipeError:
            pass
        return 0
    try:
        emit({"ok": False, "error": error})
    except BrokenPipeError:
        pass
    return 1


def cmd_mail(target: str | None, action: str | None, alias: str | None, label: str | None) -> int:
    """Grant or revoke label reads and optional drafts, never sending; the label `*` is the whole mailbox. The
    accounts are `shaft google`'s. The grant is read on every mail call, so a revoke takes effect on the instance's
    next call."""
    from . import google, mail
    from .core import change_mail_watch, mail_grants, mail_watch, secrets_env, set_mail_grants, set_mail_watch

    def show(name: str) -> None:
        grants = mail_grants(name)
        labels = ", ".join(f"{g['account']}/{g['label']}" + (" (whole mailbox)" if g["label"] == mail.ALL else "")
                           + (" [drafts]" if g.get("draft") else "") for g in grants)
        print(f"{name} may read: " + (labels or "no mail"))
        if watched := mail_watch(name):
            print(f"{name}'s mail watch, on those accounts: only " + ", ".join(f"{w['account']}/{w['label']}"
                                                                          for w in watched))

    if not target:
        accts = google.accounts()
        print("accounts: " + (", ".join(f"{a} ({d.get('address', '?')})" for a, d in accts.items()) if accts
                              else "none") + " (shaft google)")
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if not action:
        show(target)
        return 0
    if action not in ("grant", "revoke", "grant-draft", "revoke-draft", "watch", "unwatch", "off"):
        print(f"unknown mail action {action!r}: grant, revoke, grant-draft, revoke-draft, watch, unwatch or off",
              file=sys.stderr)
        return 2
    core._read_tool_settings(target)
    grants = mail_grants(target)
    if action == "off":
        set_mail_grants(target, [])
        set_mail_watch(target, [])
        log(f"{target}: all mail grants removed by the operator (were: "
            f"{', '.join(g['account'] + '/' + g['label'] for g in grants) or 'none'})")
    elif action == "unwatch" and alias and not label:   # the account's chosen labels, all: its grants are watched again
        change_mail_watch(target, lambda rows: [w for w in rows if w["account"] != alias])
        log(f"{target}: mail watch on {alias} back to every label it may read, by the operator")
    elif not (alias and label):
        print(f"usage: shaft mail {target} {action} <alias> <label>", file=sys.stderr)
        return 2
    elif action == "watch":   # one label to watch among those it reads: narrows the watch, never the reads
        if label == mail.ALL:
            print("the whole mailbox is not a label to watch: 'unwatch <alias>' watches every label it may read",
                  file=sys.stderr)
            return 2
        held = {g["label"] for g in grants if g["account"] == alias}
        if label not in held and mail.ALL not in held:
            print(f"{target} cannot read {alias}/{label}: grant it (or the whole mailbox) first", file=sys.stderr)
            show(target)
            return 1
        try:   # the label must exist in that account now
            mail.label_id(google.Account(alias, secrets_env()).require(google.GMAIL), label)
        except (google.AccountError, google.ApiError) as e:
            print(f"not watched: {e}", file=sys.stderr)
            return 2
        change_mail_watch(target, lambda rows: rows + [{"account": alias, "label": label}])
        log(f"{target}: mail watch {alias}/{label} chosen by the operator")
    elif action == "unwatch":
        row = {"account": alias, "label": label}
        if row not in mail_watch(target):
            print(f"{target} does not watch {alias}/{label} by choice", file=sys.stderr)
            show(target)
            return 1
        rest = change_mail_watch(target, lambda rows: [w for w in rows if w != row])
        log(f"{target}: mail watch {alias}/{label} dropped by the operator"
            + ("" if any(w["account"] == alias for w in rest) else f" (none left: every label on {alias} is watched)"))
    elif action in ("grant", "grant-draft"):
        saved = google.account(alias)
        if not saved:
            known = ", ".join(google.accounts()) or "none"
            print(f"no Google account {alias!r} (logged in: {known}); first: shaft google login {alias} <address>",
                  file=sys.stderr)
            return 2
        try:   # the label must exist in that account now
            if action == "grant-draft" and google.GMAIL_COMPOSE not in google.scopes(saved):
                raise google.AccountError(google.missing_scope_message(alias, saved, google.GMAIL_COMPOSE))
            mail.label_id(google.Account(alias, secrets_env()).require(google.GMAIL), label)
        except (google.AccountError, google.ApiError) as e:
            print(f"not granted: {e}", file=sys.stderr)
            return 2
        prior = next((g for g in grants if (g["account"], g["label"]) == (alias, label)), {})
        grant = {"account": alias, "label": label}
        if action == "grant-draft" or prior.get("draft"):
            grant["draft"] = True
        set_mail_grants(target, grants + [grant], was=grants, named=grant)
        log(f"{target}: mail {action} {alias}/{label} added by the operator")
    else:   # revoke-draft leaves the read grant; neither revoke contacts Google.
        hits = [g for g in grants if (g["account"], g["label"]) == (alias, label)]
        if not hits or (action == "revoke-draft" and not any(g.get("draft") for g in hits)):
            print(f"{target} has no grant {alias}/{label}", file=sys.stderr)
            show(target)
            return 1
        rest = [g for g in grants if g not in hits]
        if action == "revoke-draft":
            rest += [{k: v for k, v in g.items() if k != "draft"} for g in hits]
        set_mail_grants(target, rest, was=grants)
        log(f"{target}: mail {action} {alias}/{label} revoked by the operator")
    show(target)
    print(f"(from the watch's next pass)" if action in ("watch", "unwatch")
          else f"(from {target}'s next mail call; the prompt line changes from its next run)")
    return 0


def cmd_gdocs(target: str | None, action: str | None, alias: str | None, value: str | None, as_json: bool) -> int:
    """Show or change the Google Docs an instance may propose changes to."""
    from . import core, gdoc_edit, google

    def emit(row: dict) -> None:
        print(json.dumps(row), flush=True)

    def fail(error: str, code: int = 1) -> int:
        if as_json:
            emit({"ok": False, "error": error})
        else:
            print(error, file=sys.stderr)
        return code

    if (action in ("pick", "grant", "revoke") and not google.ALIAS_RE.fullmatch(alias or "")
            or action in ("grant", "revoke") and not value
            or action in ("pick", "off") and value is not None
            or action == "off" and alias is not None):
        return fail("usage: shaft gdocs [name] [pick <alias> | grant <alias> <link-or-id> | "
                    "revoke <alias> <link-or-id> | off] [--json]", 2)
    if target:
        if not core.NAME_RE.fullmatch(target):
            return fail("Invalid instance name.", 2)
        try:
            instance_root(target)
        except SystemExit as e:
            return fail(str(e), 2)
    if not action:
        listed = {name: core.gdocs_grants(name) for name in ([target] if target else instance_names())}
        if as_json:
            emit(listed[target] if target else listed)
        else:
            for name, rows in listed.items():
                print(f"{name} may propose changes to: " + (", ".join(
                    f"{g['account']}/{g['file']} ({g['name']})" for g in rows) or "no Google Docs"))
        return 0
    try:
        file = gdoc_edit.parse_id(value) if action in ("grant", "revoke") else None
        if action in ("revoke", "off"):
            removed = []

            def keep(rows: list[dict]) -> list[dict]:
                removed.extend(g for g in rows if action == "off" or (g["account"], g["file"]) == (alias, file))
                return [g for g in rows if g not in removed]

            core.change_gdocs_grants(target, keep)
            if action == "revoke" and not removed:
                return fail(f"{target} has no Google Docs grant {alias}/{file}")
            for g in removed:
                log(f"{target}: gdocs {action} {g['account']}/{g['file']} by the operator")
            if as_json:
                emit({"ok": True, "removed": removed})
            else:
                print(f"{target}: removed {len(removed)} Google Docs grants")
            return 0
        env = core.secrets_env()
        ids = (google.pick_documents(alias, env, open_url=(lambda url: emit({"url": url})) if as_json else None,
                                     announce=not as_json) if action == "pick" else [file])
        granted, refused = gdoc_edit.add(target, alias, ids, env)
        if not granted:
            return fail(" ".join(refused) or "No document was granted.")
        for g in granted:
            log(f"{target}: gdocs grant {g['account']}/{g['file']} added by the operator")
        if as_json:
            emit({"ok": True, "granted": granted, "refused": refused})
        else:
            for g in granted:
                print(f"{target}: Google Docs grant {g['account']}/{g['file']}")
            for why in refused:
                print(why, file=sys.stderr)
    except BrokenPipeError:
        return 1
    except (google.AccountError, google.ApiError, OSError, ValueError) as e:
        return fail(str(e))
    return 0


def cmd_gdrive(target: str | None, action: str | None, alias: str | None, all_reach: bool = False) -> int:
    """Show or change the operator's read-only Drive grants."""
    from . import google
    from .core import gdrive_grants, gdrive_lock, remove_gdrive_copies, secrets_env, set_gdrive_grants, UnsafePath

    def show(name: str) -> None:
        grants = gdrive_grants(name)
        print(f"{name} may read: " + (", ".join(f"{g['account']} ({g['reach']})" for g in grants)
                                     if grants else "no Drive"))

    if not target:
        accts = google.accounts()
        print("accounts: " + (", ".join(f"{a} ({d.get('address', '?')})" for a, d in accts.items()) if accts
                              else "none") + " (shaft google)")
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if not action:
        show(target)
        return 0
    if action not in ("grant", "revoke", "off") or (action != "off" and not alias) or (all_reach and action != "grant"):
        print(f"usage: shaft gdrive {target} grant <alias> [--all] | revoke <alias> | off", file=sys.stderr)
        return 2
    if alias and not google.ALIAS_RE.fullmatch(alias):
        print(f"invalid Google account alias {alias!r}", file=sys.stderr)
        return 2
    core._read_tool_settings(target)
    grants = gdrive_grants(target)
    if action == "grant":
        if not google.account(alias):
            known = ", ".join(google.accounts()) or "none"
            print(f"no Google account {alias!r} (logged in: {known}); first: shaft google login {alias} <address>",
                  file=sys.stderr)
            return 2
        try:
            google.Account(alias, secrets_env()).require(google.DRIVE_READONLY).get(google.DRIVE_ABOUT)
        except (google.AccountError, google.ApiError) as e:
            print(f"not granted: {e}; check Drive API access and run shaft google login {alias} <address> "
                  "with drive.readonly ticked", file=sys.stderr)
            return 2
    with gdrive_lock(target):
        rest = [g for g in grants if g["account"] != alias]
        if action == "grant":
            reach = "all" if all_reach else "own"
            had_all = reach == "own" and {"account": alias, "reach": "all"} in grants
            row = {"account": alias, "reach": reach}
            set_gdrive_grants(target, rest + [row], was=grants, named=row)
            log(f"{target}: gdrive grant {alias} ({reach}) added by the operator")
            if had_all:
                try:
                    remove_gdrive_copies(target, alias)
                except (OSError, UnsafePath) as e:
                    print(f"grant narrowed, but copies left at {instance_root(target) / 'gdrive' / alias}: {e}",
                          file=sys.stderr)
                    return 1
                print(f"{alias}: copies removed because the grant narrowed to own")
        else:
            if action == "revoke" and rest == grants:
                print(f"{target} has no gdrive grant {alias}", file=sys.stderr)
                return 1
            if action == "off":
                set_gdrive_grants(target, [])
            else:
                set_gdrive_grants(target, rest, was=grants)
            log(f"{target}: gdrive {action} {alias or 'all'} by the operator (were: {grants})")
            path = instance_root(target) / "gdrive"
            if action == "revoke":
                path /= alias
            try:
                remove_gdrive_copies(target, alias if action == "revoke" else "")
            except (OSError, UnsafePath) as e:
                print(f"grant revoked, but copies left at {path}: {e}", file=sys.stderr)
                return 1
    show(target)
    if all_reach:
        print("everything the account can reach, including files strangers share with it, reaches the instance")
    print(f"(from {target}'s next Drive call; the prompt line changes from its next run)")
    return 0


def cmd_claude_notes(target: str | None, action: str | None) -> int:
    """Show or change which instances take notes from the operator's Claude sessions (claude_notes.py)."""
    from .core import claude_notes, set_claude_notes

    def show(name: str) -> None:
        print(f"{name}: " + ("takes notes from Claude" if claude_notes(name) else "no notes from Claude"))

    if not target:
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if action:
        set_claude_notes(target, action == "on")
        log(f"{target}: claude notes {action} by the operator")
    show(target)
    return 0


def cmd_contacts(args) -> int:
    from . import contacts
    try:
        if args.action == "setup":
            contacts.setup(background=False)
            status = contacts.listing()
            print(status["problem"] or ("Contacts setup is running." if status["setting_up"] else "Contacts is ready."))
            return int(bool(status["problem"]))
        if args.action == "mailbox":
            if args.mailbox_action == "set":
                contacts.mailbox_set(args.origin, sys.stdin.readline(128).strip())
            else:
                contacts.mailbox_off()
        elif args.action in ("stop", "resume"):
            contacts.stop(args.action == "stop")
        elif args.action == "remove":
            contacts.remove(args.id)
        else:
            status = contacts.listing()
            setup = "setting up" if status["setting_up"] else "ready" if status["ready"] else "needs setup"
            print(f"Contacts {setup}, {'stopped' if status['stopped'] else 'running'}.")
            print(f"Mailbox: {status['mailbox'] or 'off'}")
            if status["problem"]:
                print(status["problem"])
            for row in status["contacts"]:
                reason = f" ({row['reason']})" if row["reason"] else ""
                print(f"{row['id']}  {row['state']}{reason}  {row['name']!r}  {row['instance']}")
                for topic in row["topics"]:
                    if topic["on"]:
                        print(f"  {topic['name']!r}  ({len(topic['documents'])} documents)")
    except (contacts.Refused, contacts.MailboxError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


def cmd_reminders(target: str | None, action: str | None) -> int:
    """Show or change which instances may make and manage reminders (reminders.py); alone, also the active ones."""
    from . import reminders
    from .core import reminders_enabled, set_reminders_enabled

    def show(name: str) -> None:
        c = reminders.counts(name)
        active = c["open"] + c["undated_open"]
        print(f"{name}: reminders " + ("on" if reminders_enabled(name) else "off")
              + (f" — {active} active, {c['due']} due" if active else ""))

    if not target:
        for name in instance_names():
            show(name)
        for r in reminders.listing(status="active"):
            when = f"fires {r['fire_at']}" if r["fire_at"] is not None else "no date"
            print(f"  {r['id']} [{r['status']}] {r['instance'] or 'operator'}: {r['title']} — {when}")
        return 0
    instance_root(target)
    if action:
        set_reminders_enabled(target, action == "on")
        log(f"{target}: reminders {action} by the operator")
    show(target)
    return 0


def cmd_event_threads(target: str | None, action: str | None) -> int:
    """Show or change which instances have their relevant calendar events opened as threads (event_threads.py)."""
    from . import event_threads
    from .core import calendar_grants, event_threads_enabled, event_threads_quiet, set_event_threads_enabled

    def show(name: str) -> None:
        on = event_threads_enabled(name)
        print(f"{name}: event threads " + ("on" if on else "off")
              + (" · quiet on" if event_threads_quiet(name) else " · quiet off")
              + (" — no calendar granted, so none open (shaft calendar)" if on and not calendar_grants(name) else ""))

    if not target:
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if action in ("quiet on", "quiet off"):
        event_threads.set_quiet(target, action == "quiet on")
        log(f"{target}: event threads {action} by the operator")
    elif action:
        set_event_threads_enabled(target, action == "on")
        log(f"{target}: event threads {action} by the operator")
    show(target)
    return 0


def cmd_wake_on_messages(target: str | None, action: str | None) -> int:
    """Show or change the operator's message wake switch."""
    from .core import set_wake_on_messages, wake_on_messages

    if target:
        instance_root(target)
        if action:
            set_wake_on_messages(target, action == "on")
            log(f"{target}: wake-on-messages {action} by the operator")
    for name in [target] if target else instance_names():
        print(f"{name}: wake-on-messages {'on' if wake_on_messages(name) else 'off'}")
    return 0


def cmd_plan_fallback(target: str | None, action: str | None) -> int:
    from .core import plan_fallback, set_plan_fallback

    if target:
        instance_root(target)
        if action:
            set_plan_fallback(target, action == "on")
            log(f"{target}: plan-fallback {action} by the operator")
    for name in [target] if target else instance_names():
        print(f"{name}: plan-fallback {'on' if plan_fallback(name) else 'off'}")
    return 0


def cmd_location(target: str | None, action: str | None) -> int:
    """Show or change which instances see the operator's location (location.py); alone, also the last report;
    `shaft location forget` deletes every report kept."""
    from . import location
    from .core import location_enabled, set_location_enabled

    def show(name: str) -> None:
        print(f"{name}: location " + ("on" if location_enabled(name) else "off"))

    if target == "forget":
        if action:
            print("shaft location forget takes no other argument", file=sys.stderr)
            return 2
        print(f"{location.forget()} location report(s) deleted")
        return 0
    if not target:
        for name in instance_names():
            show(name)
        kept = location.reports()
        print(f"{len(kept)} report(s) kept (SHAFT_LOCATION_DAYS={location.DAYS})"
              + (f"; last: {re.split(' His (?:iPhone|Mac) ', location.text())[0]}" if kept else
                 " — share it from the iPhone or Mac app: Settings › Location"))
        return 0
    instance_root(target)
    if action:
        set_location_enabled(target, action == "on")
        log(f"{target}: location {action} by the operator")
    show(target)
    return 0


def cmd_ask_first(target: str | None, action: str | None) -> int:
    """Show or change the ask-first switch."""
    if target:
        instance_root(target)
        if action:
            actions.set_asks_first(target, action == "on")
            log(f"{target}: ask-first {action} by the operator")
    for name in [target] if target else instance_names():
        print(f"{name}: ask-first " + ("on" if actions.asks_first(name) else "off"))
    return 0


def cmd_allowances(target: str, action: str | None, ident: str | None) -> int:
    """What the operator allowed an instance to repeat without a card (allowances.py), and stopping one."""
    from . import allowances
    instance_root(target)
    if bool(action) != bool(ident):
        print("usage: shaft allowances <name> [stop <id>]", file=sys.stderr)
        return 1
    if action:
        row = allowances.stop(target, ident)
        if row is None:
            print(f"{target}: {ident} is not in force", file=sys.stderr)
            return 1
        log(f"{target}: allowance {ident} stopped by the operator")
        print(f"{target}: stopped {row['label']}")
        return 0
    now = allowances.shown(target)
    for r in now["active"]:
        detail = " ".join(r["detail"].split())
        detail = detail[:100] + ("…" if len(detail) > 100 else "")
        print(f"{r['id']}  {r['label']}: {detail} ({r['used']} of {r['uses']} used, until "
              f"{r['expires'][:16].replace('T', ' ')})")
    if not now["active"]:
        print(f"{target}: nothing may run again without a card")
    for r in now["log"]:
        print(f"  {r['ts'][:16].replace('T', ' ')}  {r['label']}: " + ("allowed" if r["allowed"] else f"not covered: {r['why']}"))
    return 0


def cmd_remarkable(target: str | None, action: str | None, as_json: bool = False) -> int:
    """The operator's reMarkable (remarkable.py): `setup`, `pair` (the code on stdin), `unpair`, `<name> on|off`;
    alone, the pairing and every instance's switch. --json: one object (the apps' Settings → reMarkable)."""
    from . import remarkable
    from .core import remarkable_enabled, set_remarkable_enabled

    def answer(ok: bool, said: str, **extra) -> int:
        if as_json:
            print(json.dumps({"ok": ok, **({"said": said} if ok else {"error": said}), **remarkable.status(), **extra}))
        else:
            print(said, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1

    if target in ("setup", "pair", "unpair", None) and action:
        return answer(False, f"shaft remarkable {target or ''} takes no other argument".replace("  ", " "))
    if target == "setup":
        try:
            done = remarkable.setup()
        except (remarkable.RemarkableError, RuntimeError) as e:
            return answer(False, str(e))
        log("remarkable: set up by the operator" + (f" ({'; '.join(done)})" if done else ""))
        return answer(True, "\n".join(done) or "already set up")
    if target == "pair":
        if sys.stdin.isatty():
            print(f"Make a one-time code at {remarkable.CONNECT_URL}, then type it here: ", end="", flush=True)
        code = sys.stdin.readline().strip()
        try:
            done = remarkable.pair(code)
        except (remarkable.RemarkableError, RuntimeError) as e:
            log(f"remarkable: pairing refused ({str(e)[:160]})")
            return answer(False, str(e))
        log("remarkable: paired by the operator")
        return answer(True, "\n".join(done))
    if target == "unpair":
        had = remarkable.unpair()
        log("remarkable: pairing forgotten by the operator")
        return answer(True, "pairing forgotten" if had else "nothing was paired")
    if target:
        instance_root(target)
        if action:
            set_remarkable_enabled(target, action == "on")
            log(f"{target}: remarkable {action} by the operator")
        return answer(True, f"{target}: remarkable " + ("on" if remarkable_enabled(target) else "off"),
                      instance=target, on=remarkable_enabled(target))
    st = remarkable.status()
    if as_json:
        return answer(True, "status", instances={n: remarkable_enabled(n) for n in instance_names()})
    print("reMarkable: " + ("paired" if st["paired"] else "not paired (shaft remarkable pair)")
          + ("" if st["installed"] else ", client not installed (shaft remarkable setup)")
          + f"; client ddvk/rmapi {st['client']}")
    for name in instance_names():
        print(f"{name}: remarkable " + ("on" if remarkable_enabled(name) else "off"))
    return 0


def cmd_apple_reminders(target, action, wanted="", ask=False, ids_only=False):
    from . import apple_reminders as ar
    if ask:
        if target:
            raise SystemExit("--ask takes no instance")
        try:
            st = ar.allow()
        except ar.ReaderError as e:
            raise SystemExit(str(e)) from None
        print(ar.problem(st) or "Apple Reminders ready")
        return 0 if st == "ready" else 1
    if target:
        instance_root(target)
        if action:
            try:
                said = ar.change_grant(target, action, wanted or "", ids_only=ids_only)
            except (ValueError, ar.ReaderError) as e:
                raise SystemExit(str(e)) from None
            log(f"{target}: Apple Reminders access {action} by the operator")
    from .core import apple_reminders_grants
    for name in [target] if target else instance_names():
        grants = apple_reminders_grants(name)
        print(f"{name}: " + (", ".join(g["name"] for g in grants) or "no Apple Reminders lists"))
    if target and action:
        print(said)
    if not target:
        st = ar.state()
        print(ar.problem(st) or "Apple Reminders ready")
        if st == "ready":
            rows = ar.lists()
            for row in rows:
                print(ar.list_label(row, rows))
    return 0


def cmd_printing(target: str | None, action: str | None = None, printer: str | None = None) -> int:
    """Show or change which of this Mac's printers an instance may print on (printing.py); alone, also lists them."""
    from . import printing
    from .core import printer_grants, printing_lock, set_printer_grants

    def show(name: str) -> None:
        grants = printer_grants(name)
        print(f"{name}: " + (f"printers {', '.join(grants)}" if grants else "no printers"))

    if not target:
        for name in instance_names():
            show(name)
        try:
            rows = printing.printers()
        except printing.PrintError as e:
            print(f"printers: {e}")
        else:
            if not rows:
                print("printers: none configured on this Mac")
            else:
                print("printers on this Mac:")
                for r in rows:
                    tags = [r["state"]]
                    if r.get("default"):
                        tags.insert(0, "default")
                    desc = f" — {r['description']}" if r.get("description") else ""
                    print(f"  {r['name']} ({', '.join(tags)}){desc}")
        return 0
    instance_root(target)
    if action:
        wanted = (printer or "").strip()
        if action in ("allow", "deny") and not wanted:
            raise SystemExit(f"shaft printing {target} {action} <printer>")
        if action in ("on", "off") and wanted:
            raise SystemExit(f"shaft printing {target} {action} takes no printer name")
        with printing_lock(target):   # read and write the grants as one step: a concurrent deny is never undone
            core._read_tool_settings(target)
            grants = printer_grants(target)
            if action == "off":
                set_printer_grants(target, [])
                log(f"{target}: every printer denied by the operator")
            elif action == "deny":
                set_printer_grants(target, [g for g in grants if g != wanted], was=grants)
                log(f"{target}: printer {wanted} denied by the operator")
            elif action == "allow":
                try:
                    rows = printing.printers()
                except printing.PrintError as e:
                    raise SystemExit(f"not allowed: {e}") from None
                names = [r["name"] for r in rows]
                if wanted not in names:
                    if names:
                        raise SystemExit(f"printer {wanted!r} is not on this Mac; printers: {', '.join(names)}")
                    raise SystemExit(f"printer {wanted!r} is not on this Mac: no printers are configured on this Mac")
                try:
                    set_printer_grants(target, [*grants, wanted], was=grants, named=wanted)
                except ValueError as e:
                    raise SystemExit(str(e)) from None
                log(f"{target}: printer {wanted} allowed by the operator")
            elif action == "on":
                try:
                    rows = printing.printers()
                except printing.PrintError as e:
                    raise SystemExit(f"not allowed: {e}") from None
                if not rows:
                    raise SystemExit("no printers are configured on this Mac")
                default = next((r["name"] for r in rows if r.get("default")), None)
                if default is None:
                    names = ", ".join(r["name"] for r in rows)
                    raise SystemExit(f"no default printer is set on this Mac; allow one with: "
                                     f"shaft printing {target} allow <printer> (printers: {names})")
                try:
                    set_printer_grants(target, [*grants, default], was=grants, named=default)
                except ValueError as e:
                    raise SystemExit(str(e)) from None
                log(f"{target}: printer {default} allowed by the operator")
    show(target)
    return 0


def cmd_tabs(target: str | None, action: str | None, value: str = "") -> int:
    """Show or change access to the operator's open browser tabs."""
    from . import tabs
    from .core import browser_tabs_settings, set_browser_tabs

    def show(name: str) -> None:
        grant = browser_tabs_settings(name)
        state = "off" if not grant["on"] else "on, including while working alone" if grant["alone"] else "on, in conversations"
        print(f"{name}: operator's open tabs {state}; blocked hosts: " + (", ".join(grant["never"]) or "none")
              + ("; act on" if grant["act"] else "; act off"))

    if not target:
        for name in instance_names():
            show(name)
        linked = tabs.browsers()
        print("Connected browsers: " + ", ".join(row["browser"] for row in linked) if linked else tabs.OFFLINE)
        return 0
    instance_root(target)
    if action:
        try:
            set_browser_tabs(target, action, value)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        log(f"{target}: operator's open tabs setting changed by the operator ({action})")
    show(target)
    return 0


def cmd_screen(target: str | None, action: str | None, value: str = "") -> int:
    """Show or change whether an instance may look at the operator's Mac screen (supervisor/screen.py)."""
    from . import screen
    from .core import screen_settings, set_screen

    def show(name: str) -> None:
        grant = screen_settings(name)
        state = "off" if not grant["on"] else "on, including while working alone" if grant["alone"] else "on, in conversations"
        print(f"{name}: operator's screen {state}; never captured: " + (", ".join(grant["never"]) or "none"))

    if not target:
        for name in instance_names():
            show(name)
        linked = screen.macs()
        print("Connected Macs: " + ", ".join(f"{row['device']}" + ("" if row["permission"] else " (Screen Recording off)")
                                             for row in linked) if linked else screen.OFFLINE)
        return 0
    instance_root(target)
    if action:
        try:
            set_screen(target, action, value)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        log(f"{target}: operator's screen setting changed by the operator ({action})")
    show(target)
    return 0


def cmd_shortcuts(target: str | None, action: str | None, shortcut: str | None, available: bool = False) -> int:
    """Show or change which of the operator's Shortcuts an instance may run (supervisor/shortcuts.py)."""
    from . import shortcuts
    from .core import set_shortcut_grants, shortcut_grants, shortcuts_lock

    if available:
        for r in shortcuts.available():
            print(f"{r['name']} ({r['id']})")
        return 0
    if target and action:
        instance_root(target)
        core._read_tool_settings(target)
        grants = shortcut_grants(target)
    try:
        current, problem = {r["id"]: r for r in shortcuts.available()}, ""
    except shortcuts.ShortcutError as e:
        if action == "grant":
            raise SystemExit(f"not granted: {e}") from None
        current, problem = {}, str(e)

    def show(name: str) -> None:
        rows = [current[g["id"]]["name"] if g["id"] in current
                else g["name"] + (" (not listed: " + problem + ")" if problem else " (no longer on this Mac)")
                for g in shortcut_grants(name)]
        print(f"{name}: " + (", ".join(rows) if rows else "no shortcuts"))

    if not target:
        for name in instance_names():
            show(name)
        return 0
    if not action:
        instance_root(target)
        show(target)
        return 0
    if action != "off" and not shortcut:
        raise SystemExit(f"shaft shortcuts {target} {action} <shortcut name or identifier>")
    with shortcuts_lock(target):
        if action == "off":
            set_shortcut_grants(target, [])
            log(f"{target}: every shortcut grant revoked by the operator")
        elif action == "grant":
            hit = shortcuts.resolve(shortcut, list(current.values()))
            if hit is None:
                raise SystemExit(f"no single shortcut {shortcut!r} on this Mac: shaft shortcuts --available lists them")
            set_shortcut_grants(target, [*grants, hit], was=grants, named=hit)
            log(f"{target}: may run the shortcut {hit['name']} ({hit['id']}), granted by the operator")
        elif action == "revoke":
            rows = [{**g, "name": current[g["id"]]["name"]} if g["id"] in current else g for g in grants]
            hit = shortcuts.resolve(shortcut, rows)
            if hit is None:
                raise SystemExit(f"{target} has no grant for {shortcut!r}")
            set_shortcut_grants(target, [g for g in grants if g["id"] != hit["id"]], was=grants)
            log(f"{target}: may no longer run the shortcut {hit['name']} ({hit['id']}), revoked by the operator")
    show(target)
    return 0


def cmd_ssh(target: str | None, action: str | None, what: str | None, to: str | None, key: str | None) -> int:
    """Show or change the hosts an instance may reach over SSH (supervisor/ssh.py)."""
    from . import ssh

    def show(name: str) -> None:
        rows = ssh.shown(name)
        print(f"{name}: " + ("no SSH hosts" if not rows else ""))
        for g in rows:
            print(f"  {g['label']} ({g['id']}): {g['user']}@{g['host']}:{g['port']}, "
                  + ("asks you each time" if g["mode"] == "ask" else "runs freely")
                  + (", BLOCKED: another host key, see `trust`" if g["state"] != "ok" else "")
                  + (f", last test failed: {g['problem']}" if g["problem"] else ""))
            print(f"    {g['public_key']}")

    def confirmed(host: str, port: int) -> str:
        """The host's key, once the operator has seen its fingerprint: typed (--key) or answered here."""
        found = ssh.scan(host, port)
        if key is not None:
            if key not in (found["fingerprint"], found["host_key"]):
                raise SystemExit(f"{host} shows {found['fingerprint']}, not {key}: nothing changed")
        else:
            print(f"{host} shows the {found['key_type']} key {found['fingerprint']}")
            if input("Is it that host's? [y/N] ").strip().lower() != "y":
                raise SystemExit("nothing changed")
        return found["host_key"]

    if not target:
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if not action:
        show(target)
        return 0
    try:
        if action == "log":
            ident = ssh.resolve(target, what)["id"] if what else None
            for r in ssh.runs(target, ident):
                print(f"{r['ts']}  {r['label']}  {r['how']}  {r['state']}"
                      + (f" exit {r['exit']}" if r["exit"] is not None else "") + f"  {json.dumps(r['what'], ensure_ascii=False)}")
            return 0
        if not what:
            raise SystemExit(f"shaft ssh {target} {action} <host name>")
        if action == "add":
            user, at, address = (to or "").rpartition("@")
            host, colon, port = address.rpartition(":") if address.count(":") == 1 or "]:" in address else (address, "", "")
            if not at or not host or colon and not port.isdigit():
                raise SystemExit(f"shaft ssh {target} add <name> user@host[:port]")
            number = int(port) if colon else 22
            row = ssh.add(target, what, host, number, user, confirmed(host, number))
            log(f"{target}: SSH host {row['label']} ({row['user']}@{row['host']}:{row['port']}) added by the operator")
            print("Add this line to ~/.ssh/authorized_keys of that user on the host, then "
                  f"`shaft ssh {target} test {json.dumps(what)}`:")
        else:
            row = ssh.resolve(target, what)
            if action == "test":
                row = ssh.test(target, row["id"])
                print(f"not connected: {row['problem']}" if row["problem"] else "connected")
                return 1 if row["problem"] else 0
            if action in ssh.MODES:
                ssh.set_mode(target, row["id"], action)
            elif action == "trust":
                ssh.trust(target, row["id"], confirmed(row["host"], row["port"]))
            else:
                ssh.remove(target, row["id"])
            log(f"{target}: SSH host {row['label']}: {action} by the operator")
    except (ssh.Refused, PermissionError) as e:
        raise SystemExit(str(e)) from None
    show(target)
    return 0


def cmd_macs(action: str | None, what: str | None) -> int:
    """Show the other Macs where instances may run commands (supervisor/mac_commands.py), or turn one off. Only the app
    on that Mac turns it on."""
    from . import mac_commands
    rows = mac_commands.shown()
    found = [m for m in rows if what and what.casefold() in (m["id"], m["name"].casefold())]
    if what and not found:
        raise SystemExit(f"no Mac {what!r} here; there are: " + (", ".join(m["name"] for m in rows) or "none"))
    if action == "log":
        for r in mac_commands.runs(found[0]["id"] if found else None):
            print(f"{r['ts']}  {r['label']}  {r['instance']}  {r['how']}  {r['state']}"
                  + (f" exit {r['exit']}" if r["exit"] is not None else "") + f"  {json.dumps(r['what'], ensure_ascii=False)}")
        return 0
    if action == "off":
        if not found:
            raise SystemExit("shaft macs off <Mac's name>")
        mac_commands.turn_off(found[0]["id"])
        log(f"commands on the Mac {found[0]['name']} ({found[0]['id']}) turned off by the operator")
        rows = mac_commands.shown()
    for m in rows:
        print(f"{m['name']} ({m['id']}): " + ("connected" if m["live"] else "not connected"))
        for name, mode in m["grants"].items():
            print(f"  {name}: " + ("asks you each time" if mode == "ask" else "runs freely"))
    if not rows:
        print("no Mac: turn it on in SHAFT on the other Mac, Settings, Commands")
    return 0


def cmd_gchat(target: str | None, action: str | None, alias: str | None) -> int:
    """Show or change the operator's Google Chat grants."""
    from . import google
    from .core import gchat_grants, gchat_lock, remove_gchat_copies, secrets_env, set_gchat_grants, UnsafePath

    def show(name: str) -> None:
        grants = gchat_grants(name)
        print(f"{name} may read: " + (", ".join(g["account"] + (" (+ drafts sent on your request)" if g.get("send")
                                                                else "") + (" (signed)" if g.get("signed") else "")
                                     for g in grants) if grants else "no Google Chat"))

    if not target:
        accts = google.accounts()
        print("accounts: " + (", ".join(f"{a} ({d.get('address', '?')})" for a, d in accts.items()) if accts
                              else "none") + " (shaft google)")
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if not action:
        show(target)
        return 0
    if (action not in ("grant", "revoke", "grant-send", "revoke-send", "sign", "unsign", "off")
            or (action != "off" and not alias)):
        print(f"usage: shaft gchat {target} grant <alias> | revoke <alias> | grant-send <alias> | revoke-send <alias> "
              "| sign <alias> | unsign <alias> | off", file=sys.stderr)
        return 2
    if action == "off" and alias is not None:
        print("gchat off takes no account; use revoke <alias>", file=sys.stderr)
        return 2
    if alias and not google.ALIAS_RE.fullmatch(alias):
        print(f"invalid Google account alias {alias!r}", file=sys.stderr)
        return 2
    core._read_tool_settings(target)
    grants = gchat_grants(target)
    if action in ("grant", "grant-send"):
        if not google.account(alias):
            known = ", ".join(google.accounts()) or "none"
            print(f"no Google account {alias!r} (logged in: {known}); first: shaft google login {alias} <address>",
                  file=sys.stderr)
            return 2
        try:
            # Every scope the broker's Chat tools require: a grant they would refuse is not saved.
            acct = google.Account(alias, secrets_env()).require(google.CHAT_MESSAGES).require(google.CHAT_SPACES)
            acct = acct.require(google.CHAT_MEMBERS)
            if action == "grant-send":
                acct.require(google.CHAT_SEND)
            acct.get("https://chat.googleapis.com/v1/spaces", pageSize=1)
        except (google.AccountError, google.ApiError) as e:
            print(f"not granted: {e}", file=sys.stderr)
            return 2
    with gchat_lock(target):
        rest = [g for g in grants if g["account"] != alias]
        old = next((g for g in grants if g["account"] == alias), None)
        if action == "grant":   # reading; a send grant it already has stays
            set_gchat_grants(target, rest + [old or {"account": alias}], was=grants, named={"account": alias})
            log(f"{target}: gchat grant {alias} added by the operator")
        elif action == "grant-send":   # drafts the operator sends: reading comes with it
            set_gchat_grants(target, rest + [{**(old or {"account": alias}), "send": True}], was=grants,
                             named={"account": alias})
            log(f"{target}: gchat send grant {alias} added by the operator")
        elif action == "revoke-send":   # back to reading only; its pending drafts can no longer be sent
            if not (old and old.get("send")):
                print(f"{target} has no gchat send grant {alias}", file=sys.stderr)
                return 1
            set_gchat_grants(target, rest + [{k: v for k, v in old.items() if k != "send"}], was=grants)
            log(f"{target}: gchat send grant {alias} revoked by the operator (reading stays)")
        elif action == "sign":
            if not (old and old.get("send")):
                print(f"{target} has no gchat send grant {alias}", file=sys.stderr)
                return 1
            set_gchat_grants(target, rest + [{**old, "signed": True}], was=grants, named=old)
            log(f"{target}: gchat signature {alias} enabled by the operator")
        elif action == "unsign":
            if not (old and old.get("signed")):
                print(f"{target} has no signed gchat grant {alias}", file=sys.stderr)
                return 1
            set_gchat_grants(target, rest + [{k: v for k, v in old.items() if k != "signed"}], was=grants)
            log(f"{target}: gchat signature {alias} disabled by the operator")
        else:
            if action == "revoke" and rest == grants:
                print(f"{target} has no gchat grant {alias}", file=sys.stderr)
                return 1
            if action == "off":
                set_gchat_grants(target, [])
            else:
                set_gchat_grants(target, rest, was=grants)
            log(f"{target}: gchat {action} {alias or 'all'} by the operator (were: {grants})")
            path = instance_root(target) / "gchat"
            if action == "revoke":
                path /= alias
            try:
                remove_gchat_copies(target, alias if action == "revoke" else "")
            except (OSError, UnsafePath) as e:
                print(f"grant revoked, but copies left at {path}: {e}", file=sys.stderr)
                return 1
    show(target)
    print(f"(from {target}'s next Google Chat call; the prompt line changes from its next run)")
    return 0


def _messenger_line(name: str) -> str:
    from .core import messenger_grants
    from .messengers import ALL, APPS
    return "; ".join(f"{APPS[g['app']]}: {'every conversation' if g['chat'] == ALL else g['name']}"
                     for g in messenger_grants(name)) or "no Signal or WhatsApp conversation"


def cmd_messenger(target: str | None, action: str | None, app: str | None, chat: str | None, every: bool = False,
                  chats: str | None = None, allow: str | None = None) -> int:
    """Show or change which of the operator's Signal and WhatsApp conversations an instance may read: one conversation
    per grant (by handle, id or exact name), or every conversation of an app with --all."""
    from . import messages_reader, messengers
    from .core import messenger_grants, messenger_lock, remove_messenger_copies, set_messenger_grants, UnsafePath

    if allow:
        print("macOS asks on this Mac whether SHAFT may use \"Signal Safe Storage\": choose Always Allow.", flush=True)
        try:
            messages_reader.allow_signal()
        except messages_reader.ReaderError as e:
            print(f"not allowed: {e}", file=sys.stderr)
            return 1
    if chats:
        try:
            for c in messengers.store(chats).conversations():
                print(f"{chats}/{c.id}  {c.name} ({c.kind}, {messengers.clock(c.last) if c.last else 'no messages'})")
        except (messages_reader.ReaderError, messengers.StoreError) as e:
            print(str(e), file=sys.stderr)
            return 1
        return 0
    if not target:
        for name, state in messages_reader.status().items():
            print(f"{messengers.APPS[name]}: " + (messages_reader.problem(name, state) or "ready"))
        for name in instance_names():
            print(f"{name} may read: {_messenger_line(name)}")
        return 0
    instance_root(target)
    if not action:
        print(f"{target} may read: {_messenger_line(target)}")
        return 0
    if (action == "off") != (app is None) or (action == "off" and (chat or every)) \
            or (action == "grant" and every == bool(chat)) or (every and chat):
        print(f"usage: shaft messenger {target} grant <app> <conversation>|--all | revoke <app> [<conversation>|--all] | off",
              file=sys.stderr)
        return 2
    if app is not None and app not in messengers.APPS:
        print(f"unknown app {app!r}: signal or whatsapp", file=sys.stderr)
        return 2
    row = None
    core._read_tool_settings(target)
    grants = messenger_grants(target)
    if action == "grant":
        try:
            found = messengers.store(app).conversations()     # the grant is refused when the archive cannot be read
        except (messages_reader.ReaderError, messengers.StoreError) as e:
            print(f"not granted: {e}", file=sys.stderr)
            return 2
        if every:
            row = {"app": app, "chat": messengers.ALL, "id": messengers.ALL, "name": messengers.ALL}
        else:
            which = chat.removeprefix(app + "/")
            hits = [c for c in found if c.id == which or c.key == which] or [c for c in found if c.name == which] \
                or [c for c in found if c.name.casefold() == which.casefold()]
            if len(hits) != 1:
                print(f"not granted: {len(hits) or 'no'} conversation{'' if len(hits) == 1 else 's'} {chat!r} in "
                      f"{messengers.APPS[app]}: shaft messenger --chats {app} lists them with their handles", file=sys.stderr)
                return 2
            row = {"app": app, "chat": hits[0].key, "id": hits[0].id, "name": hits[0].name}
    with messenger_lock(target):
        if action == "grant":
            set_messenger_grants(target, grants + [row], was=grants, named=row)
            log(f"{target}: messenger grant {app}/{row['id']} added by the operator")
        else:
            which = (chat or "").removeprefix(f"{app}/")
            gone = [g for g in grants if action == "off" or (g["app"] == app and (
                (g["chat"] == messengers.ALL if every else which in (g["id"], g["chat"], g["name"])) if every or chat
                else True))]
            if not gone and action == "revoke":
                print(f"{target} has no such messenger grant", file=sys.stderr)
                return 1
            if action == "off":
                set_messenger_grants(target, [])
            else:
                set_messenger_grants(target, [g for g in grants if g not in gone], was=grants)
            log(f"{target}: messenger {action} {', '.join(g['app'] + '/' + g['id'] for g in gone) or 'nothing'} by the operator")
            try:
                remove_messenger_copies(target)
            except (OSError, UnsafePath) as e:
                print(f"grant revoked, but copies left under {instance_root(target) / 'messenger'}: {e}", file=sys.stderr)
                return 1
    print(f"{target} may read: {_messenger_line(target)}")
    print(f"(from {target}'s next Signal or WhatsApp call; the prompt line changes from its next run)")
    return 0


def cmd_calendar(target: str | None, action: str | None, alias: str | None, which: str | None) -> int:
    """The operator's calendars an instance may read, one calendar per grant: grant (by
    `primary`, title or ID, stored as the ID), revoke, off, show; `calendars <alias>` lists an account's calendars.
    The grant is read on every calendar call, so a revoke takes effect on the instance's next call."""
    from . import calendar as gcal, google
    from .core import calendar_grants, secrets_env, set_calendar_grants

    def show(name: str) -> None:
        grants = calendar_grants(name)
        print(f"{name} may read: " + ("; ".join(f"{g['account']}/{g['name']} ({g['calendar']})"
                                                   + (" [writable]" if g.get("write") else "") for g in grants)
                                      if grants else "no calendar"))

    def session(name: str):
        if not google.account(name):
            known = ", ".join(google.accounts()) or "none"
            raise google.AccountError(f"no Google account {name!r} (logged in: {known}); first: shaft google login "
                                      f"{name} <address>")
        return google.Account(name, secrets_env()).require(google.CALENDAR)

    if target == "calendars":
        if not action:
            print("usage: shaft calendar calendars <alias>", file=sys.stderr)
            return 2
        try:
            cals = gcal.calendars(session(action))
        except (google.AccountError, google.ApiError) as e:
            print(e, file=sys.stderr)
            return 2
        for c in cals:
            print(f"{'primary ' if c['primary'] else '        '}{c['title']}  ·  {c['id']}  ·  {c['access']}")
        print(f"(grant one: shaft calendar <instance> grant {action} primary|<title>|<id>)")
        return 0
    if not target:
        for name in instance_names():
            show(name)
        return 0
    instance_root(target)
    if not action:
        show(target)
        return 0
    core._read_tool_settings(target)
    grants = calendar_grants(target)
    if action == "off":
        set_calendar_grants(target, [])
        log(f"{target}: all calendar grants removed by the operator (were: "
            f"{'; '.join(g['account'] + '/' + g['calendar'] for g in grants) or 'none'})")
    elif not (alias and which):
        print(f"usage: shaft calendar {target} {action} <alias> primary|<title>|<id>", file=sys.stderr)
        return 2
    elif action in ("grant", "grant-write"):
        try:
            if action == "grant-write":
                saved = google.account(alias) or {}
                if google.CALENDAR_EVENTS not in google.scopes(saved):
                    raise google.AccountError(google.missing_scope_message(alias, saved, google.CALENDAR_EVENTS))
            cal = gcal.resolve(session(alias), which)
        except (google.AccountError, google.ApiError) as e:
            print(f"not granted: {e}", file=sys.stderr)
            return 2
        # Write implies read; upgrading replaces the same record, never a parallel grant.
        prior = next((g for g in grants if (g["account"], g["calendar"]) == (alias, cal["id"])), {})
        grant = {"account": alias, "calendar": cal["id"], "name": cal["title"]}
        if action == "grant-write" or prior.get("write"):
            grant["write"] = True
        rest = [g for g in grants if (g["account"], g["calendar"]) != (alias, cal["id"])]
        set_calendar_grants(target, rest + [grant], was=grants, named=grant)
        log(f"{target}: calendar {action} {alias}/{cal['id']} ({cal['title']}) added by the operator")
    else:   # revoke by the stored name/ID without contacting Google; revoke-write leaves its read grant.
        ids = {(google.account(alias) or {}).get("address", "").casefold()} if which == "primary" else set()
        hits = [g for g in grants if g["account"] == alias and (which in (g["calendar"], g["name"])
                                                             or g["calendar"].casefold() in ids)]
        if not hits or (action == "revoke-write" and not any(g.get("write") for g in hits)):
            print(f"{target} has no calendar {action} grant {alias}/{which}", file=sys.stderr)
            show(target)
            return 1
        rest = [g for g in grants if g not in hits]
        if action == "revoke-write":
            rest += [{k: v for k, v in g.items() if k != "write"} for g in hits]
        set_calendar_grants(target, rest, was=grants)
        log(f"{target}: calendar {action} {alias}/{which} revoked by the operator")
    show(target)
    print(f"(from {target}'s next calendar call; the prompt line changes from its next run)")
    return 0


def run_many(kind: str, names: list[str], every: bool) -> int:
    names = instance_names() if every else (names or [DEFAULT_INSTANCE])
    if kind == "sleep" and every:   # the nightly sleep, by the scheduler or by hand: today's is done
        autonomy.record("sleep")
    worst = 0
    for name in names:
        if kind not in ("talk", "recover") and paused(name):   # writing journal entries is housekeeping
            print(f"{name} is paused (shaft resume {name}).", file=sys.stderr)
            if kind == "sleep" and every:   # the nightly run: tell it why it did not sleep
                with run_lock(name, wait=True, kind="sleep"):
                    journal_note(instance_root(name), "Supervisor: no sleep tonight",
                                 "My nightly sleep cycle did not run: the operator had paused me.")
                    commit_state(name, "sleep skipped", [])
            worst = max(worst, 3)
            continue
        worst = max(worst, run_agent(name, kind, [kind], interactive=False))
    return worst


def cmd_mind(args) -> int:
    """The mind stores (supervisor/mind.py). backfill and check only read the project
    repository; cutover changes the instance's branch (one untrack commit) and is the operator's step."""
    if args.action == "guard":
        print(f"installed {mind.guard_project(args.project)}: instance/* refs are refused on push")
        return 0
    names = args.names or instance_names()
    if args.action == "cutover" and len(args.names) != 1:
        print("cutover is one instance at a time: shaft mind cutover <name>", file=sys.stderr)
        return 2
    worst = 0
    for name in names:
        if args.action == "status":
            print(f"{name}: {mind.describe(name, args.project)}")
        elif args.action == "backfill":
            started = datetime.now()
            made = mind.backfill(name, args.project)
            print(f"{name}: {made} mind commits imported in {(datetime.now() - started).total_seconds():.1f} s — "
                  f"{mind.describe(name, args.project)}")
        elif args.action == "check":
            results = mind.check(name, args.n, args.project)
            same = sum(r["identical"] for r in results)
            for r in results:
                print(f"  {r['t0']}  {r['start_commit'][:10]} ↔ {(r['mind_commit'] or '(none)')[:10]}  "
                      f"{r['files']:4d} files  {'identical' if r['identical'] else 'DIFFER: ' + ', '.join(r['differ'])}")
            print(f"{name}: {same}/{len(results)} identical")
            worst = max(worst, 0 if same == len(results) else 1)
        else:
            worst = max(worst, mind.cutover(name, args.n))
    return worst


def cmd_battery(args) -> int:
    from . import battery
    if args.action in ("new", "check"):
        if len(args.names) != 1:
            sys.exit(f"shaft battery {args.action} <version>")
        version = args.names[0]
        try:
            if args.action == "new":
                path = battery.new_set(version)
                print(f"Created {path}. Write the coding and research items, then run "
                      f"`shaft battery check {shlex.quote(path.name)}`.")
                return 0
            problems = battery.check_set(version)
        except FileExistsError:
            sys.exit(f"Battery version {version!r} already exists.")
        except (ValueError, OSError, battery.UnsafePath, battery.TreeTooBig) as err:
            sys.exit(str(err))
        if problems:
            print("\n".join(problems), file=sys.stderr)
            return 1
        print(f"Battery version {version!r} passed validation.")
        return 0
    if args.action == "perturbation":
        from .perturbation import enabled_path
        if len(args.names) != 2 or args.names[1] not in ("on", "off"):
            sys.exit("shaft battery perturbation <name> on|off")
        name, action = args.names
        instance_root(name)
        path = enabled_path(name)
        if action == "on":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(datetime.now().isoformat(timespec="seconds") + "\n")
        else:
            path.unlink(missing_ok=True)
        print(f"{name}: perturbation {action}")
        return 0
    names = args.names or instance_names()
    if args.action in ("off", "on"):
        for name in args.names or sys.exit("shaft battery off|on needs instance names"):
            instance_root(name)
            if args.action == "off":
                battery.off_path(name).parent.mkdir(parents=True, exist_ok=True)
                battery.off_path(name).write_text(datetime.now().isoformat(timespec="seconds") + "\n")
            else:
                battery.off_path(name).unlink(missing_ok=True)
            log(f"battery {args.action} for {name} by operator")
            print(f"{name}: battery {args.action}")
        return 0
    if args.action == "backup":
        print(f"item set backed up to {battery.backup()} · " + ", ".join(f"{n} {battery.checksum(n)[:12]}" for n in names))
        return 0
    worst = 0
    for name in names:
        instance_root(name)
        if args.action == "report":
            print(battery.report(name))
        elif args.action == "recall":
            path = battery.make_recall(name, force=args.force)
            print(f"{name}: {path or 'not enough old journal entries yet (see supervisor.log)'}")
        elif battery.is_off(name):
            print(f"{name}: battery off (`shaft battery on {name}` turns it on)")
        else:
            until = None
            if args.until:
                h, m = map(int, args.until.split(":"))
                end = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
                until = (end if end > datetime.now() else end + timedelta(days=1)).timestamp()
            only = [c.strip() for c in args.only.split(",") if c.strip()] or None
            n = battery.run(name, until=until, only=only, control=not args.no_control, limit=args.limit,
                            control_only=args.control_only)
            print(f"{name}: {n} item result(s) scored")
            worst = max(worst, 0 if n else 1)
    return worst


def cmd_memory_exam(args) -> int:
    import signal
    from . import battery, memory_exam
    from .runner import Busy

    try:
        args.name = battery.version_name(args.name)
        if args.action != "run":
            instance_root(args.name)
        if args.action == "check":
            rows = memory_exam.load_questions(args.name)
            approved = sum(row["approved"] for row in rows)
            print(f"{len(rows)} questions: {approved} approved, {len(rows) - approved} drafts")
            return 0
        if args.action == "report":
            print(memory_exam.report(args.name))
            return 0
        stopped = False

        def stop(_signum, _frame):
            nonlocal stopped
            stopped = True

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            row = memory_exam.run(args.name, args.label, args.drafts, scheduled=args.scheduled,
                                  stopped=lambda: stopped)
        finally:
            signal.signal(signal.SIGTERM, previous)
        if row["status"] == "scored":
            print(f"{args.name}: {len(row['outcomes'])} questions scored ({row['question_hash'][:12]})")
            return 0
        print(f"{args.name}: {row['error']}", file=sys.stderr)
    except Busy:
        print(f"{args.name}: the instance is busy", file=sys.stderr)
    except (ValueError, OSError, subprocess.CalledProcessError) as err:
        print(str(err), file=sys.stderr)
    return 1


def cmd_night_replay(args) -> int:
    import signal
    from . import nightreplay
    names = args.names or instance_names()
    for name in names:
        instance_root(name)
        if args.action == "report":
            print(f"{name}:\n" + (nightreplay.record_text(name) or "(no night replay yet)"))
            continue
        until = None
        if args.until:
            h, m = map(int, args.until.split(":"))
            end = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
            until = (end if end > datetime.now() else end + timedelta(days=1)).timestamp()
        # The scheduler stops a run with SIGTERM at the window's end: the replay in progress is stopped (its agent runs
        # in its own session, so it would outlive a killed parent), recorded, and nothing further starts.
        stopped = {}
        signal.signal(signal.SIGTERM, lambda signum, _frame: stopped.setdefault("signal", signum))
        try:
            nightreplay.run(name, until=until, dry_run=args.dry_run,
                            stop=lambda name=name: paused(name) or bool(stopped))
        except Exception as e:   # recorded, so the scheduler does not start it again tonight
            log(f"{name}: night replay failed: {type(e).__name__}: {e}")
            if not args.dry_run:
                nightreplay.record_failure(name, f"{type(e).__name__}: {e}")
            return 1
    return 0


def _pairs(specs: list[str]) -> dict:
    out = {}
    for spec in specs:
        rel, eq, src = spec.partition("=")
        if not eq:
            raise SystemExit(f"{spec!r}: expected PATH=FILE (or PATH= to delete)")
        out[rel] = Path(src).read_bytes() if src else None
    return out


def cmd_trial(args) -> int:
    from . import trial
    if args.action == "list":
        print("\n".join(trial.describe(t) for t in trial.all_trials(args.name)) or "no trials yet")
        return 0
    if args.action == "show":
        t = trial.load(args.name, args.id)
        print(trial.describe(t))
        for i, s in enumerate(t["states"], 1):
            print(f"  {i}. {s['ts']} from {s['start_commit'][:10]} · {s['chosen_by']} · {s['status']} · "
                  f"{s.get('outcome') or ''} {s.get('model') or ''} · {s.get('why') or ''}")
        if t["status"] in ("done", "rejected"):
            print("\n" + trial.report(t))
        return 0
    if args.action == "work":
        return trial.work()
    if args.action == "models":
        from . import bakeoff
        instance_root(args.name)
        try:
            drawn = bakeoff.draw(args.name, args.draw, args.since, args.until, kind=args.kind) if args.draw else None
            if drawn and not args.arm:   # the set only: to look at before spending
                print(f"{len(drawn['episodes'])} cycles of {args.name} ended after {drawn['since']} and by "
                      f"{drawn['until']}; eligible by kind: "
                      + ", ".join(f"{k} {c}" for k, c in drawn["population"].items()))
                print(" ".join(drawn["episodes"]))
                return 0
            b = bakeoff.create(args.name, args.arm, drawn["episodes"] if drawn else args.episodes, judge=args.judge,
                               bid=args.id, drawn=drawn)
        except bakeoff.BakeoffError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        if args.export_cases:
            todo = bakeoff.export_cases(b, Path(args.export_cases))
            print(f"bake-off {b['id']}: {len(todo)} cases without a verdict in {args.export_cases}/verdicts/")
            print("\n".join(todo))
            return 0
        if args.import_verdicts:
            try:
                bad = bakeoff.import_verdicts(b, Path(args.import_verdicts), judge=args.judged_by)
            except bakeoff.BakeoffError as e:
                print(f"refused: {e}", file=sys.stderr)
                return 1
            print(bakeoff.report(b))
            if bad:
                print(f"\ninvalid verdict files, judge these cases again: {' '.join(bad)}")
            return 0
        if not args.report:
            print(f"bake-off {b['id']}: {len(b['states'])} past cycles × {len(b['arms'])} models", flush=True)
            try:
                bakeoff.run(b, parallel=args.parallel, arm_parallel=args.arm_parallel, replay_only=args.replay_only)
            except bakeoff.BakeoffError as e:
                print(f"refused: {e}", file=sys.stderr)
                return 1
        print(bakeoff.report(b))
        return 0
    if args.action == "replay":
        from .core import instance_model
        try:
            if args.model != "local":
                args.model = instance_model(args.model)
        except ValueError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        instance_root(args.name)
        ep = next((e for e in trial.live_episodes(INSTANCES / args.name) if e["ts"] == args.ts), None)
        if not ep:
            print(f"no live episode of {args.name} ended at {args.ts}", file=sys.stderr)
            return 1
        st = trial.state_of(PROJECT, args.name, ep)
        if not st:
            print(f"cannot find when that cycle started", file=sys.stderr)
            return 1
        import threading
        rec = trial.replay_arm(PROJECT, args.name, st, trial.committed_code(PROJECT, args.name), model=args.model,
                               cache={}, cache_lock=threading.Lock(), billed=f"{args.name}@trial:replay",
                               keep=Path(args.keep).resolve() if args.keep else None,
                               cycles=args.cycles, sleep_between=args.sleep,
                               on_unit=lambda unit: trial._ledger({"instance": args.name, "trial": "replay",
                                   "by": "operator", "kind": "arm", "model": args.model,
                                   "usd": unit["usd"], "seconds": unit["seconds"], "ended": unit["ended"],
                                   "tokens_in": unit["usage"]["prompt_tokens"],
                                   "tokens_out": unit["usage"]["completion_tokens"]}))
        ep2 = rec["episode"] or {}
        print(f"state: {st['start_commit'][:10]} (cycle began {st['t0']}; inbox {st['inbox']})")
        print(f"exit {rec['exit']} · {rec['ended']} · {rec['seconds']} s · completed {rec['completed']} · "
              f"tokens {rec['usage']} · ${rec['usd']}")
        print(f"goal: {(ep2.get('intent') or {}).get('goal')}\nclaimed: {(ep2.get('finish') or {}).get('criterion_met')}")
        for c in rec["trace"]:
            print(f"  {c['tool']} {c['args'][:100]} -> {'ok' if c['ok'] else 'ERROR'} {c['tags']}")
        print(rec["diff"][:3000] or "(no file changes)")
        if not rec["completed"]:
            print(rec["output_tail"])
        return 0
    instance_root(args.name)
    change = _pairs(args.cand)
    try:
        t = trial.create(args.name, change, args.hypothesis, by="operator", episodes=args.episodes, n=args.n,
                         base=_pairs(args.base) or None, allow_empty=args.aa, model=args.model,
                         cycles=args.cycles, sleep_between=args.sleep)
    except trial.TrialError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    print(f"queued {t['id']} with {len(t['states'])} past cycles; `shaft trial work` runs it now, or the "
          f"scheduler does")
    return 0


def cmd_feedback(name: str | None, days: int | None) -> int:
    """Show current operator ratings without delivering them to an instance."""
    from . import cycles, feedback, web_chat
    if name is not None and name not in instance_names():
        print(f"no instance named {name!r}", file=sys.stderr)
        return 1
    rows = feedback.items(name)
    if days is not None:
        since = (datetime.now() - timedelta(days=days)).isoformat()
        rows = [r for r in rows if r["ts"] >= since]
    if not rows:
        print("No feedback.")
        return 0
    logged = None
    print("When | Instance | Thumb | Sent | Text | Reason")
    for row in rows:
        target, text = row["target"], "(gone)"
        if target["kind"] == "chat":
            chat = web_chat.load(target["chat"])
            if chat and chat["instance"] == row["instance"] and target["k"] < len(chat["turns"]):
                text = chat["turns"][target["k"]].get("content") or "(gone)"
        elif target["kind"] == "cycle":
            record = cycles.cycle(row["instance"], target["ts"])
            if record is not None:
                text = cycles.rating_text(record)
        else:
            if logged is None:
                logged = messages.history()
            text = next((m["text"] for m in reversed(logged)
                         if m["file"] == target["file"] and m["from"] == row["instance"]), "(gone)")
        sent = row["sent"]
        delivery = f"{sent['via']} {sent['ts'][:19].replace('T', ' ')}" if sent else "kept"
        thumb = "👍" if row["thumb"] == "up" else "👎"
        reason = " ".join(row["reason"].splitlines())
        first = text.splitlines()[0] if text else "(gone)"
        print(f"{row['ts'][:19].replace('T', ' ')} | {row['instance']} | {thumb} | {delivery} | {first} | {reason}")
    return 0


def _ux_source_lines(rows: list[dict]) -> dict:
    """Resolve source places against the checkout's first-parent history."""
    from bisect import bisect_left
    from functools import cache

    places = {(row["b"], row["at"]) for row in rows
              if row["k"] == "control" and "title" not in row and "at" in row}
    if not places:
        return {}
    found = {}
    try:
        commits = git("rev-list", "--first-parent", "--reverse", "HEAD").stdout.splitlines()

        @cache
        def build_at(index: int) -> int:
            return int(git("rev-list", "--count", commits[index]).stdout) + 100

        @cache
        def commit_for(build: int) -> str | None:
            index = bisect_left(range(len(commits)), build, key=build_at)
            return commits[index] if index < len(commits) and build_at(index) == build else None

        @cache
        def paths_at(commit: str) -> list[str]:
            return git("ls-tree", "-r", "--name-only", "-z", commit, "--", "apps/shaft/").stdout.split("\0")

        @cache
        def lines_at(commit: str, path: str) -> list[str]:
            result = git("show", f"{commit}:{path}", check=False)
            return result.stdout.split("\n") if result.returncode == 0 else []

        for build, place in places:
            file, number = place.split(" ", 1)[0].split(":")
            try:
                build_number, line_number = int(build), int(number)
            except ValueError:
                continue
            if commit := commit_for(build_number):
                matches = [path for path in paths_at(commit) if path.rsplit("/", 1)[-1] == file]
                if len(matches) == 1:
                    lines = lines_at(commit, matches[0])
                    if 1 <= line_number <= len(lines) and (line := lines[line_number - 1].strip()):
                        found[build, place] = line
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass  # The place is still useful if the checkout cannot resolve it.
    return found


def cmd_ux(args) -> int:
    from . import ux_log, ux_report

    if args.action == "clear":
        if not args.yes:
            if not sys.stdin.isatty():
                print("clearing the interaction log needs a confirmation: run it in a terminal, or add --yes",
                      file=sys.stderr)
                return 2
            try:
                confirmed = input("Type ux to clear the interaction log: ").strip() == "ux"
            except (EOFError, KeyboardInterrupt):
                confirmed = False
            if not confirmed:
                print("Interaction log kept.", file=sys.stderr)
                return 1
        print(f"Cleared {ux_log.clear()} daily interaction log files.")
    elif args.action == "raw":
        for row in ux_log.read(args.days):
            print(json.dumps(row, ensure_ascii=False))
    else:
        rows = [row for row in ux_log.read(args.days) if args.surface is None or row["srf"] == args.surface]
        report = ux_report.summarize(rows, source_lines=_ux_source_lines(rows))
        print(json.dumps(report, ensure_ascii=False) if args.json else ux_report.format_report(report))
    return 0


def cmd_codex(action: str, as_json: bool = False) -> int:
    from . import codexcli, planchannel
    if as_json and action not in ("login", "where"):
        print(f"shaft codex {action} has no --json", file=sys.stderr)
        return 2
    if action == "where":
        binary = codexcli.find_bin()
        if error := codexcli.bin_error(binary):
            if as_json:
                print(json.dumps({"path": None, "error": error}))
            else:
                print(error, file=sys.stderr)
            return 1
        print(json.dumps({"path": binary, "source": codexcli.bin_source()}) if as_json else binary)
        return 0
    home = Path(codexcli.HOME).expanduser().resolve()
    if action == "login":
        if as_json:
            return _codex_login_json(home)
        binary = codexcli.find_bin()
        if error := codexcli.bin_error(binary):
            print(error, file=sys.stderr)
            return 1
        try:
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
            home.chmod(0o700)
            return subprocess.run([os.path.abspath(binary), "login"], env=codexcli.login_env(binary, home)).returncode
        except OSError as e:
            print(f"Codex login failed: {e}", file=sys.stderr)
            return 1
    print("Codex login: " + ("present" if (home / "auth.json").is_file() else "missing; run shaft codex login"))
    rate = planchannel.saved_rate("codex")
    print("Weekly allowance: " + (f"{rate['used_percent']}% used" if rate is not None else "not observed yet"))
    print("Models: " + ", ".join(codexcli.models()))
    if (fault := planchannel.outage("codex")):
        print(("Codex security event: " if fault.get("security") else "Codex unavailable: ") + fault["reason"])
    return 0


def _codex_login_json(home: Path) -> int:
    """`shaft codex login --json`, for the Mac app (no terminal): `codex login --device-auth` in SHAFT's private Codex
    home, stdin closed. Print JSON lines with `codex` (the absolute executable path before launch), `url` (the page
    to open), `code` (the one-time code), and `say` (other output, up to 200 lines of 300 characters, never repeating the page or the code). Finish with
    `{"ok": true}` once the login is saved, or `{"ok": false, "error": …}` with the failure reason. The app opens
    the browser. SIGTERM, the app quitting, or 10 minutes without the code entered stop Codex."""
    from . import codexcli

    def emit(row: dict) -> None:
        print(json.dumps(row), flush=True)
    try:
        error = codexcli.bin_error(codexcli.find_bin())
        if error:
            ok = False
        else:
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
            home.chmod(0o700)
            ok, error = codexcli.device_login(home, emit)
    except OSError as e:
        ok, error = False, f"Codex login failed: {e}"
    except codexcli.LoginStopped as e:
        ok, error = False, f"Codex sign-in stopped ({e})"
    except BrokenPipeError:
        return 1                                     # nobody reads the answer any more
    try:
        emit({"ok": True} if ok else {"ok": False, "error": error})
    except BrokenPipeError:
        pass
    return 0 if ok else 1


def cmd_grok(action: str) -> int:
    from . import grokcli, planchannel
    home = Path(grokcli.HOME).expanduser().resolve()
    if action == "login":
        try:
            home.mkdir(parents=True, exist_ok=True, mode=0o700)
            home.chmod(0o700)
            env = grokcli.child_env(home, home)
            env["HOME"] = str(home)
            return subprocess.run([grokcli.BIN, "login"], env=env).returncode
        except OSError as e:
            print(f"Grok login failed: {e}", file=sys.stderr)
            return 1
    print("Grok login: " + ("present" if (home / "auth.json").is_file() else "missing; run shaft grok login"))
    print("Weekly allowance: not available programmatically")
    print("Models: " + ", ".join(grokcli.models()))
    if (fault := planchannel.outage("grok")):
        print(("Grok security event: " if fault.get("security") else "Grok unavailable: ") + fault["reason"])
    return 0


def cmd_claude(action: str) -> int:
    from . import claudecli, planchannel
    if action == "login":
        try:
            if claudecli.has_oauth_token():
                print(f"The stored {claudecli.OAUTH_TOKEN} takes precedence over interactive login. "
                      f"Run shaft secrets unset {claudecli.OAUTH_TOKEN} before shaft claude login.", file=sys.stderr)
                return 1
            config_dir = claudecli.home()
            env = claudecli.child_env(config_dir, config_dir)
            return subprocess.run([str(Path(claudecli.BIN).expanduser()), "auth", "login"], env=env).returncode
        except OSError as e:
            print(f"Claude login failed: {e}", file=sys.stderr)
            return 1
    status = claudecli.login_status()
    method = status.get("authMethod", "unknown")
    if method == "oauth_token":
        method = "long-lived token"
    print("Claude login: " + (f"present ({method})" if status.get("loggedIn")
                              else "missing; " + claudecli.login_help()))
    if expiry := claudecli.token_expiry():
        print(f"Estimated token expiry: {expiry.isoformat()}")
    rate = planchannel.saved_rate("claudecode")
    print("Weekly allowance: " + (f"{rate['used_percent']}% used" if rate is not None else "not observed yet"))
    print("Models: " + ", ".join(claudecli.models()))
    if (fault := planchannel.outage("claudecode")):
        print(("Claude security event: " if fault.get("security") else "Claude unavailable: ") + fault["reason"])
    return 0


def cmd_antigravity(action: str) -> int:
    from . import agycli
    if action == "login":
        try:
            home = agycli.home()
            # agy's own Google sign-in (the ACP terminal login), with the private home: the operator's ~/.gemini stays out.
            return subprocess.run([str(Path(agycli.BIN).expanduser()), "acp", "--login"],
                                  env=agycli.child_env(home, home)).returncode
        except OSError as e:
            print(f"Antigravity login failed: {e}", file=sys.stderr)
            return 1
    print("Antigravity login: " + ("present" if agycli.logged_in() else "missing; run shaft antigravity login"))
    print("Models: " + ", ".join(agycli.models()))
    if (fault := agycli.STATE.outage()):
        print(("Antigravity security event: " if fault.get("security") else "Antigravity unavailable: ") + fault["reason"])
    return 0


def main(argv: list[str]) -> int:
    try:
        return _main(argv)
    except (core.ToolSettingsError, core.StaleSetting) as e:
        print(e, file=sys.stderr)
        return 1


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="shaft", description="SHAFT supervisor")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("talk", help="chat with an instance in the terminal")
    p.add_argument("name", nargs="?", default=DEFAULT_INSTANCE)
    p.add_argument("--show-thinking", action="store_true")
    p.add_argument("--plain", action="store_true", help="plain line-by-line mode instead of the terminal client")
    p.add_argument("--as", dest="speaker", default="", metavar="NAME",
                   help="you are not the operator (e.g. --as \"Claude Code\"): recorded, so nothing you say is "
                        "remembered as the operator's")
    for verb, text in (("live", "one autonomous cycle with tools"), ("reflect", "one reflection (no tools)"),
                       ("sleep", "consolidate memory, personality, goals"),
                       ("recover", "write journal entries for conversations that have none yet")):
        p = sub.add_parser(verb, help=text)
        p.add_argument("names", nargs="*")
        p.add_argument("--all", action="store_true")
    sub.add_parser("tick", help="wake every instance once now (skipping any already awake)")
    p = sub.add_parser("wake", help="one scheduled wake of an instance (run by the scheduler; skipped if awake)")
    p.add_argument("name")
    p = sub.add_parser("api", help="OpenAI-compatible API for the instances, on your tailnet")
    p.add_argument("action", choices=["on", "off", "restart", "status", "key", "inbox-key", "serve"])
    p.add_argument("--force", action="store_true",
                   help="on/off/restart even if it would kill or cut off runs in progress")
    p.add_argument("--local", action="store_true", help="on: without Tailscale — allow the Mac app's local login, "
                                                        "expose nothing")
    p.add_argument("--json", action="store_true",
                   help="on, restart: one JSON object on stdout ({ok} or {ok: false, error})")
    p = sub.add_parser("secrets", help="the supervisor's .env secrets: set NAME (value on stdin), unset NAME, list "
                                       "(names only)")
    p.add_argument("action", choices=["set", "unset", "list"])
    p.add_argument("name", nargs="?")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")
    p = sub.add_parser("meetings", help="manage meeting recordings and name speakers")
    msub = p.add_subparsers(dest="action", required=True)
    for action in ("list", "show", "delete", "delete-audio", "import", "reprocess", "name", "file", "grant", "revoke",
                   "proposals"):
        q = msub.add_parser(action)
        q.add_argument("--json", action="store_true", help="one JSON object on stdout")
        if action in ("show", "delete", "delete-audio", "reprocess", "name", "file"):
            q.add_argument("id")
        if action in ("grant", "revoke"):
            q.add_argument("name")
        if action in ("file", "grant", "revoke"):
            target = q.add_mutually_exclusive_group(required=True)
            target.add_argument("alias", nargs="?")
            target.add_argument("--suggested" if action == "file" else "--unfiled", action="store_true")
        if action == "delete":
            q.add_argument("--forget-voices", action="store_true", help="also forget the voices learned in it")
        if action == "name":
            q.add_argument("label")
            q.add_argument("name")
        if action == "import":
            q.add_argument("file")
            q.add_argument("--title")
            q.add_argument("--mode", choices=("online", "inperson"), default="inperson")
    p = sub.add_parser("speakers", help="list, rename, or forget known meeting speakers")
    ssub = p.add_subparsers(dest="action", required=True)
    for action in ("list", "rename", "forget"):
        q = ssub.add_parser(action)
        q.add_argument("--json", action="store_true", help="one JSON object on stdout")
        if action != "list":
            q.add_argument("pid")
        if action == "rename":
            q.add_argument("name")
        if action == "forget":
            q.add_argument("--anonymise", action="store_true")
    p = sub.add_parser("provider", help="use PROVIDER: one consistent preset of every model the supervisor calls "
                                        "(openrouter, codex or custom); check PROVIDER: one live call per configured "
                                        "model of it. Never touches .env (shaft secrets sets the keys)")
    p.add_argument("action", choices=["use", "check"])
    p.add_argument("provider", choices=["openrouter", "codex", "custom"])
    p.add_argument("--model", help="codex: the instance model (default codex/gpt-6-astra) · custom: the model name")
    p.add_argument("--judge-model", help="custom: the judge's model (default: the same model)")
    p.add_argument("--base-url", help="custom: the OpenAI-compatible endpoint, e.g. https://host/v1")
    p.add_argument("--price-in", type=float, help="custom: dollars per million input tokens of --model")
    p.add_argument("--price-out", type=float, help="custom: dollars per million output tokens of --model")
    p.add_argument("--judge-price-in", type=float, help="custom: dollars per million input tokens of --judge-model")
    p.add_argument("--judge-price-out", type=float, help="custom: dollars per million output tokens of --judge-model")
    p.add_argument("--vision", action="store_true", help="custom: --model reads images (declares it in SHAFT_CUSTOM_VISION)")
    p.add_argument("--json", action="store_true", help="one JSON object per line on stdout")
    p = sub.add_parser("config", help="an instance's config.env as the operator: list it, set KEY=VALUE …, unset KEY …"
                                      " (one write, one commit; --expect refuses if a value changed since you looked)")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["set", "unset"])
    p.add_argument("items", nargs="*", help="set: KEY=VALUE … · unset: KEY …")
    p.add_argument("--expect", action="append", default=[], metavar="KEY=VALUE",
                   help="refuse unless KEY's value is still VALUE")
    p.add_argument("--expect-unset", action="append", default=[], metavar="KEY", help="refuse unless KEY is not set")
    p = sub.add_parser("settings", help="the supervisor's settings (knobs): list them with their value, source and "
                                        "default, set KEY=VALUE …, unset KEY … (.supervisor/settings.env; env > file > "
                                        "default; --expect refuses if a value changed since you looked)")
    p.add_argument("action", nargs="?", choices=["set", "unset"])
    p.add_argument("items", nargs="*", help="set: KEY=VALUE … · unset: KEY …")
    p.add_argument("--expect", action="append", default=[], metavar="KEY=VALUE",
                   help="refuse unless KEY's value in the file is still VALUE")
    p.add_argument("--expect-unset", action="append", default=[], metavar="KEY",
                   help="refuse unless KEY is not in the file")
    p.add_argument("--json", action="store_true", help="the listing as JSON (the web UI reads it)")
    p.add_argument("--from-web", action="store_true", help="refuse the settings only a terminal may set (ports, paths)")
    p = sub.add_parser("drive", help="an instance's drive.md (what it is for): show it, set --file FILE, or remove it "
                                     "(the default drive applies); --expect-sha from `shaft drive <name>`")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["set", "remove", "proposals", "accept", "reject"])
    p.add_argument("--file")
    p.add_argument("--expect-sha")
    p.add_argument("id", nargs="?")
    p.add_argument("--reason")
    p = sub.add_parser("docs", help="an instance's documents (notes/docs/*.md, shown beside the web chat): list them, "
                                    "show PATH, set PATH --file FILE --expect-sha SHA (none for a new one), or "
                                    "rm PATH --expect-sha SHA; its next "
                                    "run commits your edit with its notes")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["show", "set", "rm", "comments"])
    p.add_argument("path", nargs="?", help="inside notes/docs/, e.g. plan.md")
    p.add_argument("--file")
    p.add_argument("--expect-sha")
    p.add_argument("--sync", action="store_true")
    p = sub.add_parser("archive", help="the document archive: list; add INSTANCE PATH; folder INSTANCE [FOLDER] [--off] (new "
                                       "documents there enter by themselves); show ID; versions ID [N]; trash, untrash or "
                                       "delete ID; moved ID PATH; lead INSTANCE PATH (the archive's version counts, the file is "
                                       "the instance's copy); release [INSTANCE [PATH]] (the way back; --yes for all); "
                                       "access INSTANCE [SECTION or all, read, propose, write or off] (what it may see); "
                                       "sections; section NAME, or ID NAME to rename it, or ID --off; "
                                       "move ID SECTION [--yes]; proposals INSTANCE [ID]; accept or discard INSTANCE ID; backup; backups; "
                                       "export FOLDER; check [FOLDER]; "
                                       "restore FOLDER or BACKUP [--dry-run | --yes]")
    p.add_argument("action", nargs="?", choices=["list", "add", "folder", "show", "versions", "trash", "untrash", "delete",
                                                 "access", "sections", "section", "move", "moved", "lead", "release", "proposals", "accept", "discard", "backup", "backups",
                                                 "export", "check", "restore"])
    p.add_argument("args", nargs="*")
    p.add_argument("--off", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="check a restore and show what it would do")
    p.add_argument("--seen", default="", metavar="TOKEN", help="move: as the run without --yes showed it")
    p = sub.add_parser("cycle", help="start one cycle of an idle instance now, including one in a quiet conversation, "
                                     "detached (as shaft top's c and the web UI do); refused if it is paused or already awake")
    p.add_argument("name")
    p = sub.add_parser("recap", help="write each instance's one-line recap now (what it is doing, what it did in the "
                                     "last hour), by a small model; shown by shaft top and the web UI")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("work", help="list autonomous work for an instance (all by default)")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("waits", help="what NAME is waiting for from others; close ID")
    p.add_argument("name")
    p.add_argument("action", nargs="?")
    p.add_argument("ids", nargs="*")
    p = sub.add_parser("alerts", help="control panel alerts (dismiss ID…); NAME [list|cancel ID] for urgent alerts")
    p.add_argument("action", nargs="?", help="dismiss, or the instance name")
    p.add_argument("ids", nargs="*")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("web", help="the web UI for managing the instances, on your tailnet: on [--local], off, "
                                   "status, pair [--name NAME] (a one-time link for a browser; --local: the Mac app on "
                                   "this Mac, directly), unpair DEVICE|--all")
    p.add_argument("action", choices=["on", "off", "restart", "status", "pair", "unpair", "serve"])
    p.add_argument("device", nargs="?", help="unpair: the browser's id or name (shaft web status lists them)")
    p.add_argument("--name", help="pair: what to call this browser (e.g. laptop, phone)")
    p.add_argument("--all", action="store_true", help="unpair: every browser")
    p.add_argument("--local", action="store_true", help="on: without Tailscale (SHAFT_WEB_LOCAL=on, /app/v1 at "
                                                        "127.0.0.1); pair: the Mac app on this Mac, no link")
    p.add_argument("--json", action="store_true", help="pair, on (tailnet), restart: one JSON object on stdout")
    p.add_argument("--force", action="store_true",
                   help="on, restart: even while an instance is replying (the reply is cut off)")
    p = sub.add_parser("telegram", help="talk with each instance from Telegram, one bot per instance, one paired account")
    p.add_argument("action", choices=["on", "off", "restart", "status", "token", "pair", "unpair", "serve"])
    p.add_argument("name", nargs="?", help="token: the instance the bot is for")
    p.add_argument("--json", action="store_true", help="pair: one JSON line with the code")
    p.add_argument("--force", action="store_true",
                   help="on, restart: even while an instance is replying (the reply is cut off)")
    p = sub.add_parser("grok", help="Grok plan login and status")
    p.add_argument("action", choices=["login", "status"])
    p = sub.add_parser("codex", help="Codex plan login, status and executable location")
    p.add_argument("action", choices=["login", "status", "where"])
    p.add_argument("--json", action="store_true",
                   help="login: device sign-in as JSON lines; where: executable path and source")
    p = sub.add_parser("claude", help="Claude plan (claude -p on your own subscription) login and status")
    p.add_argument("action", choices=["login", "status"])
    p = sub.add_parser("antigravity", help="Antigravity plan (Gemini through agy on your own subscription) login and status")
    p.add_argument("action", choices=["login", "status"])
    p = sub.add_parser("migrate", help="move a SHAFT setup to a new Mac (docs/migration.md): source --to HOST [--check], "
                                       "or target [--check]")
    p.add_argument("role", choices=["source", "target"])
    p.add_argument("--to", help="source: the new Mac (its .local or tailnet name)")
    p.add_argument("--check", action="store_true", help="run only the read-only checks; write nothing")
    p = sub.add_parser("model", help="SHAFT's own Bonsai 2 model server (launchd service)")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--force", action="store_true", help="on/off even if it would kill or cut off runs in progress")
    p = sub.add_parser("embed", help="SHAFT's embedding service for memory search (launchd service)")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--force", action="store_true", help="on/off even if it would kill or cut off runs in progress")
    p = sub.add_parser("listen", help="SHAFT's meeting transcription worker (launchd service)")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--force", action="store_true", help="on/off even if a meeting is processing")
    p = sub.add_parser("speech", help="server voices for the apps (Apple Silicon)")
    speech_sub = p.add_subparsers(dest="action", required=True)
    q = speech_sub.add_parser("on", help="set up Pocket and optionally ZONOS")
    q.add_argument("--zonos", action="store_true", help="also install ZONOS3-Mini")
    speech_sub.add_parser("off", help="turn both engines off and keep their files")
    speech_sub.add_parser("status", help="show the speech engines' state and model sizes")
    p = sub.add_parser("autonomy", help="the autonomous schedule (SHAFT's scheduler service): on, off, status; "
                                        "restart: once its runs end, cutting none (a deploy)")
    p.add_argument("action", choices=["on", "off", "status", "serve", "restart"])
    p.add_argument("--force", action="store_true", help="on/off even if it would kill or cut off runs in progress")
    p.add_argument("--within", type=int, metavar="MIN", help="restart: give up (cutting nothing) after MIN minutes "
                   "(default: the sleep's and a cycle's budgets, SHAFT_SLEEP_TIMEOUT_S + SHAFT_CYCLE_TIMEOUT_S)")
    p.add_argument("--wait", action="store_true", help="restart: return once the new scheduler runs (or it gave up)")
    p.add_argument("--cancel", action="store_true", help="restart: withdraw a pending restart")
    p = sub.add_parser("redact", help="scrub secret values and credential fields from all of an instance's journal, "
                                      "episodes and messages, under its run lock (each run scrubs what it wrote itself)")
    p.add_argument("name")
    p = sub.add_parser("watchdog", help="check the scheduler from its independent launchd job")
    p.add_argument("action", choices=["check"])
    p = sub.add_parser("top", help="live view of every instance, the services and the messages between instances; "
                                   "starts a cycle for an idle one (q quits)")
    p.add_argument("--once", action="store_true", help="print one snapshot as text and exit")
    p = sub.add_parser("status", help="how the instances are doing")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("log", help="recent journal entries")
    p.add_argument("name", nargs="?", default=DEFAULT_INSTANCE)
    p.add_argument("-n", type=int, default=3)
    p = sub.add_parser("review", help="what the instances did in the last hours and what of it was worth anything "
                                      "(judged value, success, repeated goals, the cycles worth reading)")
    p.add_argument("names", nargs="*")
    p.add_argument("--hours", type=float, default=24)
    p = sub.add_parser("stats", help="an instance's measured performance (judge + calibration)")
    p.add_argument("name", nargs="?", default=DEFAULT_INSTANCE)
    p = sub.add_parser("judge", help="judging: 'backfill' asks cycles judged before for the ratings and value they lack; "
                                     "'catch' reports planted delivery failures; 'second' runs the second judge; 'value-regrade' re-asks only value (paid); "
                                     "'pushback-outcome' previews later outcomes, --write pays and stores apart")
    p.add_argument("action", choices=["backfill", "second", "value-regrade", "pushback-outcome", "catch"])
    p.add_argument("names", nargs="*")
    p.add_argument("--days", type=int, default=3, help="pushback-outcome: minimum cycle age in days")
    p.add_argument("--write", action="store_true", help="pushback-outcome: pay for judgments and store apart")
    p.add_argument("--min-value", type=int, default=0, help="value-regrade: minimum stored value")
    p.add_argument("--value-for", default="own_capability,own_record", help="value-regrade: comma-separated beneficiaries")
    p.add_argument("--since", default="", help="value-regrade/pushback-outcome: cycles since DATE (ISO format)")
    p.add_argument("--limit", type=int, default=None, help="value-regrade: newest N matching cycles")
    p = sub.add_parser("battery", help="the capability battery: run, report, recall, backup, new, check, off|on per instance")
    p.add_argument("action", choices=["run", "report", "recall", "backup", "new", "check", "off", "on", "perturbation"])
    p.add_argument("names", nargs="*")
    p.add_argument("--until", default="", help="run: stop at this time (HH:MM), like the night window")
    p.add_argument("--only", default="", help="run: only these categories (comma-separated)")
    p.add_argument("--no-control", action="store_true", help="run: skip the control")
    p.add_argument("--control-only", action="store_true",
                   help="run: only the control, on coding and research (checks the items discriminate)")
    p.add_argument("--limit", type=int, default=None, help="run: at most this many items")
    p.add_argument("--force", action="store_true", help="recall: write new questions (starts a new era)")
    p = sub.add_parser("memory-exam", help="score recall and search on operator-approved questions")
    exam = p.add_subparsers(dest="action", required=True)
    for action in ("run", "report", "check"):
        command = exam.add_parser(action)
        command.add_argument("name")
        if action == "run":
            command.add_argument("--label", default="", help="label for this result")
            command.add_argument("--drafts", action="store_true", help="include unapproved questions")
            command.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("night-replay", help="replay the day's worst judged cycles with the judge's first error shown "
                       "(cloud-model instances, night window; #5)")
    p.add_argument("action", choices=["run", "report"])
    p.add_argument("names", nargs="*")
    p.add_argument("--until", default="", help="run: stop at this time (HH:MM), like the night window")
    p.add_argument("--dry-run", action="store_true", help="run: show eligibility, picks and the cap; no model call")
    p = sub.add_parser("surprise", help="unexpected tool results, their recurrence, live cost (the surprise baseline)")
    p.add_argument("names", nargs="*")
    p.add_argument("--freeze", action="store_true", help="also write the baseline the surprise loop is judged against")
    p = sub.add_parser("surprise-rejudge", help="re-judge the cycles before the surprise loop with its judge fields, "
                       "into judgments/<name>-surprise-baseline.jsonl (paid; --dry-run counts and prices it first)")
    p.add_argument("names", nargs="+")
    p.add_argument("--dry-run", action="store_true", help="count the cycles and estimate the cost; no judge call")
    p.add_argument("--limit", type=int, default=None, help="the newest this many cycles per instance (a re-run judges only "
                   "what they still lack)")
    p.add_argument("--report", action="store_true", help="only print the comparison with the stored verdicts")
    p.add_argument("--control", action="store_true", help="the M2 control: re-judge the baseline's cycles by the same "
                   "judge without the surprise fields, into judgments/<name>-surprise-control.jsonl, and compare")
    p = sub.add_parser("surprise-report", help="the surprise loop's acceptance window: P1-P5 against the frozen "
                       "baseline, and how each sleep handled the surprises")
    p.add_argument("names", nargs="*")
    p.add_argument("--since", required=True, help="when the window began (M3 live): YYYY-MM-DD or YYYY-MM-DDTHH:MM")
    p.add_argument("--until", default="", help="when it ends (default: now)")
    p.add_argument("--min-cycles", type=int, default=30, help="judged cycles the window needs (§4.1: shaft 30)")
    # Measurements and kill tests (read the record; only anchoring pays a judge,
    # only experiment replays cycles)
    p = sub.add_parser("consults", help="what each instance spent consulting other models, per model and run, and how "
                       "its consulted cycles fared")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("compression", help="offline memory compression assay with held-out recall (#113)")
    p.add_argument("name")
    p.add_argument("--since", default="", help="inclusive sleep date: YYYY-MM-DD")
    p = sub.add_parser("metacog", help="how well each instance's confidence tells its met cycles from its missed ones: "
                       "AUROC (clauses apart), bias, resolution, meta-I, by domain, paired v3, claim confusion "
                       "matrix and doubt/first-error alignment (A1, #98)")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("anchoring", help="does the judge follow the instance's own claim? The same judge grades sampled "
                       "cycles sighted, re-asked and with the claim withheld (A0; paid: --dry-run prices it first)")
    p.add_argument("names", nargs="+")
    p.add_argument("--n", type=int, default=40, help="cycles per instance (default 40; a re-run asks only what is missing)")
    p.add_argument("--bare", action="store_true", help="also the arm with the whole report withheld")
    p.add_argument("--dry-run", action="store_true", help="count and price the judge calls; ask nothing")
    p.add_argument("--report", action="store_true", help="only print the comparison")
    p = sub.add_parser("attention", help="where each instance said it would look, and where it looked (B3)")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("commitments", help="each instance's promises: kept (checked against its record), broken, "
                       "overdue (C2)")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("provenance", help="where each instance's facts come from, checked against its tool results (C3)")
    p.add_argument("names", nargs="*")
    p = sub.add_parser("experiment", help="kill tests of the self-knowledge mechanisms: cards, attention, commitments, forecast "
                       "(knob trials), addons (add-ons together), monitors, choice-blindness, privileged, recognition and "
                       "resource-shock; --report shows results")
    p.add_argument("item", choices=["cards", "attention", "commitments", "forecast", "addons", "monitors",
                                   "choice-blindness", "privileged", "recognition", "resource-shock"])
    p.add_argument("name")
    p.add_argument("--n", type=int, default=None, help="past cycles (knob trials: per trial; choice-blindness: four "
                   "presentations per cycle; otherwise: states; default 30 for addons, 6 for other items)")
    p.add_argument("--k", type=int, default=3, help="independent replays per privileged state (default 3)")
    p.add_argument("--max-usd", type=float, default=5.0, help="privileged/recognition: dollars this run may spend "
                   "(default 5; charged as the operator's, not to the instance's trial budget)")
    p.add_argument("--cycles", type=int, default=6, help="resource-shock: consecutive cycles per arm (minimum 3)")
    p.add_argument("--model", default="", help="replays' model (default: the trial default; "
                   "monitors/choice-blindness: cloud fallback)")
    p.add_argument("--dry-run", action="store_true", help="say what would run; replay nothing")
    p.add_argument("--report", action="store_true", help="only print the result so far")
    p.add_argument("--channel", choices=["base_rate", "surprises", "envelope"],
                   help="monitors only: intervene on just this channel (default: each separately)")
    p.add_argument("--since", help="addons only: inclusive ISO date (default: 30 days ago)")
    p = sub.add_parser("feedback", help="current operator ratings, newest first")
    p.add_argument("name", nargs="?")
    p.add_argument("--days", type=int, help="only ratings from the last N days (default: all)")
    p = sub.add_parser("ux", help="report on the native apps' interaction log")
    p.add_argument("--days", type=core.positive_int, default=7, help="local arrival days (default: 7)")
    p.add_argument("--surface", choices=("iphone", "ipad", "mac", "carplay"))
    p.add_argument("--json", action="store_true", help="print the summary as JSON")
    ux = p.add_subparsers(dest="action")
    raw = ux.add_parser("raw", help="print deduplicated interaction log rows as JSON lines")
    raw.add_argument("--days", type=core.positive_int, default=7, help="local arrival days (default: 7)")
    clear = ux.add_parser("clear", help="delete the server's interaction log")
    clear.add_argument("--yes", action="store_true", help="skip the confirmation")
    p = sub.add_parser("inbox", help="messages instances sent you")
    p.add_argument("--clear", action="store_true", help="archive notes (questions stay until answered)")
    p = sub.add_parser("reply", help="answer an explicit, quoted, or oldest open question (or message it)")
    p.add_argument("name")
    p.add_argument("text")
    p.add_argument("--question", metavar="FILE", help="which open question to answer, as shaft inbox names it; "
                   "default: the one the text quotes, else the oldest")
    p = sub.add_parser("send", help="message an instance")
    p.add_argument("name")
    p.add_argument("text")
    for verb, text in (("drift", "how an instance's personality changed, and distance to others"),
                       ("distinct", "blind test: can the judge tell the instance from the bare base model?"),
                       ("dataset", "export an instance's experiences for fine-tuning"),
                       ("finetune", "train + judge a LoRA adapter on an instance's experiences (MLX)")):
        p = sub.add_parser(verb, help=text)
        p.add_argument("name", nargs="?", default=DEFAULT_INSTANCE)
        if verb == "distinct":
            p.add_argument("--strict", action="store_true",
                           help="also judge answers stripped of specifics (voice, not memory)")
        if verb == "finetune":
            p.add_argument("--iters", type=int)
            p.add_argument("--evaluate", metavar="ADAPTER", help="only (re-)judge an existing adapter")
            p.add_argument("--min-examples", type=int, default=finetune.MIN_EXAMPLES,
                           help="lower only for a pipeline check; the result is labelled as such")
    p = sub.add_parser("breed", help="a child from two instances' recombined genes, with a fresh mind")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("child")
    p = sub.add_parser("mind", help="an instance's private mind store: status, backfill and check (on a copy, or "
                                    "before a cutover), cutover (one instance, when idle), guard (the project's "
                                    "pre-push hook refusing instance/* branches)")
    p.add_argument("action", choices=["status", "backfill", "check", "cutover", "guard"])
    p.add_argument("names", nargs="*")
    p.add_argument("-n", type=int, default=20, help="check, cutover: past live cycles compared")
    p.add_argument("--project", type=Path, default=None,
                   help="backfill, check: a copy of the project repository (git clone --mirror) instead of the real one")
    sub.add_parser("list", help="list instances")
    sub.add_parser("setup", help="create missing worktrees for template and instance branches")
    p = sub.add_parser("install", help="the fresh-Mac install steps after the clone (git identity, setup, api and web "
                                       "on this Mac only, scheduler); one JSON line per step with --json")
    p.add_argument("--operator", required=True, help="your name (the git author when none is set)")
    p.add_argument("--email", help="the git author's email (default: user@host.local)")
    p.add_argument("--json", action="store_true", required=True, help="one JSON object per step on stdout")
    p = sub.add_parser("deploy", help="move this checkout onto release TAG as docs/deploy.md says (fast-forward main and "
                                      "the template, update the instances, drain-restart the scheduler, restart api, "
                                      "web and telegram when no conversation is open); one JSON line per step")
    p.add_argument("tag", nargs="?", help="the release tag, vX.Y.Z (its template commit is template-vX.Y.Z)")
    p.add_argument("--check", action="store_true", help="only say the newest release on origin this could move to")
    p.add_argument("--local", action="store_true",
                   help="with --check: ask nothing of origin, only say a deploy left unfinished here")
    p.add_argument("--services-only", action="store_true",
                   help="only the services and verify steps: the retry after a deploy that waited for conversations")
    p.add_argument("--json", action="store_true", required=True, help="one JSON object per step on stdout")
    p = sub.add_parser("restart", help="drain the scheduler and restart the running server services, web last")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")
    p.add_argument("--from-web", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--force", action="store_true",
                   help="now: interrupt the open conversations and a reply, and kill the scheduler's runs")
    p = sub.add_parser("update", help="merge the template into instances (only when idle; gate-tested)")
    p.add_argument("names", nargs="*")
    p.add_argument("--all", action="store_true")
    p = sub.add_parser("new", help="create an instance")
    p.add_argument("name")
    p.add_argument("--from", dest="source", help="fork code, skills and plugins (not memory) from this instance")
    p.add_argument("--seed", action="store_true",
                   help="with --from: also start knowing what the parent knows about you (its people file and "
                        "facts, marked as its own), never what it is")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout: ok, name, branch, worktree, paused")
    p.add_argument("--paused-until-first-reply", choices=["resume", "stay"], metavar="{resume,stay}",
                   help="create it paused, with a marker saying what to do once you have answered its welcome")
    p = sub.add_parser("first-reply", help="for an instance created with --paused-until-first-reply: what your first "
                                           "answered reply does (resume: it works on its own; stay: it stays paused)")
    p.add_argument("name")
    p.add_argument("then", choices=["resume", "stay"])
    p.add_argument("--json", action="store_true", help="one JSON object on stdout: ok, name, then (or error)")
    for verb in ("pause", "resume"):
        p = sub.add_parser(verb, help=f"{verb} autonomous runs (all, or one instance)")
        p.add_argument("name", nargs="?")
    p = sub.add_parser("kill", help="pause an instance and stop everything it is running now (cycle, reply, job, "
                                    "battery, trial replay); its runs settle as usual (gate, commit). shaft resume undoes it")
    p.add_argument("name")
    p.add_argument("--wait", type=float, default=120, help="seconds to wait for its runs to settle (default 120)")
    p = sub.add_parser("delete", help="remove an instance and every trace of it, after archiving it in "
                                      ".supervisor/deleted/ (refused while it runs: shaft kill first)")
    p.add_argument("name")
    p.add_argument("--yes", action="store_true", help="no question (otherwise you type its name to confirm)")
    p.add_argument("--no-archive", action="store_true", help="keep no archive: its mind is gone for good")
    p.add_argument("--unsaved", default="", metavar="TOKEN", help="with --yes: delete it although the documents listed by "
                   "the refusal that gave this token are not in the document archive, or not up to date there")
    p = sub.add_parser("limits", help="show the wake interval and show or set the daily cloud and consult caps "
                                      "for an instance ('off' restores the default cap)")
    p.add_argument("name", nargs="?")
    p.add_argument("limit", nargs="?", choices=["cloud-cap", "consult-cap"])
    p.add_argument("value", nargs="?", help="dollars or off")
    p = sub.add_parser("jobs", help="instances' scheduled jobs (their own plugins on a timer): list, or switch an "
                                    "instance's jobs on/off")
    p.add_argument("name", nargs="?")
    p.add_argument("action", nargs="?", choices=["on", "off"])
    p = sub.add_parser("job", help="(the scheduler's) run one scheduled job now: job run <name> <plugin>")
    p.add_argument("action", choices=["run"])
    p.add_argument("name")
    p.add_argument("plugin")
    p = sub.add_parser("tools", help="an instance's supervisor tools: list them, or switch one on/off")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["on", "off"])
    p.add_argument("tool", nargs="?")
    p = sub.add_parser("channel", help="where an instance's messages alert you: auto (where you last wrote to it), web "
                                       "or telegram; alone shows it and where a message would go now")
    p.add_argument("name")
    p.add_argument("value", nargs="?", choices=["auto", "web", "telegram"])
    p = sub.add_parser("orders", help="an instance's standing orders (decisions that stay decided): list them, add "
                                      "TEXT, or drop ID; it is shown them every run and its messages to you are checked "
                                      "against them")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["list", "add", "drop"])
    p.add_argument("text", nargs="*", help="add: the order, verbatim; drop: its id (o3)")
    p.add_argument("--via", choices=["cli", "web", "app"], default="cli", help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("secret", help="an instance's own keys: give it one (value read from your terminal), list, delete")
    p.add_argument("name")
    p.add_argument("action", choices=["set", "login", "code", "devices", "google", "list", "delete", "account", "show"],
                   help="login: fill in or approve a login (secret_login); code: a one-time code; devices: a cloud "
                        "login's device grants; google: its own Google account; account: change a saved account using "
                        "JSON on stdin; show: reveal an account password on your terminal")
    p.add_argument("key", nargs="?")
    p.add_argument("address", nargs="?", help="google: the instance's own Google address (never one of yours)")
    p.add_argument("--hosts", default="", help="comma-separated hosts the key may be sent to (google: from the scope)")
    p.add_argument("--client", default="", help="google: the OAuth client in .env (GMAIL_<CLIENT>_CLIENT_ID/_SECRET)")
    p.add_argument("--scope", default="gmail.modify",
                   help="google: gmail.modify (read, send, label, trash its mail) or drive (its Drive, Sheets, Docs and "
                        "Slides)")
    p.add_argument("--header", default="Authorization")
    p.add_argument("--scheme", default="Bearer", help="e.g. Bearer, token; '' for the raw value")
    p.add_argument("--json", action="store_true", help="set, list and delete: one JSON object with key metadata")
    p.add_argument("--refuse-existing", action="store_true", help="set: refuse a name that already exists")
    p.add_argument("--protect-google", action="store_true", help="set: refuse to replace a Google login or a login "
                                                                 "with a password")
    p.add_argument("--allow", default=None, help="devices: comma-separated ids of the devices it may use, or 'none'")
    p.add_argument("--commands", choices=["on", "off"], default=None,
                   help="devices: with --allow, whether it may also command them (default off: it only reads)")
    p.add_argument("--digest", default="", help=argparse.SUPPRESS)   # login: what the app showed when it was filled in
    p.add_argument("--cloud", action="store_true", help=argparse.SUPPRESS)   # login: the app showed its cloud part
    p.add_argument("--account", action="store_true", help=argparse.SUPPRESS)   # login: the app showed its account
    p = sub.add_parser("share", help="folders of yours an instance may read, each seen as shared/<name>/ (read-only "
                                     "unless --write): give folders to add them; 'off <folder>' removes one, 'off' alone all")
    p.add_argument("name")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--write", dest="write", action="store_const", const=True, default=None,
                      help="it may also change, add and delete files in them (a folder already shared: from now on)")
    mode.add_argument("--read-only", dest="write", action="store_const", const=False,
                      help="it may only read them (the default for a new folder)")
    p.add_argument("folders", nargs="*", help="directories to add, or 'off' [a folder or its shared/ label]")
    p = sub.add_parser("browser", help="the Chromium every instance browses with: 'install "
                                       "[--playwright X.Y.Z]' (re)installs it; alone shows it and each profile")
    p.add_argument("action", nargs="?", choices=["install"])
    p.add_argument("--playwright", default=None, help="install: the Playwright version (default: the supervisor's pin)")
    p = sub.add_parser("google", help="your Google accounts, for mail, calendar and Drive: 'client <name>' (a Desktop "
                                      "app OAuth client from its downloaded JSON, on stdin), 'login <alias> <address> "
                                      "[--client <name>]' (reads, calendar writes and mail drafts), 'migrate' (from .supervisor/mail/); "
                                      "alone lists them with their clients and granted scopes")
    p.add_argument("action", nargs="?", choices=["client", "login", "migrate"])
    p.add_argument("alias", nargs="?", help="with login: the account's alias (e.g. work); with client: the client's "
                                            "name (GMAIL_<NAME>_CLIENT_ID/_SECRET), its downloaded JSON on stdin")
    p.add_argument("address", nargs="?", help="with login: its address")
    p.add_argument("--client", default="", help="with login: the OAuth client (GMAIL_<CLIENT>_CLIENT_ID/_SECRET in .env); "
                                                "default: the alias. One per Google organisation: personal Google needs its own")
    p.add_argument("--json", action="store_true", help="client, login: one JSON object per line on stdout (login: "
                                                       "the consent URL first, opened by the caller)")
    p = sub.add_parser("mail", help="your Gmail an instance may read, one label at a time or the whole mailbox "
                                    "(label '*'): '<name> grant|revoke|grant-draft|revoke-draft <alias> <label>', "
                                    "'<name> off', '<name>' shows; alone lists all "
                                    "(accounts: shaft google). '<name> watch|unwatch <alias> <label>' chooses the "
                                    "labels its mail watch tells it about, among those it reads; '<name> unwatch "
                                    "<alias>' watches all of them again")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", help="grant, revoke, grant-draft, revoke-draft, watch, unwatch, off")
    p.add_argument("alias", nargs="?", help="the account alias")
    p.add_argument("label", nargs="?", help="the Gmail label, or '*' for the whole mailbox")
    p = sub.add_parser("gdrive", help="your Drive an instance may read: '<name> grant <alias> [--all]', "
                                      "'<name> revoke <alias>', '<name> off'; alone lists accounts and grants")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("grant", "revoke", "off"))
    p.add_argument("alias", nargs="?", help="the Google account alias")
    p.add_argument("--all", dest="all_reach", action="store_true", help="include everything shared from outside")
    p = sub.add_parser("gdocs", help="Google Docs an instance may propose changes to")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("pick", "grant", "revoke", "off"))
    p.add_argument("alias", nargs="?", help="the Google account alias")
    p.add_argument("document", nargs="?", help="a Google Docs link or document ID")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("gchat", help="your Google Chat an instance may read: '<name> grant|revoke <alias>', "
                                     "'<name> grant-send|revoke-send <alias>' (drafts it sends only when you ask), "
                                     "'<name> sign|unsign <alias>' (sign its messages), "
                                     "'<name> off'; alone lists accounts and grants")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("grant", "revoke", "grant-send", "revoke-send", "sign", "unsign", "off"))
    p.add_argument("alias", nargs="?", help="the Google account alias")
    p = sub.add_parser("messenger", help="your Signal and WhatsApp conversations an instance may read: '<name> grant "
                                         "signal|whatsapp <conversation>|--all', '<name> revoke <app> [<conversation>|"
                                         "--all]', '<name> off'; --chats <app> lists yours; --allow signal asks macOS for "
                                         "Signal's key; alone shows both apps and the grants")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("grant", "revoke", "off"))
    p.add_argument("app", nargs="?", help="signal or whatsapp")
    p.add_argument("chat", nargs="?", help="a conversation: its handle (--chats) or its exact name")
    p.add_argument("--all", dest="every", action="store_true", help="every conversation of the app, future ones too")
    p.add_argument("--chats", choices=("signal", "whatsapp"), help="list your conversations in this app")
    p.add_argument("--allow", choices=("signal",), help="ask macOS to let SHAFT read Signal's key, at this Mac")
    p = sub.add_parser("claude-notes", help="whether your Claude sessions may leave notes in an instance's inbox "
                                            "(shaft mcp): '<name> on|off'; alone lists them")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("contacts", help="show and manage the operator's Contacts")
    contact_commands = p.add_subparsers(dest="action")
    contact_commands.add_parser("setup", help="install Contacts encryption")
    mailbox = contact_commands.add_parser("mailbox", help="configure an invitation mailbox")
    mailbox_commands = mailbox.add_subparsers(dest="mailbox_action", required=True)
    mailbox_commands.add_parser("set", help="set the mailbox origin and read the admin key on stdin").add_argument("origin")
    mailbox_commands.add_parser("off", help="turn off new invitations from this server")
    contact_commands.add_parser("stop", help="hold Contacts")
    contact_commands.add_parser("resume", help="resume Contacts")
    contact_commands.add_parser("remove", help="remove a contact").add_argument("id")
    p = sub.add_parser("reminders", help="whether an instance may set reminders shown in your apps: '<name> on|off'; "
                                         "alone lists the switches and the active reminders")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("event-threads", help="whether an instance's relevant calendar events open as threads it "
                                             "prepares: '<name> on|off' or '<name> quiet on|off'; "
                                             "alone lists the switches")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off", "quiet"))
    p.add_argument("quiet_action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("wake-on-messages", help="wake on messages from other instances at interval 0: "
                                                "'<name> on|off'; alone lists the switches")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("plan-fallback", help="use a fallback model if the plan fails: "
                                            "'<name> on|off'; alone lists the switches")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("location", help="whether an instance sees where you are, as the iPhone and Mac apps share it: "
                                        "'<name> on|off'; 'forget' deletes every report kept; alone lists the "
                                        "switches and the last report")
    p.add_argument("target", nargs="?", help="an instance, or forget")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("ask-first", help="ask before actions that are hard to undo: '<name> on|off'; "
                                         "alone lists the switches")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p = sub.add_parser("allowances", help="what the operator let an instance repeat without a card for a while: '<name>' "
                                          "lists it with the last attempts, '<name> stop <id>' ends one")
    p.add_argument("target", help="an instance")
    p.add_argument("action", nargs="?", choices=("stop",))
    p.add_argument("ident", nargs="?", help="the allowance's id")
    p = sub.add_parser("remarkable", help="the operator's reMarkable through its cloud: 'setup', 'pair' (the one-time "
                                          "code on stdin), 'unpair', '<name> on|off'; alone shows the pairing and "
                                          "the switches")
    p.add_argument("target", nargs="?", help="setup, pair, unpair or an instance")
    p.add_argument("action", nargs="?", choices=("on", "off"))
    p.add_argument("--json", action="store_true", help="one JSON object (the apps)")
    p = sub.add_parser("apple-reminders", help="Apple Reminders list grants and permission on this Mac")
    p.add_argument("target", nargs="?")
    p.add_argument("action", nargs="?", choices=("on", "off", "allow", "deny"))
    p.add_argument("list", nargs="?")
    p.add_argument("--ask", action="store_true")
    p.add_argument("--id", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("printing", help="which of this Mac's printers an instance may print on: "
                                        "'<name> allow|deny <printer>', '<name> on' (default printer), "
                                        "'<name> off'; alone lists the grants and this Mac's printers")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off", "allow", "deny"))
    p.add_argument("printer", nargs="?", help="a printer name from this Mac")
    p = sub.add_parser("tabs", help="read the operator's open browser tabs through the SHAFT extension")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off", "alone", "act", "never", "allow"))
    p.add_argument("value", nargs="?", default="", help="on or off for alone or act, a host for never or allow")
    p = sub.add_parser("screen", help="let an instance look at your Mac's front window or screen when you ask, "
                                      "through the SHAFT app on that Mac")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("on", "off", "alone", "never", "allow"))
    p.add_argument("value", nargs="?", default="", help="on or off for alone, an app's bundle id for never or allow")
    p = sub.add_parser("shortcuts", help="which of your Shortcuts (the macOS app) an instance may run: "
                                         "'<name> grant|revoke <shortcut>', '<name> off'; --available lists this "
                                         "Mac's; alone lists the grants")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("--available", action="store_true", help="list this Mac's shortcuts with their identifiers")
    p.add_argument("action", nargs="?", choices=("grant", "revoke", "off"))
    p.add_argument("shortcut", nargs="?", help="its name or identifier (shaft shortcuts available)")
    p = sub.add_parser("ssh", help="the hosts an instance may reach over SSH: '<name> add <host name> user@host[:port]', "
                                   "'<name> test|ask|free|trust|remove <host name>', '<name> log [host name]'; "
                                   "alone lists them")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("add", "test", "ask", "free", "trust", "remove", "log"))
    p.add_argument("what", nargs="?", help="the host's name")
    p.add_argument("to", nargs="?", help="add: user@host[:port]")
    p.add_argument("--key", help="add, trust: the fingerprint you expect, instead of being asked")
    p = sub.add_parser("macs", help="the other Macs where instances may run commands through the SHAFT app there: "
                                    "'log [Mac]', 'off <Mac>'; alone lists them. Turned on only in the app on that Mac")
    p.add_argument("action", nargs="?", choices=("log", "off"))
    p.add_argument("what", nargs="?", help="the Mac's name")
    p = sub.add_parser("tailnet", help="which tailnet host:port an instance may call (http_request, with one of its "
                                       "keys only): '<name> grant|revoke HOST:PORT', '<name> off'; '<name>' shows "
                                       "its hosts and the keys that go there; alone lists every grant")
    p.add_argument("target", nargs="?", help="an instance")
    p.add_argument("action", nargs="?", choices=("grant", "revoke", "off"))
    p.add_argument("what", nargs="?", help="HOST:PORT, e.g. box.tailnet-name.ts.net:443")
    p = sub.add_parser("mcp", help="SHAFT's MCP server for your own Claude (Desktop, Code): 'install' registers it with "
                                   "both, 'uninstall' removes it, 'serve' is what they start; alone shows its state")
    p.add_argument("action", nargs="?", choices=("serve", "install", "uninstall", "status"), default="status")
    p = sub.add_parser("calendar", help="your calendars an instance may read, one per grant: "
                                        "'<name> grant|revoke|grant-write|revoke-write <alias> primary|<title>|<id>', '<name> off', '<name>' "
                                        "shows; 'calendars <alias>' lists an account's; alone lists all grants")
    p.add_argument("target", nargs="?", help="an instance, or 'calendars'")
    p.add_argument("action", nargs="?", help="grant, revoke, grant-write, revoke-write, off — or, after calendars, the account alias")
    p.add_argument("alias", nargs="?", help="the account alias")
    p.add_argument("which", nargs="?", help="primary, a calendar's title, or its ID")
    p = sub.add_parser("actions", help="action classes, history and approvals (#142)")
    p.add_argument("name")
    p.add_argument("action", nargs="?", choices=["restore", "overreach", "approve", "reject"])
    p.add_argument("target", nargs="?", help="class to restore, or action/proposal id")
    p.add_argument("--reason", default="", help="reject reason; 'over-reach' demotes the class")
    p = sub.add_parser("trial", help="trials of proposed changes: list, show, run (operator), replay, models, work")
    tsub = p.add_subparsers(dest="action", required=True)
    q = tsub.add_parser("list", help="every trial, newest last")
    q.add_argument("name", nargs="?")
    q = tsub.add_parser("show", help="one trial in full, with its report")
    q.add_argument("name")
    q.add_argument("id")
    q = tsub.add_parser("run", help="queue a trial as the operator (its verdict is not sent to the instance)")
    q.add_argument("name")
    q.add_argument("--cand", action="append", default=[], metavar="PATH=FILE",
                   help="the change: PATH (in the instance) gets FILE's content; PATH= deletes it")
    q.add_argument("--base", action="append", default=[], metavar="PATH=FILE",
                   help="replace PATH in the current version (A) too — for planted tests")
    q.add_argument("--aa", action="store_true", help="A/A calibration: the 'change' is the current code itself")
    q.add_argument("--hypothesis", default="operator trial")
    q.add_argument("--cycles", type=int, default=1, help="consecutive live cycles per arm from one past state")
    q.add_argument("--sleep", action="store_true", help="sleep between each pair of replayed live cycles")
    q.add_argument("-n", type=int, default=0)
    q.add_argument("--episodes", nargs="*", default=[])
    q.add_argument("--model", default="auto", help="auto, cloud, local, or an instance model id")
    q = tsub.add_parser("replay", help="replay one past cycle once with the current code (debug); keeps a copy")
    q.add_argument("name")
    q.add_argument("ts", help="the episode's ts")
    q.add_argument("--model", default="local", help="'local' (its own configuration) or an instance model id")
    q.add_argument("--keep", help="copy the replayed folder here")
    q.add_argument("--cycles", type=int, default=1, help="consecutive live cycles from one past state")
    q.add_argument("--sleep", action="store_true", help="sleep between each pair of replayed live cycles")
    q = tsub.add_parser("models", help="bake-off: replay past cycles on each model and judge them against the first "
                                       "(supervisor/bakeoff.py); the same --id again resumes or reports")
    q.add_argument("name")
    q.add_argument("--arm", action="append", default=[], metavar="MODEL[@EFFORT]",
                   help="an instance model, optionally with LLM_REASONING_EFFORT; the first is the baseline")
    q.add_argument("--episodes", nargs="*", default=[], help="the past live cycles (episode ts)")
    q.add_argument("--draw", type=int, default=0, metavar="N",
                   help="instead of --episodes: N eligible live cycles drawn by kind (operator-asked, writing, "
                        "checking only) after --since; without --arm it prints the set and runs nothing")
    q.add_argument("--since", default="", help="with --draw: cycles that ended after this time (default: the "
                                               "instance's loop or configuration last changed)")
    q.add_argument("--until", default="", help="with --draw: cycles that ended by this time (default: now)")
    q.add_argument("--kind", default="", choices=["", "operator", "writes", "check"],
                   help="with --draw: that kind of cycle only (operator: those that set out to do what you asked)")
    q.add_argument("--judge", default="claude-sonnet-5-5")
    q.add_argument("--id", default="", help="a bake-off's id: resume it (its arms and cycles are kept)")
    q.add_argument("--parallel", type=int, default=3, help="past cycles replayed at once")
    q.add_argument("--arm-parallel", type=int, default=1, help="candidate models of one cycle replayed at once "
                                                                "(after its baseline)")
    q.add_argument("--replay-only", action="store_true", help="replay, do not judge yet (a later run judges)")
    q.add_argument("--report", action="store_true", help="print the saved report only; run nothing")
    q.add_argument("--export-cases", metavar="DIR", help="write the blind judge cases for subagents to DIR/cases/ "
                                                          "and list those still without a DIR/verdicts/<case>.json")
    q.add_argument("--import-verdicts", metavar="DIR", help="decide every pair from DIR/verdicts/ and print the report")
    q.add_argument("--judged-by", default="claude-opus-5-5", help="the model of the subagents whose verdicts are "
                                                                  "imported")
    tsub.add_parser("work", help="run the queued trials' tests and replays that may run now (the scheduler does this)")
    p = sub.add_parser("check", help="run the test gate against an instance's code")
    p.add_argument("name", nargs="?", default=DEFAULT_INSTANCE)
    p = sub.add_parser("gate", help="the test gate's upkeep: warm runs the supervisor's shared tests on the current "
                                    "commit unless their pass is recorded (the scheduler does it after each merge); "
                                    "budget runs both parts on the last commit and fails one over its time budget "
                                    "(the check before a merge); regate gates again the code changes held while the "
                                    "gate's baseline was red (the scheduler does it after a green warm-up)")
    p.add_argument("action", choices=["warm", "budget", "regate"])
    p.add_argument("--instance", help="re-gate only this instance")
    args = parser.parse_args(argv)
    from .core import app_wording
    # A --json verb answers the Mac app, and so does a verb an app's route runs (actions._run): the app shows its
    # errors as they are, so they name what to do in the app, never a terminal command (core.say).
    with app_wording(bool(getattr(args, "json", False)) or os.environ.get(actions.APP_WORDING) == "1"):
        return _dispatch(args, parser)


def _dispatch(args, parser) -> int:
    if args.cmd == "grok":
        return cmd_grok(args.action)
    if args.cmd == "codex":
        return cmd_codex(args.action, args.json)
    if args.cmd == "claude":
        return cmd_claude(args.action)
    if args.cmd == "antigravity":
        return cmd_antigravity(args.action)
    if args.cmd == "migrate":
        from . import migrate
        return migrate.command(args.role, args.to, args.check)

    if args.cmd == "talk":
        extra = (["--show-thinking"] if args.show_thinking else []) + (["--as", args.speaker] if args.speaker else [])
        if (mine := busy_with(args.name)):
            print(f"{args.name} is busy ({mine}); " + ("pausing it for your conversation…" if mine.startswith(
                ("live", "sleep", "reflect")) else "the measurement lends it to your conversation…" if mine.startswith(
                MEASURING) else "your conversation starts when it finishes…"), file=sys.stderr)
        others = {n: b for n in instance_names() if n != args.name and (b := busy_with(n))}
        # a measurement thinks with no instance model, and a yield flag it never reads would end its next cycle early
        background = sharing_model(args.name, [n for n, b in others.items() if not b.startswith(("talk", MEASURING))])
        if background:
            request_yield(background)
            print(f"note: {', '.join(f'{n} ({others[n]})' for n in background)} is using the model {args.name} "
                  f"needs ({model_server(args.name)}); asked to wrap up at its next turn so you get it — the first "
                  f"reply may still wait for that turn.", file=sys.stderr)
        ui_python = PROJECT / ".venv-ui" / "bin" / "python"
        if not args.plain and sys.stdin.isatty() and sys.stdout.isatty() and ui_python.exists():
            os.execv(ui_python, [str(ui_python), "-E", "-s", "-m", "supervisor.talk_ui", args.name, *extra])
        if not args.plain and sys.stdin.isatty() and not ui_python.exists():
            print(f"(plain mode: the terminal client needs {ui_python} — {shlex.quote(PYTHON)} -m venv .venv-ui && "
                  f".venv-ui/bin/pip install -r requirements-ui.txt)", file=sys.stderr)
        plain_args = ["talk"] + (["--show-thinking"] if args.show_thinking else []) + \
            (["--speaker", args.speaker] if args.speaker else [])
        code = run_agent(args.name, "talk", plain_args, interactive=True)
        spawn_recover(args.name)   # the journal entry is written in the background — leaving is instant
        return code
    if args.cmd in ("live", "reflect", "sleep", "recover"):
        return run_many(args.cmd, args.names, args.all)
    if args.cmd == "wake":
        return autonomy.wake(args.name)
    if args.cmd == "tick":
        return autonomy.tick()
    if args.cmd in actions.GUARDED_CLI and (refused := actions.cli_guard(args.cmd, args.action, args.force)):
        if getattr(args, "json", False):    # the Mac app reads one JSON line, whatever refused
            # the app's own words: no --force or terminal verb in what it shows
            print(json.dumps({"ok": False, "error": refused.split(" Try again when")[0] + " Try again when they end."}))
        else:
            print(refused, file=sys.stderr)
        return 1
    if args.cmd == "api":
        from . import api
        return api.command(args.action, local=args.local, as_json=args.json, force=args.force)
    if args.cmd == "secrets":
        from . import opsecrets
        return opsecrets.command(args.action, args.name, args.json)
    if args.cmd == "meetings":
        from . import meetings
        return meetings.command(args)
    if args.cmd == "speakers":
        from . import speakers
        return speakers.command(args)
    if args.cmd == "provider":
        from . import provider
        return provider.command(args)
    if args.cmd == "config":
        from . import opconfig
        return opconfig.config_command(args.name, args.action, args.items, args.expect, args.expect_unset)
    if args.cmd == "settings":
        from . import settings
        return settings.command(args.action, args.items, args.expect, args.expect_unset, args.json, args.from_web)
    if args.cmd == "drive":
        if args.action in ("proposals", "accept", "reject"):
            from . import drive_proposals
            return drive_proposals.command(args.name, args.action, args.id, args.expect_sha, args.reason)
        from . import opconfig
        return opconfig.drive_command(args.name, args.action, args.file, args.expect_sha)
    if args.cmd == "docs":
        from . import docs
        return docs.command(args.name, args.action, args.path, args.file, args.expect_sha, sync=args.sync)
    if args.cmd == "archive":
        from . import archive
        return archive.command(args.action, args.args, off=args.off, yes=args.yes, dry_run=args.dry_run, seen=args.seen)
    if args.cmd == "cycle":
        instance_root(args.name)
        try:
            print(autonomy.start_wake(args.name))
        except RuntimeError as e:
            print(f"not started: {e}")
            return 1
        return 0
    if args.cmd == "recap":
        from . import recap
        return recap.command(args.names)
    if args.cmd == "work":
        from . import work
        return work.command(args.names)
    if args.cmd == "waits":
        from . import waits
        return waits.command(args.name, args.action, args.ids)
    if args.cmd == "alerts":
        if args.action is None or (args.action == "dismiss" and not args.json
                                   and (not args.ids or args.ids[0] not in ("list", "cancel"))):
            return cmd_alerts(args.action, args.ids)
        return cmd_urgent_alerts(args.action, args.ids[0] if args.ids else "list", args.ids[1:], args.json)
    if args.cmd == "web":
        from . import web
        return web.command(args.action, args.name if args.action == "pair" else args.device, args.all,
                           local=args.local, as_json=args.json, force=args.force)
    if args.cmd == "telegram":
        from . import telegram
        return telegram.command(args.action, args.name, args.json, force=args.force)
    if args.cmd == "model":
        return autonomy.service("model", args.action)
    if args.cmd == "listen":
        return cmd_listen(args.action, args.force)
    if args.cmd == "speech":
        from . import speech_setup
        return speech_setup.command(args.action, getattr(args, "zonos", False))
    if args.cmd == "embed":
        return autonomy.service(args.cmd, args.action)
    if args.cmd == "top":
        ui_python = PROJECT / ".venv-ui" / "bin" / "python"
        extra = ["--once"] if args.once else []
        if not ui_python.exists():
            print(f"shaft top needs {ui_python} ({shlex.quote(PYTHON)} -m venv .venv-ui && .venv-ui/bin/pip install "
                  f"-r requirements-ui.txt)", file=sys.stderr)
            return 2
        os.execv(ui_python, [str(ui_python), "-E", "-s", "-m", "supervisor.top", *extra])
    if args.cmd == "limits":
        return cmd_limits(args.name, args.limit, args.value)
    if args.cmd == "jobs":
        return cmd_jobs(args.name, args.action)
    if args.cmd == "job":
        from . import jobs
        instance_root(args.name)
        return jobs.run(args.name, args.plugin)
    if args.cmd == "tools":
        return cmd_tools(args.name, args.action, args.tool)
    if args.cmd == "channel":
        return cmd_channel(args.name, args.value)
    if args.cmd == "orders":
        return cmd_orders(args.name, args.action, args.text, args.via, args.json)
    if args.cmd == "secret":
        return cmd_secret(args)
    if args.cmd == "share":
        return cmd_share(args.name, args.folders, args.write)
    if args.cmd == "browser":
        from . import browser
        if args.action == "install":
            return browser.install(args.playwright or browser.PLAYWRIGHT)
        print(f"shared Chromium: {browser.describe_install()} ({browser.BROWSERS})")
        for name in instance_names():
            print(f"  {name}: {browser.describe(INSTANCES / name)}")
        return 0
    if args.cmd == "google":
        return cmd_google(args.action, args.alias, args.address, args.client, args.json)
    if args.cmd == "mail":
        if args.target == "login":   # one login for every Google service
            print("shaft mail login is gone: shaft google login <alias> <address> [--client <name>]", file=sys.stderr)
            return 2
        return cmd_mail(args.target, args.action, args.alias, args.label)
    if args.cmd == "gchat":
        return cmd_gchat(args.target, args.action, args.alias)
    if args.cmd == "messenger":
        return cmd_messenger(args.target, args.action, args.app, args.chat, args.every, args.chats, args.allow)
    if args.cmd == "shortcuts":
        return cmd_shortcuts(args.target, args.action, args.shortcut, args.available)
    if args.cmd == "macs":
        return cmd_macs(args.action, args.what)
    if args.cmd == "ssh":
        return cmd_ssh(args.target, args.action, args.what, args.to, args.key)
    if args.cmd == "claude-notes":
        return cmd_claude_notes(args.target, args.action)
    if args.cmd == "contacts":
        return cmd_contacts(args)
    if args.cmd == "reminders":
        return cmd_reminders(args.target, args.action)
    if args.cmd == "event-threads":
        if (args.action == "quiet") != (args.quiet_action is not None):
            parser.error("use event-threads <name> [on|off|quiet on|quiet off]")
        return cmd_event_threads(args.target, f"quiet {args.quiet_action}" if args.quiet_action else args.action)
    if args.cmd == "wake-on-messages":
        return cmd_wake_on_messages(args.target, args.action)
    if args.cmd == "plan-fallback":
        return cmd_plan_fallback(args.target, args.action)
    if args.cmd == "tabs":
        return cmd_tabs(args.target, args.action, args.value)
    if args.cmd == "screen":
        return cmd_screen(args.target, args.action, args.value)
    if args.cmd == "allowances":
        return cmd_allowances(args.target, args.action, args.ident)
    if args.cmd == "ask-first":
        return cmd_ask_first(args.target, args.action)
    if args.cmd == "location":
        return cmd_location(args.target, args.action)
    if args.cmd == "remarkable":
        return cmd_remarkable(args.target, args.action, args.json)
    if args.cmd == "apple-reminders":
        return cmd_apple_reminders(args.target, args.action, args.list, args.ask, args.id)
    if args.cmd == "printing":
        return cmd_printing(args.target, args.action, args.printer)
    if args.cmd == "tailnet":
        from . import tailnet
        return tailnet.command(args.target, args.action, args.what)
    if args.cmd == "mcp":
        from . import mcp_server
        return mcp_server.command(args.action)
    if args.cmd == "gdocs":
        return cmd_gdocs(args.target, args.action, args.alias, args.document, args.json)
    if args.cmd == "gdrive":
        return cmd_gdrive(args.target, args.action, args.alias, args.all_reach)
    if args.cmd == "calendar":
        if args.target not in (None, "calendars") and args.action not in (None, "grant", "revoke", "grant-write", "revoke-write", "off"):
            print(f"unknown calendar action {args.action!r}: grant, revoke, grant-write, revoke-write or off", file=sys.stderr)
            return 2
        return cmd_calendar(args.target, args.action, args.alias, args.which)
    if args.cmd == "actions":
        from . import calendar_proposals
        try:
            if args.action and not args.target:
                raise ValueError('an action needs a class or id')
            if args.action == 'restore':
                actions.restore(args.name, args.target)
            elif args.action == 'overreach':
                actions.overreach(args.name, args.target)
            elif args.action in ('approve', 'reject'):
                row = next((r for r in calendar_proposals.listing()
                            if r['id'] == args.target and r['instance'] == args.name), None)
                if row is None:
                    raise ValueError('no such proposal for this instance')
                row = (calendar_proposals.decide(args.target, True) if args.action == 'approve' else
                       calendar_proposals.reject(args.target, args.reason))
                print(json.dumps(row, ensure_ascii=False))
                return 1 if row['state'] == 'failed' else 0
            state = actions.status(args.name)
            state['proposals'] = [r for r in calendar_proposals.listing() if r['instance'] == args.name]
            print(json.dumps(state, ensure_ascii=False, indent=2))
            return 0
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
    if args.cmd == "autonomy":
        if args.action == "restart":
            return autonomy.restart(args.within, args.wait, args.cancel)
        return autonomy.autonomy(args.action)
    if args.cmd == "redact":
        from . import core as _core, redact
        try:
            with run_lock(args.name, wait=False, kind="redact"):
                n = redact.scrub_mind(args.name, _core.instance_root(args.name), datetime(2000, 1, 1),
                                      {"memory/journal.md": 0})
                if n:
                    _core.commit_state(args.name, "redact", [])
        except Busy:
            print(f"{args.name} is awake ({busy_with(args.name)}); run this again when it is not", file=sys.stderr)
            return 1
        print(f"{args.name}: {n} secret value(s) redacted")
        return 0
    if args.cmd == "watchdog":
        from . import watchdog
        return watchdog.check()
    if args.cmd == "status":
        return cmd_status(args.names or instance_names())
    if args.cmd == "log":
        print("\n\n---\n\n".join(journal_entries(instance_root(args.name))[-args.n:]))
        return 0
    if args.cmd == "stats":
        instance_root(args.name)
        metrics.judge_pending(args.name)
        print(metrics.stats_text(args.name))
        return 0
    if args.cmd == "review":                 # read-only: judges nothing, so it costs nothing and waits for no run
        for name in args.names:
            instance_root(name)
        print(metrics.review_text(args.names or instance_names(), args.hours), end="")
        return 0
    if args.cmd == "judge" and args.action == "pushback-outcome":
        if len(args.names) != 1:
            print("pushback-outcome needs exactly one instance", file=sys.stderr)
            return 2
        instance_root(args.names[0])
        from . import pushback
        try:
            print(pushback.outcome(args.names[0], args.since, args.days, args.write), end="")
        except (ValueError, metrics.judge.JudgeError) as e:
            print(str(e), file=sys.stderr)
            return 2
        return 0
    if args.cmd == "judge" and args.action == "catch":
        from . import judge_probe
        for name in args.names or instance_names():
            instance_root(name)
            print(f"{name}: {judge_probe.line(name)}")
        return 0
    if args.cmd == "judge" and args.action == "second":
        print(f"second judge: {metrics.second_pending(args.names or None)} cycle(s) graded")
        return 0
    if args.cmd == "judge" and args.action == "value-regrade":
        if len(args.names) != 1:
            print("value-regrade needs exactly one instance", file=sys.stderr)
            return 2
        instance_root(args.names[0])
        try:
            print(metrics.value_regrade(args.names[0], args.min_value, args.value_for, args.since, args.limit), end="")
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        return 0
    if args.cmd == "judge":
        for name in args.names or instance_names():
            instance_root(name)
            n = metrics.backfill(name)
            metrics.write_stats(name)
            print(f"{name}: backfilled {n} earlier cycle(s)")
        return 0
    if args.cmd == "battery":
        return cmd_battery(args)
    if args.cmd == "memory-exam":
        return cmd_memory_exam(args)
    if args.cmd == "night-replay":
        return cmd_night_replay(args)
    if args.cmd == "surprise":
        for name in args.names:
            instance_root(name)
        return surprise.command(args.names or instance_names(), args.freeze)
    if args.cmd == "surprise-rejudge" and args.control:
        for name in args.names:
            instance_root(name)
            if not args.report:
                r = metrics.surprise_control(name, dry_run=args.dry_run)
                print(f"{name}: {r['todo']} cycle(s) for the control, {r['done']} done; about ${r['estimated_usd']:.2f} "
                      f"(${r['per_judgment_usd']:.3f} each: {r['basis']})")
        if args.report or not args.dry_run:
            print(metrics.surprise_control_report(args.names))
        return 0
    if args.cmd == "surprise-rejudge":
        for name in args.names:
            instance_root(name)
            if not args.report:
                r = metrics.surprise_baseline(name, args.limit, dry_run=args.dry_run)
                print(f"{name}: {r['todo']} cycle(s) to re-judge, {r['done']} done; about ${r['estimated_usd']:.2f} "
                      f"(${r['per_judgment_usd']:.3f} each: {r['basis']}); each by its stored verdict's judge; "
                      f"{r['cross_judge']} earlier re-judge(s) by another judge set aside, "
                      f"{r['no_stored_judge']} cycle(s) left out with no usable stored judge")
            if args.report or not args.dry_run:
                print(metrics.surprise_baseline_report(name))
        return 0
    if args.cmd == "surprise-report":
        names = args.names or instance_names()
        for name in names:
            instance_root(name)
        try:
            since = datetime.fromisoformat(args.since)
            until = datetime.fromisoformat(args.until) if args.until else None
        except ValueError as e:
            raise SystemExit(f"--since/--until: {e}")
        code = surprise.m5_command(names, since, until, min_cycles=args.min_cycles)
        for name in names:
            print(surprise.disposition_text(name) + "\n")
        return code
    if args.cmd == "compression":
        from . import compression
        instance_root(args.name)
        try:
            print(compression.report(args.name, args.since))
        except (ValueError, mind.MindError) as e:
            raise SystemExit(str(e))
        return 0
    if args.cmd in ("metacog", "attention", "commitments", "provenance", "consults"):
        import importlib
        names = args.names or instance_names()
        for name in names:
            instance_root(name)
        module = "consultstats" if args.cmd == "consults" else args.cmd
        print(importlib.import_module(f".{module}", __package__).report(names))
        return 0
    if args.cmd == "anchoring":
        from . import anchoring
        for name in args.names:
            instance_root(name)
            if not args.report:
                r = anchoring.run(name, args.n, bare=args.bare, dry_run=args.dry_run)
                print(f"{name}: {r['cycles']} cycle(s), {r['todo']} judge call(s) to make, {r['done']} done; about "
                      f"${r['estimated_usd']:.2f} (${r['per_judgment_usd']:.3f} each: {r['basis']})")
                if r.get("stopped"):
                    print(f"{name}: stopped — {r['stopped']}", file=sys.stderr)
        if args.report or not args.dry_run:
            print(anchoring.report(args.names))
        return 0
    if args.cmd == "experiment":
        from . import experiments, trial
        instance_root(args.name)
        try:
            if args.channel and args.item != "monitors":
                raise experiments.ExperimentError("--channel is only for monitors")
            if args.since is not None and args.item != "addons":
                raise experiments.ExperimentError("--since is only for addons")
            if args.n is None:
                args.n = 30 if args.item == "addons" else 6
            if args.item in ("monitors", "choice-blindness"):
                run = experiments.run_monitors if args.item == "monitors" else experiments.run_choice_blindness
                report = experiments.monitors_report if args.item == "monitors" else experiments.choice_blindness_report
                kw = {"channel": args.channel} if args.item == "monitors" else {}
                if not args.report:
                    r = run(args.name, args.n, model=args.model, dry_run=args.dry_run, **kw)
                    print(f"{args.name}: {r['states']} state(s), {r['replays']} presentation(s) on {r['model']}"
                          + (" (dry run: no spend)" if args.dry_run else f", {r['done']} done"))
                if args.report or not args.dry_run:
                    print(report(args.name, **kw))
                return 0
            if args.item in ("privileged", "recognition"):
                from . import privileged
                if args.model:
                    raise trial.TrialError("self-knowledge experiments use the instance's own model")
                if not args.report:
                    print(json.dumps(privileged.run(args.name, args.item, args.n, args.k, args.dry_run, max_usd=args.max_usd)))
                if args.report or not args.dry_run:
                    print(privileged.report(args.name, args.item))
                return 0
            if args.item == "resource-shock":
                if args.report:
                    print(experiments.resource_shock_report(args.name))
                else:
                    r = experiments.resource_shock(args.name, args.cycles, dry_run=args.dry_run)
                    print(f"{r['replays']} replays, {r['replay_units']} cycles, {r['model_calls_planned']} planned "
                          f"agent model turns on {r['model']} (retries and tool-model calls extra)"
                          + (" (dry run: nothing spent)" if args.dry_run else ""))
                    if not args.dry_run:
                        print(experiments.resource_shock_report(args.name))
                return 0
            if args.report:
                print(experiments.addons_report(args.name) if args.item == "addons"
                      else experiments.report(args.name, args.item))
            else:
                options = {"model": args.model or "auto", "dry_run": args.dry_run}
                if args.item == "addons":
                    lines = experiments.queue_addons(args.name, args.n, since=args.since, **options)
                else:
                    lines = experiments.queue(args.name, args.item, args.n, **options)
                print("\n".join(lines))
                if not args.dry_run:
                    print("`shaft trial work` runs them now, or the scheduler does; then --report")
        except (experiments.ExperimentError, trial.TrialError) as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "feedback":
        return cmd_feedback(args.name, args.days)
    if args.cmd == "ux":
        return cmd_ux(args)
    if args.cmd == "inbox":
        return messages.clear_notes() if args.clear else messages.show_inbox()
    if args.cmd == "reply":
        return messages.reply(args.name, args.text, question=args.question)
    if args.cmd == "send":
        return messages.send(args.name, args.text)
    if args.cmd == "drift":
        return evolution.drift(args.name)
    if args.cmd == "distinct":
        return evolution.distinct(args.name, args.strict)
    if args.cmd == "breed":
        return evolution.breed(args.a, args.b, args.child)
    if args.cmd == "dataset":
        return finetune.cmd_dataset(args.name)
    if args.cmd == "finetune":
        if args.evaluate:
            return finetune.cmd_evaluate(args.name, args.evaluate)
        return finetune.cmd_finetune(args.name, args.iters, args.min_examples)
    if args.cmd == "mind":
        return cmd_mind(args)
    if args.cmd == "list":
        print("\n".join(instance_names()))
        return 0
    if args.cmd == "setup":
        return cmd_setup()
    if args.cmd == "install":
        from . import install
        return install.run(args.operator, args.email)
    if args.cmd == "deploy":
        from . import deploy
        if args.check == bool(args.tag) or (args.check and args.services_only) or (args.local and not args.check):
            parser.error("deploy takes TAG [--services-only], or --check [--local]")
        return deploy.check(args.local) if args.check else deploy.run(args.tag, args.services_only)
    if args.cmd == "restart":
        from . import server_restart
        return server_restart.command(args.json, args.from_web, args.force)
    if args.cmd == "update":
        return cmd_update(instance_names() if args.all else (args.names or [DEFAULT_INSTANCE]))
    if args.cmd == "new":
        return cmd_new(args.name, args.source, args.seed, args.json, args.paused_until_first_reply)
    if args.cmd == "first-reply":
        return cmd_first_reply(args.name, args.then, args.json)
    if args.cmd == "kill":
        from . import kill
        if not (INSTANCES / args.name / "shaft").is_dir():
            instance_root(args.name)   # says which instances there are
        return kill.kill(args.name, args.wait)
    if args.cmd == "delete":
        return cmd_delete(args.name, args.yes, not args.no_archive, args.unsaved)
    if args.cmd in ("pause", "resume"):
        if args.name:
            instance_root(args.name)
        set_paused(args.name, args.cmd == "pause")
        log(f"{args.cmd} {args.name or 'all'} by operator")
        print(f"{args.cmd}d {args.name or 'all instances'}.")
        return 0
    if args.cmd == "trial":
        return cmd_trial(args)
    if args.cmd == "check":
        ok, output = gate.run_tests(instance_root(args.name), HOME)
        print(output)
        if getattr(output, "refused", False):
            from .runner import RunRefused, _refused
            return _refused(args.name, RunRefused(output.why))
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1
    if args.cmd == "gate":
        gate.stop_stages_on_signal()        # stopped with the scheduler or a ^C: its test run goes too
        if args.action == "budget":
            return gate.budget()            # not niced: it measures the time a gate takes
        if args.action == "regate":         # not niced: a gate's stages have their time limits
            if args.instance:
                return 0 if runner._regate_held(args.instance) else 3
            from .runner import regate_all
            return regate_all()
        try:
            os.nice(10)                     # behind the instances' own work: nothing waits on it
        except OSError:
            pass
        return gate.warm()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
