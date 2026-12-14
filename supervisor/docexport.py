"""Convert Markdown to Word with macOS textutil."""
from __future__ import annotations

import html
import subprocess

from .web_views import markdown

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ConversionError(RuntimeError):
    pass


def docx(markdown_text: str, title: str) -> bytes:
    # The Markdown renderer returns the document body before the browser adds comment highlights.
    source = (f'<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
              f'</head><body>{markdown(markdown_text)}</body></html>')
    try:
        result = subprocess.run(
            ["/usr/bin/textutil", "-convert", "docx", "-stdin", "-stdout", "-format", "html"],
            input=source.encode("utf-8"), capture_output=True, timeout=60)
    except subprocess.TimeoutExpired as e:
        stderr = (e.stderr or b"").decode(errors="replace").strip()
        raise ConversionError(f"textutil timed out after 60 seconds. stderr: {stderr or '(empty)'}") from None
    except OSError as e:
        raise ConversionError(f"Could not run textutil: {e}") from None
    if result.returncode or not result.stdout.startswith(b"PK\x03\x04"):
        stderr = result.stderr.decode(errors="replace").strip()
        raise ConversionError(f"textutil did not produce a DOCX (exit code {result.returncode}). "
                              f"stderr: {stderr or '(empty)'}")
    return result.stdout
