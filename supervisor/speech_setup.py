"""Install server speech on demand. Only this CLI path downloads models."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from . import core, pyenv, speech

PACKAGES = ("pocket-tts==4.0.1", "zyphra-textnorm==0.3.2")
ZONOS_REV = "77a3bafdeb2eb2b99d1c15d2bf3339b6062bfc74"
ZONOS_FILES = ("gguf/backbone-ptq.gguf", "gguf/zac-keep2.gguf", "gguf/spk-encoder.gguf", "gguf/steer.gguf", "gguf/voices/**")
SIZES = {"pocket": "about 1.7 GB", "zonos": "about 1.2 GB"}
RUNTIMES = {"pocket": "about 0.8 GB", "zonos": "about 1.2 GB"}     # the engines' own Python packages, installed


def _save(state):
    path = speech.state_path()
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".speech-")
    staged = Path(filename)
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(state, out)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _run(*command, **kwargs):
    env = {k: v for k, v in os.environ.items() if k != "HF_HUB_OFFLINE"}
    subprocess.run(command, env=env, check=True, **kwargs)


def _pocket(uv):
    python = speech.VENV / "bin" / "python"
    if not python.exists():
        _run(uv, "venv", "--clear", "--python", core.PYTHON, str(speech.VENV))
    _run(uv, "pip", "install", "--python", str(python), *PACKAGES)
    _run(str(python), "-m", "supervisor.speech_worker", "--setup", cwd=core.PROJECT)


def _zonos(uv):
    root = speech.ZONOS
    if not (root / ".git").exists():
        root.parent.mkdir(parents=True, exist_ok=True)
        _run("git", "clone", "https://github.com/Zyphra/ZONOS3-Mini", str(root))
    _run("git", "checkout", "--detach", ZONOS_REV, cwd=root)
    _run("git", "submodule", "update", "--init", "third_party/fusealign-multilingual", cwd=root)
    _run(uv, "sync", "--locked", "--package", "zonos3-mlx", cwd=root)
    _run(str(speech.VENV / "bin" / "python"), "-c",
         "import sys; from huggingface_hub import snapshot_download; "
         "snapshot_download('Zyphra/ZONOS3-Mini', local_dir=sys.argv[1], allow_patterns=sys.argv[2:])",
         str(root), *ZONOS_FILES)


def _on(zonos):
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise RuntimeError("Server speech requires an Apple Silicon Mac.")
    uv = pyenv.uv_binary()
    print(f"Pocket model and voices: {SIZES['pocket']} to download, and {RUNTIMES['pocket']} of packages.", flush=True)
    if zonos:
        print(f"ZONOS model and voices: {SIZES['zonos']} to download, and {RUNTIMES['zonos']} of packages.", flush=True)
    state = speech.state()
    _pocket(uv)
    # A worker may have remembered that the English model is missing before this setup.
    state["pocket"] = uuid.uuid4().hex
    _save(state)
    if zonos:
        _zonos(uv)
        state["zonos"] = state.get("zonos") or uuid.uuid4().hex
        _save(state)


def command(action, zonos=False):
    if action == "status":
        enabled = speech.state()
        for engine, title in (("pocket", "Pocket"), ("zonos", "ZONOS")):
            print(f"{title}: {'on' if enabled.get(engine) else 'off'} (model download: {SIZES[engine]})")
        return 0
    path = speech.state_path()
    try:
        with core.config_lock(path):
            if action == "off":
                path.unlink(missing_ok=True)
                print("Server speech is off. Model files are kept.")
            else:
                _on(zonos)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"shaft speech {action}: {exc}", file=sys.stderr)
        return 1
    return 0
