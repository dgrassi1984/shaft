"""Restart the running server services, with a record the next web process can read."""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import threading
import time
from collections.abc import Callable

from . import actions, autonomy, core, deploy, runner, version

SERVICES = ("api", "telegram", "scheduler", "web")
RESTART_ORDER = ("scheduler", "api", "telegram", "web")
START_TIMEOUT_S = actions.RUN_NOW_S


class Refused(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _path():
    return core.SUP_DIR / "server-restart.json"


def status() -> dict:
    """The last accepted restart, including one whose worker died before recording an outcome."""
    try:
        rec = json.loads(_path().read_text())
    except FileNotFoundError:
        return {"state": "idle", "at": None, "error": None}
    if rec["state"] == "running":
        pid = rec.get("pid")
        if type(pid) is not int or pid <= 0 or not version._alive(pid):
            rec.update(state="failed", error="The restart process stopped before it finished.")
    return {key: rec[key] for key in ("state", "at", "error")}


def stale_services() -> list[str]:
    return [name for name in SERVICES if (version.service(name) or {}).get("stale")]


def open_work() -> dict:
    """What a forced restart would interrupt now: the instances' open conversations (`runner.open_conversations`, the
    ones replying named apart) and the scheduler's runs (`panel.scheduled_runs`, killed with its process group)."""
    from . import panel
    conversations, replying = 0, []
    for name in core.instance_names():
        conversations += len(runner.open_conversations(name))
        if runner.replying(name) or (runner.busy_with(name) or "").startswith("api"):
            replying.append(name)
    try:
        cycles = panel.scheduled_runs()
    except (OSError, subprocess.SubprocessError) as e:     # a count that cannot be read never blocks the restart
        cycles = [f"unknown: the scheduler's runs could not be read ({type(e).__name__})"]
    return {"conversations": conversations, "replying": replying, "cycles": cycles}


def _check_no_reply() -> None:
    """Refuse while an instance is replying, or the API is still settling what a reply changed (that run dies with the
    API's process)."""
    for name in core.instance_names():
        if runner.replying(name) or (runner.busy_with(name) or "").startswith("api"):
            raise Refused("busy", f"{name} is replying in a conversation right now. "
                                  "Try again when that reply finishes.")


def _restart_services(force: bool = False) -> None:
    """Each service in turn, the next one only once the new process recorded itself: `done` means they all run.
    `force`: the scheduler is restarted now (a pending drain withdrawn first), killing its runs, and the API even while
    an instance is replying."""
    for name in RESTART_ORDER:
        if not autonomy.installed(name) or not autonomy.running(name):
            continue
        if name == "scheduler" and force:
            old = autonomy.launchd_pid(name)
            withdrawn = autonomy.cancel_restart()   # no request is left for the new scheduler to drain for
            drain = autonomy.drain_status() or {}
            if not withdrawn and drain.get("state") == "drained" and drain.get("pid") == old:
                deploy._new_process(name, old)      # it drained already and is relaunching itself: never kick it twice
                continue
            if drain.get("state") == "draining" and drain.get("pid") == old:
                # The old scheduler is not left to tick again and say so: Settings must not show a drain still waiting.
                autonomy._write_json(autonomy._drain_path(), {**drain, "state": "cancelled", "waiting": [],
                                                              "ended": autonomy._now_iso()})
            deploy._kickstart(name)
            deploy._new_process(name, old)
        elif name == "scheduler":
            if not deploy._drain_pending(version.service(name, stale=False)):
                code, said = deploy._quiet(autonomy.restart, wait=False)
                if code:
                    raise deploy.StepFailed(said or f"Scheduler restart exited {code}.")
        else:
            if name == "api" and not force:
                # Again: a message in a conversation already open is not held by the barrier, and may have come while
                # the web service was sending its answer.
                _check_no_reply()
            old = autonomy.launchd_pid(name)
            deploy._kickstart(name)
            deploy._new_process(name, old)


def _run(accepted, force: bool = False) -> None:
    try:
        with deploy._one_at_a_time(), core.restart_barrier():
            if force:
                work = open_work()
                cut = [f"{work['conversations']} open conversation{'s' * (work['conversations'] != 1)}"]
                if work["replying"]:
                    cut.append(f"replying: {', '.join(work['replying'])}")
                if work["cycles"]:
                    cut.append(f"runs: {', '.join(work['cycles'])}")
                actions.log_forced("restart", ["restart", "--force"], "; ".join(cut))
            else:
                _check_no_reply()
            rec = {"pid": os.getpid(), "state": "running", "at": time.time(), "error": None, "force": force}
            autonomy._write_json(_path(), rec)
            try:
                accepted(rec["at"])
                _restart_services(force)
            except Exception as e:
                autonomy._write_json(_path(), {**rec, "state": "failed", "error": str(e) or type(e).__name__})
                raise
            autonomy._write_json(_path(), {**rec, "state": "done"})
    except deploy.AlreadyRunning:
        message = "A server restart or deploy is already running. Try again when it finishes."
        raise Refused("restarting", message) from None


def command(as_json: bool, from_web: bool, force: bool = False) -> int:
    if from_web:
        accepted = False

        def ready(at):
            nonlocal accepted
            print(json.dumps({"ok": True, "at": at}), flush=True)
            accepted = True
            sys.stdin.read(1)   # EOF after the HTTP response has been sent, or if the web process exits

        try:
            _run(ready, force)
        except Exception as e:
            if accepted:
                print(str(e), file=sys.stderr)
            else:
                print(json.dumps({"ok": False, "code": getattr(e, "code", "refused"),
                                  "error": str(e) or type(e).__name__}), flush=True)
            return 1
        return 0

    def restart():
        _run(lambda at: None, force)
        print("Server services restarted.")
        return 0

    if as_json:
        from .api import json_verb
        return json_verb(restart)
    try:
        return restart()
    except Exception as e:
        print(str(e) or type(e).__name__, file=sys.stderr)
        return 1


def start(force: bool = False) -> tuple[float, Callable[[], None]]:
    """Start the CLI in its own session. Return its start time and a callback to release it after the response."""
    proc = actions._spawn_detached(["restart", "--json", "--from-web"] + (["--force"] if force else []), "app",
                                   handshake=True)
    try:
        with proc.stdout:
            if not select.select([proc.stdout], [], [], START_TIMEOUT_S)[0]:
                raise Refused("refused", "The restart process did not answer in time.")
            line = proc.stdout.readline()
        try:
            answer = json.loads(line)
        except ValueError:
            raise Refused("refused", "The restart process did not answer.") from None
        if not answer["ok"]:
            raise Refused(answer["code"], answer["error"])
    except BaseException:
        # A timed-out process must not proceed when its input closes.
        proc.kill()
        proc.stdin.close()
        proc.wait()
        raise
    threading.Thread(target=proc.wait, daemon=True).start()
    return answer["at"], proc.stdin.close
