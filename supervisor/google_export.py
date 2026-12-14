"""Shared operator-account Drive upload for Google Docs and Slides exports."""
from __future__ import annotations

import json
import re
import secrets

from . import core, google


def _why(alias: str, saved: dict, relogin: str) -> str:
    if google.DRIVE_FILE not in google.scopes(saved):
        return relogin + google.missing_scope_message(alias, saved, google.DRIVE_FILE)
    return ""


def accounts(relogin: str) -> list[dict]:
    result = []
    for alias, saved in google.accounts().items():
        why = _why(alias, saved, relogin)
        result.append({"alias": alias, "email": saved.get("address", ""), "ready": not why, "why": why})
    return result


def upload(alias: str, title: str, data: bytes, *, kind: str, media_type: str, google_type: str, relogin: str) -> dict:
    saved = google.account(alias)
    if saved is None:
        raise google.AccountError(f"Google account {alias!r} is not logged in. Log in on Access.")
    if why := _why(alias, saved, relogin):
        raise google.AccountError(why)
    account = google.Account(alias, core.secrets_env())
    boundary = secrets.token_hex(24)
    start = f"--{boundary}\r\n"
    metadata = json.dumps({"name": title, "mimeType": google_type})
    body = (f"{start}Content-Type: application/json; charset=UTF-8\r\n\r\n{metadata}\r\n"
            f"{start}Content-Type: {media_type}\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    try:
        result = account.upload("POST", google.DRIVE_CREATE, body, f"multipart/related; boundary={boundary}",
                                uploadType="multipart", fields="id")
    except google.AccountError as e:
        raise google.AccountError(relogin + str(e)) from None
    file_id = result.get("id") if isinstance(result, dict) else None
    if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise google.ApiError(502, f"Google did not return a {kind} ID.")
    return {"id": file_id, "url": f"https://docs.google.com/{kind}/d/{file_id}/edit"}
