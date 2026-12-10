"""Install the Contacts crypto worker's isolated environment."""
from pathlib import Path
import subprocess
import sys

from . import pyenv

VENV = Path(__file__).resolve().parents[1] / ".venv-contacts"
PACKAGE = "cryptography==51.0.1"


class SetupError(RuntimeError):
    pass


def python() -> Path:
    return VENV / "bin" / "python"


def setup() -> None:
    try:
        uv = pyenv.uv_binary()
    except RuntimeError:
        raise SetupError("Contacts setup needs uv. Install uv or repair the SHAFT runtime, then try again.") from None
    if not python().is_file():
        _run([uv, "venv", "--clear", "--python", sys.executable, str(VENV)],
             "Could not create the Contacts encryption environment.")
    _run([uv, "pip", "install", "--python", str(python()), PACKAGE],
         "Could not install the Contacts encryption package. Check access to the package index and try again.")


def _run(args, problem):
    try:
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise SetupError(problem) from None
