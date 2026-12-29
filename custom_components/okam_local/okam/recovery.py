"""Private, crash-safe recovery records for camera ownership changes."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import tempfile
from dataclasses import asdict
from pathlib import Path

from .session import Credentials

# HA may delay config-entry writes. A successful in-memory update is not a
# durability barrier. Only retire a record after a subsequent process loads it.
_PROCESS = secrets.token_hex(16)


class RecoveryError(RuntimeError):
    """Storage is unavailable or a previous rotation needs reconciliation."""


def record_path(hass, host: str) -> Path | None:
    config = getattr(hass, "config", None)
    if not callable(getattr(config, "path", None)):
        return None
    key = hashlib.sha256(host.encode()).hexdigest()
    return Path(config.path(".storage", f"okam_local.pending.{key}"))


def stage(path, identity, creds, name, rtsp_password, *, previous_password=None):
    """Publish a complete owner-only file before the first write, without overwrite."""
    if path is None:
        raise RecoveryError("Camera recovery storage unavailable")
    record = {
        "process": _PROCESS,
        "identity": asdict(identity),
        "credentials": asdict(creds),
        "previous_password": previous_password,
        "name": name,
        "rtsp_password": rtsp_password,
    }
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete_on_close=False, mode="w") as tmp:
            json.dump(record, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except (OSError, ValueError, TypeError):
        raise RecoveryError("Check storage and retry pairing by manual IP") from None


def discard_if_matches(path, *, owner_password=None, login_token=None):
    """Delete a pending record only when the saved entry credentials match it.

    Used when an entry is removed or its IP changes: a staged rotation whose
    credentials were already persisted to that entry is safe to drop, while a
    genuinely unpersisted rotation is kept so recovery can still reconcile it.
    Returns True when a stale record was removed.
    """
    pending = load(path)
    if pending is None:
        return False
    _record, saved = pending
    if owner_password is not None and saved.owner_password != owner_password:
        return False
    if login_token is not None and saved.login_token != login_token:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


def load(path):
    if path is None:
        return None
    try:
        record = json.loads(path.read_text())
        if not all(isinstance(record[key], str) for key in ("name", "rtsp_password", "process")):
            raise ValueError
        if not isinstance(record["identity"], dict):
            raise ValueError
        if record.get("previous_password") is not None and not isinstance(record["previous_password"], str):
            raise ValueError
        return record, Credentials(**record["credentials"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        raise RecoveryError("Cannot read camera recovery data") from None


def retire(path, creds, fingerprint, rtsp_password, entry_id, data, options):
    """Require a matching rotation and a durable copy of the refreshed entry."""
    pending = load(path)
    if pending is None:
        return
    record, saved = pending
    if (
        record["process"] == _PROCESS or saved != creds
        or record["identity"].get("fingerprint") != fingerprint
        or record["rtsp_password"] != rtsp_password
    ):
        return
    # A recovery flow can create an entry from a previous process's record.
    # Read Core's file directly because its Store can return delayed writes.
    try:
        stored = json.loads(path.with_name("core.config_entries").read_text())
        entries = stored["data"]["entries"]
        if not isinstance(entries, list):
            raise ValueError
    except FileNotFoundError:
        return
    except (ValueError, TypeError, KeyError):
        raise RecoveryError("Cannot verify persisted camera entry") from None
    if any(
        isinstance(entry, dict)
        and entry.get("entry_id") == entry_id
        and entry.get("data") == data
        and entry.get("options", {}) == options
        for entry in entries
    ):
        path.unlink()
