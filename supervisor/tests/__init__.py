import os
import tempfile
from pathlib import Path

from supervisor.gate_suite import CALLER_ENV, RUN_TEMP, new_run_temp, remove_temp, use_temp

# Direct unittest runs use the same environment as gate_suite before test or supervisor imports.
for key in CALLER_ENV:
    os.environ.pop(key, None)

# A direct unittest run gets its own temporary folder too, removed when it ends (gate_suite.RUN_TEMP says why).
if not os.environ.get(RUN_TEMP):
    import atexit

    def _remove_temp(folder: str = new_run_temp(), owner: int = os.getpid()) -> None:
        if os.getpid() == owner:        # never a forked child
            remove_temp(folder)

    os.environ[RUN_TEMP] = _remove_temp.__defaults__[0]
    use_temp(os.environ[RUN_TEMP])
    atexit.register(_remove_temp)

# Keep test runs out of the real supervisor state (logs, locks, judgments, stamps).
os.environ.setdefault("SHAFT_SUPERVISOR_DIR", tempfile.mkdtemp(prefix="shaft-sup-test-"))

# And out of the real instances: a test that patched one module's INSTANCES while the code under it read
# core.INSTANCES checked wisp's 575 real facts against its real episodes, 72 s in the main checkout (test_judge2,
# 2026-10-29). Set before any supervisor module copies the path with `from .core import INSTANCES`.
import socketserver   # noqa: E402

# A server stops at shutdown() only when serve_forever next polls: every 0.5 s by default, so each test that started
# one (fake LLMs, the broker, the egress proxy, OAuth's loopback) waited about half a second to end it — a cluster of
# 0.50 s tests (Codex's review of the suite's timings, 2026-10-29). Test runs only; production keeps the default.
_serve_forever = socketserver.BaseServer.serve_forever


def _serve_forever_quickly(self, poll_interval=0.01):
    return _serve_forever(self, poll_interval)


socketserver.BaseServer.serve_forever = _serve_forever_quickly

from supervisor import core   # noqa: E402

core.INSTANCES = Path(tempfile.mkdtemp(prefix="shaft-instances-test-"))


def _import_the_supervisor() -> None:
    """Every supervisor module, now: one first imported inside a test that patched core.SUP_DIR kept that test's
    temporary folder in its own `from .core import SUP_DIR` for the rest of the run. Alphabetical order hid it; with
    the gate's workers, trial.SUP_DIR froze on test_browser's folder and test_kill_delete's trials vanished
    (2026-10-29). The terminal clients' optional libraries may be missing
    (CONTRIBUTING.md): only such a module is left out."""
    import importlib
    import pkgutil
    import supervisor
    for info in pkgutil.iter_modules(supervisor.__path__):
        if info.ispkg:                   # __main__ included: the CLI's guard is `__name__ == "__main__"`
            continue
        try:
            importlib.import_module(f"supervisor.{info.name}")
        except ModuleNotFoundError as e:
            if (e.name or "supervisor").partition(".")[0] == "supervisor":
                raise


_import_the_supervisor()

# A test's outcome must not depend on the hour it runs at: with push holding on, every test that sends the operator a
# message between 22:00 and 07:00 saw it held for the morning digest (seven Telegram and delivery tests failed at
# 22:30, 2026-10-31). Holding is off for the run; test_push_hold turns it on with its own clock and quiet hours.
from supervisor import pushes   # noqa: E402

pushes.PUSH_HOLD = 0

# Nor real background work: every live cycle ends by starting `supervisor work file <name>` detached. A test's cycle
# started real ones, which outlived the test and its folder (2026-12-23). test_work covers start itself.
from supervisor import work   # noqa: E402

START_WORK = work.start
work.start = lambda name: None

# Nor the operator's real Shortcuts: rendering an Access page lists them (web_config._shortcuts), and a broker call
# could run one. A test that needs Shortcuts patches shortcuts.CLI with its own fake (test_shortcuts).
from supervisor import shortcuts   # noqa: E402

shortcuts.CLI = "/nonexistent/shortcuts"

# Nor the operator's real printers: rendering an Access page lists them (web_config._printers), and a broker call
# could submit a job. A test that needs CUPS patches printing.printers or printing.present / subprocess.run (test_printing).
from supervisor import printing   # noqa: E402

printing.LPSTAT = "/nonexistent/lpstat"
printing.LP = "/nonexistent/lp"

# Nor real macOS notifications: tests that deliver messages must never show a banner on the operator's screen.
from supervisor import broker   # noqa: E402

broker.OSASCRIPT = "/nonexistent/osascript"


# And out of the operator's Signal and WhatsApp: a test that shows an instance's access would otherwise start the SHAFT
# app installed on this Mac and ask it. A test of the reader names an app of its own.
from supervisor import messages_reader   # noqa: E402

messages_reader.APPS = ()
