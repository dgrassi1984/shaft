"""macOS sandbox profile for one agent instance.

An instance may write only inside its own directory (instances/<name>/) and the
folders the operator shares with it for writing, may
not read anything else in the operator's home — including other instances
and the supervisor's state — nor other processes' arguments and environment,
and may only connect to allowed localhost ports.
Its way to the internet is one of those ports: the run's egress proxy
(supervisor/egress.py), which reaches only public addresses. Rules are
evaluated last-match-wins.
"""
from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def _q(path: Path | str) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _no_secrets(root: Path) -> str:
    """The instance's keys (secrets/) are handled only by the supervisor's broker: not by the agent, its
    plugins or `run` — a value must never come back into its context. Later rules win, so this follows the
    allows."""
    return f"(deny file-read* file-write* (subpath {_q(root / 'secrets')}))"


@functools.lru_cache(maxsize=1)
def user_folder() -> Path | None:
    """macOS's per-user folder (/private/var/folders/<xx>/<id>/: T temp files, C caches).
    Refuse the run if its location cannot be determined: every app's temp files must be closed."""
    from .runner import RunRefused
    command = ["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"]
    try:
        r = subprocess.run(command, capture_output=True, text=True)
    except OSError as e:
        raise RunRefused(f"cannot build sandbox: {' '.join(command)} failed: {e}; no output captured") from None
    temp = r.stdout.strip()
    if r.returncode != 0 or not temp:
        raise RunRefused(f"cannot build sandbox: {' '.join(command)} failed to locate the per-user folder "
                         f"(exit {r.returncode}; stdout={r.stdout!r}; stderr={r.stderr!r})")
    return Path(temp).resolve().parent


# The operator's places outside their home. Until 2026-10-16 only the home was denied, and any sandboxed process could
# list and read these: /private/tmp held Claude Code's working files for every project of theirs; /Users/Shared and
# /Volumes (other disks) hold whatever they put there.
OUTSIDE_HOME = ("/private/tmp", "/Users/Shared", "/Volumes")


def _operator_places_closed() -> list[str]:
    """The per-user folder (every app's temp files and caches) and OUTSIDE_HOME, closed. First in each profile, so
    the rules after it still open what an instance may use there: its own folder, shared folders and environment (a
    test's instance lives in a temp folder), and the image tools' temp names (_image_temp_names)."""
    folder = user_folder()
    places = [folder, *OUTSIDE_HOME]
    return ["(deny file-read* file-write* " + " ".join(f"(subpath {_q(p)})" for p in places) + ")"]


def _other_processes_closed() -> list[str]:
    """Processes outside this sandbox: their arguments and environment, where other programs keep credentials, and their
    memory. macOS opens them to other processes of the same user (2026-12-28). A process still inspects its own children.

    Arguments and environment (KERN_PROCARGS2): the kernel lets the read through when EITHER sysctl-read or
    process-info-pidinfo allows it, so each deny alone changes nothing. The name it checks ends with the process id
    (kern.procargs2.<pid>), so only a prefix matches. `target others` would leave the caller's process group readable, and
    a run started without a session of its own shares its parents'. sysmond is the system service pgrep and pkill ask: it
    answers with every process's arguments, so they do not work in a sandbox, as ps never did.

    Memory: Apple's heap, leaks, vmmap and sample opened the user's processes from inside the sandbox too.
    Measured on macOS 27.0.1; tests/test_sandbox_processes.py says whether it still holds."""
    return ['(deny sysctl-read (sysctl-name-prefix "kern.procargs"))',
            "(deny process-info-pidinfo mach-task-read mach-priv-task-port)",
            "(allow process-info-pidinfo mach-task-read mach-priv-task-port (target same-sandbox))",
            '(deny mach-lookup (global-name "com.apple.sysmond"))']


def _image_temp_names() -> list[str]:
    """The names Apple's image tools give their own temp files in the per-user folder: `sips` writes
    .<UUID>-<6 chars>, renames it to <UUID>, then copies the result where it was asked (it ignores TMPDIR; without
    these it fails with "Cannot write to file …/T/<UUID>"). They are random and the folder cannot be listed, so no
    other app's file is reachable. After the write rules (writes are denied there). SBPL regexes have no {n}
    counts — a pattern with them never matches — so `+` it is."""
    folder = user_folder()
    hexes = "[0-9A-F]+"
    name = rf"^{re.escape(str(folder / 'T'))}/\.?{hexes}-{hexes}-{hexes}-{hexes}-{hexes}(-[A-Za-z0-9]+)?$"
    return [f'(allow file-read* file-write* (regex #"{name}"))']


# Files in an instance's folder that only the operator writes directly (its sandbox cannot).
OPERATOR_FILES = ("config.env", "drive.md")


def _no_operator_file_writes(root: Path) -> str:
    """config.env has two writers: the operator, and the instance through the broker's set_config, which records
    each change. Writing it directly would make its changes indistinguishable from the operator's (the gate
    reverted an operator's mid-run model switch as the instance's, kiln 2026-10-13). drive.md, what the instance is
    for, has one writer: the operator — the instance changes how it pursues its drive, not the
    drive. This also stops creating, renaming, unlinking or hard-linking either file."""
    return "(deny file-write* " + " ".join(f"(literal {_q(root / f)})" for f in OPERATOR_FILES) + ")"


def _no_docs_writes(root: Path) -> str:
    """shaft-docs/ is the supervisor's copy of SHAFT's own docs (runner.stage_docs), which the instance reads to tell
    the operator how to configure SHAFT: it reads the folder, never creates, changes, renames or links it."""
    from .core import DOCS_COPY
    return f"(deny file-write* (subpath {_q(root / DOCS_COPY)}))"


def _no_memory_exam() -> str:
    from .core import SUP_DIR
    return f"(deny file-read* file-write* (subpath {_q((SUP_DIR / 'memory-exam').resolve())}))"


def _shared_paths(shared) -> list[Path]:
    """The operator's folders (`shaft share`) as given: None, one folder, a list of them, or label -> folder."""
    if not shared:
        return []
    if isinstance(shared, (str, Path)):
        return [Path(shared)]
    return [Path(p) for p in (shared.values() if isinstance(shared, dict) else shared)]


def _obeyed_in(folder: Path) -> str:
    """core.OBEYED_NAMES, for what appears in a writable folder during the run: one that holds any when the run starts is
    read-only (core.check_shared_write). Rules ignore case for a path but not for a pattern, hence both letters.
    Only below the folder, whatever is above it; a character a pattern could misread stands for any."""
    from .core import OBEYED_NAMES
    names = "|".join("".join(f"[{c}{c.upper()}]" if c.isalpha() else re.escape(c) for c in n[1:]) for n in OBEYED_NAMES)
    above = re.sub(r"[^A-Za-z0-9/_]+", ".+", str(folder))
    return rf'(require-all (subpath {_q(folder)}) (regex #"^{above}/(.*/)?\.({names})(/|$)"))'


def _shared(shared, home: Path, writable=()) -> list[str]:
    """Access to the operator's folders (`shaft share`): reads, and the metadata of their parents so the paths resolve;
    writes only in those also in `writable`. The paths are taken as they are, resolved when the run began: one swapped
    for a link since then matches nothing, where resolving it here would open what the link names. The kernel checks the
    real path of what is written, so a link inside a folder leads nowhere new, and it refuses a hard link to a file
    that may not be written."""
    rules, folders = [], _shared_paths(shared)
    for folder in folders:
        rules.append(f"(allow file-read* (subpath {_q(folder)}))")
        if (meta := _ancestors_metadata(folder, home)):
            rules.append(meta)
    writable = [f for f in _shared_paths(writable) if f in folders]
    rules += [f"(allow file-write* (subpath {_q(f)}))" for f in writable]
    # Never the folder itself: moved away and replaced with a link, it would name another folder to the next run.
    rules += [f"(deny file-write* (literal {_q(f)}))" for f in writable]
    rules += [f"(deny file-write* {_obeyed_in(f)})" for f in writable]
    rules += [f"(deny file-write* (subpath {_q(f)}))" for f in folders
              if f not in writable and any(w in f.parents for w in writable)]
    return rules


def _env_reads(root: Path, env_root: Path | None, home: Path) -> list[str]:
    """A copy of an instance (coder hand-off, trial gate, trial replay) reads the instance's real Python environment
    (supervisor/pyenv.py), read-only: it tests with the packages the instance has, and cannot change them."""
    if not env_root or Path(env_root).resolve() == root:
        return []
    from .pyenv import ENV_DIRS
    env_root = Path(env_root).resolve()
    rules = ["(allow file-read* " + " ".join(f"(subpath {_q(env_root / d)})" for d in ENV_DIRS) + ")"]
    if (meta := _ancestors_metadata(env_root / ENV_DIRS[0], home)):
        rules.append(meta)
    return rules


def profile(instance_root: Path, home: Path, llm_ports: list[int], shared=None,
            env_root: Path | None = None, writable=()) -> str:
    """The agent's own sandbox. `llm_ports` are the local ports it may connect to: its models, the embedding
    service, its broker and its egress proxy. The gate passes none: an instance's tests and plugin check get no
    network at all, like `run` without its proxy. Until 2026-10-18 the gate's profile allowed any localhost port
    (network* on "localhost:*"), so instance-written tests could reach every service on the operator's Mac — their dev
    servers and databases, the model and embedding servers; no instance's tests used it."""
    root, home = Path(instance_root).resolve(), Path(home).resolve()
    lines = [
        "(version 1)",
        "(allow default)",
        *_operator_places_closed(),
        *_other_processes_closed(),
        # Writes: only its own directory, terminal/null devices and the `writable` shared folders (_shared).
        "(deny file-write*)",
        f"(allow file-write* (subpath {_q(root)}) (literal \"/dev/null\") (literal \"/dev/tty\")"
        " (regex #\"^/dev/ttys[0-9]+$\") (subpath \"/dev/fd\"))",
        # Reads: nothing of the operator's home except its own directory.
        f"(deny file-read* (subpath {_q(home)}))",
        f"(allow file-read* (subpath {_q(root)}))",
        _ancestors_metadata(root, home),
        *_shared(shared, home, writable),
        *_env_reads(root, env_root, home),
        *_runtime_reads(home),
        *_image_temp_names(),
        _no_secrets(root),
        _no_operator_file_writes(root),
        _no_docs_writes(root),
        _no_memory_exam(),
        # Network: only the given localhost ports (the internet only through the egress proxy among them).
        "(deny network*)",
    ]
    for port in llm_ports:
        lines.append(f'(allow network-outbound (remote ip "localhost:{int(port)}"))')
    return "\n".join(lines) + "\n"


def protected_code(code: Path, home: Path) -> str:
    """Read a supervisor-owned code copy, never write it, even by chmod or rename (#86)."""
    code = Path(code).resolve()
    return "\n".join([*_shared(code, home), f"(deny file-write* (subpath {_q(code)}))"]) + "\n"


RUN_WRITABLE = ("notes", "plugins", "skills", "tests", "shaft", ".tmp", ".venv", ".uv", ".browser")


def _browser_reads(home: Path) -> list[str]:
    """The shared Chromium (supervisor/browser.py), read-only — only in the sandboxes that may
    browse: `run` (nothing but the egress proxy) and jobs. The agent's own sandbox, which its plugins inherit, carries
    the broker token and reaches the model ports, and the gate's has no network: neither reads it, so a browser
    started there fails to launch."""
    from .browser import BROWSERS
    browsers = Path(BROWSERS).resolve()
    rules = [f"(allow file-read* (subpath {_q(browsers)}))"]
    if (meta := _ancestors_metadata(browsers, Path(home).resolve())):
        rules.append(meta)
    return rules


def _runtime_reads(home: Path) -> list[str]:
    """The Mac app's runtime (core.RUNTIME): its Python, which the agent, its plugins and its tests run on (core.PYTHON,
    and a .venv's interpreter links to it), and uv, which `run` uses (pyenv) — read-only, in every profile, and only
    bin/ and python/: never uv's cache. A Homebrew install has no runtime folder and its profiles are unchanged. Until
    2026-11-13 the app-installed Python lived in the closed home folder and could not start in any sandbox."""
    from . import core
    rules = []
    for name in core.RUNTIME_READABLE:
        try:
            folder = core.runtime_dir(name)       # a real folder inside the real runtime, never a link out of it
        except core.RuntimeLayoutError as e:
            core.log(f"sandbox: no read rule for the runtime's {name}/: {e}")
            continue
        if folder is None:
            continue
        rules.append(f"(allow file-read* (subpath {_q(folder)}))")
        if (meta := _ancestors_metadata(folder, Path(home).resolve())):
            rules.append(meta)
    return rules


def _ancestors_metadata(root: Path, home: Path) -> str:
    """Path resolution (realpath) stats every parent directory; allow only their metadata."""
    parents = [p for p in root.parents if p == home or home in p.parents]
    return "(allow file-read-metadata " + " ".join(f"(literal {_q(p)})" for p in parents) + ")" if parents else ""


def run_profile(instance_root: Path, home: Path, shared=None, egress_port: int = 0,
                env_root: Path | None = None, job_state: Path | None = None, shared_write=()) -> str:
    """Stricter than the agent's own sandbox, for commands the agent runs via the broker's `run`:
    writes only to its working areas, its Python environment and its browser profile (.browser/;
    never self/, memory/, inbox/, config.env, .git) and the shared folders in `shared_write`, reads only its own folder in the home directory (and the
    operator's shared folders, if any, and the shared Chromium), and no network but the run's egress proxy (the
    public internet, nothing local). `job_state`: the `run` of a scheduled job confined to the job's own write set
    (SHAFT_JOB_RUN_CONFINED) — until then a job's plugin called `run` and wrote
    notes/ through it, and the job's write limit protected nothing."""
    from .pyenv import DECLARED
    root = Path(instance_root).resolve()
    writable = _job_writes(root, job_state) if job_state else \
        " ".join([*(f"(subpath {_q(root / d)})" for d in RUN_WRITABLE), *(f"(literal {_q(root / f)})" for f in DECLARED)])
    return _command_profile(root, home, writable, shared, [egress_port] if egress_port else [], env_root, shared_write)


def page_profile(folder: Path, home: Path) -> str:
    """For the browser that reads one artifact page (page_draw.py): its own temp folder and the shared Chromium, nothing
    else of the operator's or of any instance, and no network at all."""
    folder = Path(folder).resolve()
    own = f"(subpath {_q(folder)})"
    return _command_profile(folder, home, own, None, [], None) + "\n".join([
        f"(deny file-read* file-write* (subpath {_q(user_folder())}))",       # also the image tools' temp names
        f"(allow file-read* file-write* {own})",
        _ancestors_metadata(folder, user_folder()),
        '(deny mach-lookup (global-name "com.apple.mDNSResponder"))']) + "\n"


def _job_writes(root: Path, state_dir: Path) -> str:
    """What a scheduled job may write: its own state folder (.jobs/<plugin>/), .tmp/ and its browser profile."""
    from .browser import PROFILE
    return (f"(subpath {_q(Path(state_dir).resolve())}) (subpath {_q(root / '.tmp')}) "
            f"(subpath {_q(root / PROFILE)})")


def job_profile(instance_root: Path, home: Path, state_dir: Path, shared=None, egress_port: int = 0,
                broker_port: int = 0, env_root: Path | None = None, shared_write=()) -> str:
    """For a scheduled job: the `run` sandbox, but writes only to the job's own state folder
    (.jobs/<plugin>/), .tmp/ and its browser profile — a cycle running at the same time works on the code, notes and
    mind, and nothing of the job's may be mistaken for its change (the profile is never code and never committed) —
    and the network adds the job's own broker (its supervisor tools). What it means for notes/ goes through its
    schedule's `publishes`, copied by the supervisor after a successful run (jobs.py). The operator's folders in
    `shared_write` are open to it too: they are not the instance's mind, and the operator let it write there."""
    root = Path(instance_root).resolve()
    return _command_profile(root, home, _job_writes(root, state_dir), shared,
                            [p for p in (egress_port, broker_port) if p], env_root, shared_write)


def _command_profile(root: Path, home: Path, writable: str, shared, ports: list[int],
                     env_root: Path | None, shared_write=()) -> str:
    home = Path(home).resolve()
    return "\n".join([
        "(version 1)",
        "(allow default)",
        *_operator_places_closed(),
        *_other_processes_closed(),
        "(deny file-write*)",
        f'(allow file-write* {writable} (literal "/dev/null") (literal "/dev/tty") (subpath "/dev/fd"))',
        f"(deny file-read* (subpath {_q(home)}))",
        f"(allow file-read* (subpath {_q(root)}))",
        _ancestors_metadata(root, home),
        *_shared(shared, home, shared_write),
        *_env_reads(root, env_root, home),
        *_runtime_reads(home),
        *_browser_reads(home),
        *_image_temp_names(),
        _no_secrets(root),
        _no_memory_exam(),
        "(deny network*)",
        *(f'(allow network-outbound (remote ip "localhost:{int(port)}"))' for port in ports),
    ]) + "\n"


# Environment variables an instance may inherit. Everything else — API keys,
# tokens, the operator's shell secrets — is dropped. No LLM_* until 2026-10-24: the prefix passed LLM_API_KEY (and
# any other LLM_ variable the shell or launchd exported) to instance code. The agent reads its LLM_* settings from its
# config.env; an override the supervisor means (a trial's LLM_MODEL) is given by name, as `extra`.
ENV_ALLOW = ("PATH", "HOME", "USER", "LANG", "TERM", "COLUMNS", "LINES", "TZ")
ENV_ALLOW_PREFIXES = ("LC_",)


def agent_env(environ: dict[str, str], **extra: str) -> dict[str, str]:
    """The inherited names in ENV_ALLOW, then `extra`. PATH starts with the folder of the Python that runs SHAFT, so a
    plugin or test that starts `python3` gets that Python: on an app install the launchd PATH has only .runtime/bin
    (uv) before the system's, whose python3 is the Command Line Tools' 3.9."""
    from . import core
    env = {k: v for k, v in environ.items()
           if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIXES)}
    bindir = str(Path(core.PYTHON).parent)
    path = env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    if (Path(bindir) / "python3").exists() and path.split(":")[0] != bindir:
        env["PATH"] = f"{bindir}:{path}"
    env.update(extra)
    return env


def wrap(profile_path: Path, argv: list[str]) -> list[str]:
    return [SANDBOX_EXEC, "-f", str(profile_path), *argv]
