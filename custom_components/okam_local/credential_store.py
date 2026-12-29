"""Resolve camera entries and persist verified credentials."""

from __future__ import annotations

import logging

from homeassistant import config_entries

from .const import (
    CONF_DETECTION_BASELINE,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_HOST,
    CONF_IS_LOW_POWER,
    CONF_IS_NO_RTSP,
    CONF_LOGIN_TOKEN,
    CONF_OWNER_PASSWORD,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RESTORE_PENDING,
    CONF_RTSP_PASSWORD,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    DEFAULT_DEVICE_PASSWORD,
    DOMAIN,
)
from .okam.cipher import normalize_p2p_key
from .okam.discovery import (
    format_pppp_fingerprint_key,
)
from .okam.session import (
    Credentials,
)

_LOGGER = logging.getLogger(f"{__package__}.config_flow")


def _resolve_camera_entry(hass, creds, fingerprint):
    """Require every stored field to agree, including across DHCP changes."""
    expected = {
        CONF_VUID: creds.vuid,
        CONF_TRANSPORT_UID: creds.transport_uid,
        CONF_PPP_FINGERPRINT: format_pppp_fingerprint_key(fingerprint),
    }
    stable = set(filter(None, expected.values()))
    matches = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        data = entry.data
        actual = {key: data.get(key) for key in expected}
        actual[CONF_PPP_FINGERPRINT] = format_pppp_fingerprint_key(
            data.get(CONF_PPP_FINGERPRINT) or ""
        )
        unique = getattr(entry, "unique_id", None)
        if unique == data.get(CONF_HOST):
            unique = None
        # Cross-field overlap identifies potential conflicts only. A host
        # alone is sufficient solely for entries without stable identifiers.
        if data.get(CONF_HOST) != creds.host and not stable.intersection(
            [unique, *actual.values()]
        ):
            continue
        if (unique and unique not in stable) or any(
            value and value != expected[key] for key, value in actual.items()
        ):
            raise ValueError("Conflicting or incomplete camera identity")
        matches.append(entry)
    if len(matches) > 1:
        raise ValueError("Multiple matching camera entries")
    return matches[0] if matches else None


def _credentials_saved(entry, data):
    return (
        CONF_LOGIN_TOKEN not in entry.options
        and CONF_RTSP_PASSWORD not in entry.options
        and all(entry.data.get(k) == v for k, v in data.items())
    )


async def _save_credentials(hass, entry, resolve, title, data, options, attempts=2):
    """Verify effective credentials before allowing setup or reload."""
    manager = hass.config_entries
    entry_id = entry.entry_id
    unique_id = getattr(entry, "unique_id", None)
    keys = (CONF_HOST, CONF_VUID, CONF_TRANSPORT_UID, CONF_PPP_FINGERPRINT)
    original = {key: entry.data.get(key) for key in keys}

    def matches():
        if getattr(entry, "unique_id", None) != unique_id or any(
            entry.data.get(key) not in (original[key], data.get(key)) for key in keys
        ):
            return False
        try:
            return resolve() is entry and entry.entry_id == entry_id
        except ValueError:
            return False

    async def fail_closed():
        disabler = getattr(config_entries, "ConfigEntryDisabler", None)
        for _ in range(2):
            if getattr(entry, "disabled_by", None) is not None:
                break
            try:
                await manager.async_set_disabled_by(entry_id, getattr(disabler, "USER", "user"))
            except Exception:
                continue
        confirmed = getattr(entry, "disabled_by", None) is not None and any(
            candidate is entry for candidate in manager.async_entries(DOMAIN)
        )
        _LOGGER.warning("Credential repair failed. Entry %s.",
                        "confirmed disabled" if confirmed else "state unknown")
        raise RuntimeError("Check entry storage and retry pairing") from None

    for _ in range(attempts):
        if not matches():
            await fail_closed()
        try:
            changed = manager.async_update_entry(
                entry, title=title, data={
                    **{key: entry.data[key] for key in (
                        CONF_EVENT_TOKEN,
                        CONF_DETECTION_BASELINE,
                        CONF_RESTORE_PENDING,
                        CONF_IS_LOW_POWER,
                        CONF_IS_NO_RTSP,
                    ) if key in entry.data},
                    **data,
                }, options=dict(options)
            )
        except Exception:
            continue
        if not matches():
            await fail_closed()
        if _credentials_saved(entry, data):
            break
    else:
        await fail_closed()
    if getattr(entry, "disabled_by", None) is not None:
        try:
            await manager.async_set_disabled_by(entry_id, None)
        except Exception:
            await fail_closed()
        if not matches() or entry.disabled_by is not None or not _credentials_saved(entry, data):
            await fail_closed()
    elif not (changed and getattr(entry, "update_listeners", ())):
        await manager.async_reload(entry.entry_id)


def _entry_creds(
    entry: config_entries.ConfigEntry, *, host_override: str | None = None
) -> Credentials:
    """Build Credentials for an existing config entry (owner or coexist)."""
    is_coexist = not bool(entry.data.get(CONF_USER_ID))
    owner_password = (
        entry.options.get(CONF_RTSP_PASSWORD)
        or entry.data.get(CONF_RTSP_PASSWORD)
        or entry.data[CONF_OWNER_PASSWORD]
        if is_coexist
        else entry.data[CONF_OWNER_PASSWORD]
    )
    return Credentials(
        host=host_override or entry.data[CONF_HOST],
        owner_password=owner_password,
        user_id=entry.data[CONF_USER_ID],
        login_token=(
            entry.options.get(CONF_LOGIN_TOKEN)
            or entry.data.get(CONF_LOGIN_TOKEN, "")
        ),
        device_password=entry.data.get(
            CONF_DEVICE_PASSWORD, DEFAULT_DEVICE_PASSWORD
        ),
        vuid=entry.data.get(CONF_VUID, ""),
        transport_uid=entry.data.get(CONF_TRANSPORT_UID, ""),
        p2p_key=normalize_p2p_key(entry.data.get(CONF_P2P_KEY)),
    )
