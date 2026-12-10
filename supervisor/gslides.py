"""Operator-only Google Slides conversion of a PowerPoint export."""
from __future__ import annotations

import json
import re
import secrets

from . import core, google

BODY_LIMIT = 100_000_000
PRESENTATION = "application/vnd.google-apps.presentation"
POWERPOINT = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _why(alias, saved):
    if google.DRIVE_FILE not in google.scopes(saved):
        return google.LATER_SCOPES[google.DRIVE_FILE] + google.missing_scope_message(alias, saved, google.DRIVE_FILE)
    return ""


def accounts():
    result = []
    for alias, saved in google.accounts().items():
        why = _why(alias, saved)
        result.append({"alias": alias, "email": saved.get("address", ""), "ready": not why, "why": why})
    return result


def export(alias: str, title: str, pptx: bytes) -> dict:
    if not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias):
        raise ValueError("Invalid Google account alias.")
    if not isinstance(title, str) or not title.strip() or len(title) > 200 or any(ord(c) < 32 for c in title):
        raise ValueError("Give the presentation a title of at most 200 characters.")
    if not isinstance(pptx, bytes) or not pptx.startswith(b"PK\x03\x04") or len(pptx) > BODY_LIMIT:
        raise ValueError("Expected PowerPoint file bytes.")
    saved = google.account(alias)
    if saved is None:
        raise google.AccountError(f"Google account {alias!r} is not logged in. Log in on Access.")
    if why := _why(alias, saved):
        raise google.AccountError(why)
    account = google.Account(alias, core.secrets_env())
    boundary = secrets.token_hex(24)
    start = f"--{boundary}\r\n"
    metadata = json.dumps({"name": title, "mimeType": PRESENTATION})
    body = (f"{start}Content-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n"
            f"{start}Content-Type: {POWERPOINT}\r\n\r\n").encode() + pptx + f"\r\n--{boundary}--\r\n".encode()
    try:
        result = account.upload("POST", google.DRIVE_CREATE, body, f"multipart/related; boundary={boundary}",
                                uploadType="multipart", fields="id")
    except google.AccountError as e:
        raise google.AccountError(google.LATER_SCOPES[google.DRIVE_FILE] + str(e)) from None
    file_id = result.get("id") if isinstance(result, dict) else None
    if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise google.ApiError(502, "Google did not return a presentation ID.")
    return {"id": file_id, "url": f"https://docs.google.com/presentation/d/{file_id}/edit"}
