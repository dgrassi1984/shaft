"""Operator-only Google Slides conversion of a PowerPoint export."""
from __future__ import annotations

from . import google, google_export

BODY_LIMIT = 100_000_000
PRESENTATION = "application/vnd.google-apps.presentation"
POWERPOINT = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def accounts():
    return google_export.accounts(google.LATER_SCOPES[google.DRIVE_FILE])


def export(alias: str, title: str, pptx: bytes) -> dict:
    if not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias):
        raise ValueError("Invalid Google account alias.")
    if not isinstance(title, str) or not title.strip() or len(title) > 200 or any(ord(c) < 32 for c in title):
        raise ValueError("Give the presentation a title of at most 200 characters.")
    if not isinstance(pptx, bytes) or not pptx.startswith(b"PK\x03\x04") or len(pptx) > BODY_LIMIT:
        raise ValueError("Expected PowerPoint file bytes.")
    return google_export.upload(alias, title, pptx, kind="presentation", media_type=POWERPOINT,
                                google_type=PRESENTATION, relogin=google.LATER_SCOPES[google.DRIVE_FILE])
