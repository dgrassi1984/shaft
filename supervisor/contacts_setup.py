"""Install the Contacts crypto worker's isolated environment."""
from pathlib import Path
import subprocess
import sys

from . import pyenv

VENV = Path(__file__).resolve().parents[1] / ".venv-contacts"
PACKAGE = "cryptography==51.0.1"


def python() -> Path:
    return VENV / "bin" / "python"


def setup() -> None:
    uv = pyenv.uv_binary()
    if not python().is_file():
        subprocess.run([uv, "venv", "--clear", "--python", sys.executable, str(VENV)], check=True)
    subprocess.run([uv, "pip", "install", "--python", str(python()), PACKAGE], check=True)
