"""Operator-only Google Docs conversion of a Word export."""
from __future__ import annotations

from . import google, google_export
from .docexport import DOCX

DOCUMENT = "application/vnd.google-apps.document"
_RELOGIN = "Exporting to Google Docs needs Log in again. "


def accounts():
    return google_export.accounts(_RELOGIN)


def export(alias: str, title: str, docx_bytes: bytes) -> dict:
    if not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias):
        raise ValueError("Invalid Google account alias.")
    if not isinstance(title, str) or not title.strip() or any(ord(c) < 32 for c in title):
        raise ValueError("Give the document a title.")
    if not isinstance(docx_bytes, bytes) or not docx_bytes.startswith(b"PK\x03\x04"):
        raise ValueError("Expected Word file bytes.")
    return google_export.upload(alias, title, docx_bytes, kind="document", media_type=DOCX,
                                google_type=DOCUMENT, relogin=_RELOGIN)
