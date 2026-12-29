"""Home Assistant storage and opt-in SDK fetch wrapper for wake signing keys.

Uses ``homeassistant.helpers.storage.Store`` with ``private=True`` (owner-only
0600 permissions inside HA ``.storage/``) to cache wake signing credentials
fetched from the SHA-256-pinned official SDK archive behind an explicit opt-in.
Never logs key material, and never overwrites or invalidates cached keys on a
failed download/refresh.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import tempfile
import weakref
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .okam.wake import (
    OFFICIAL_SDK_SHA256,
    OFFICIAL_SDK_URL,
    OFFICIAL_SDK_WAKE_SUFFIX,
    WakeCredentials,
    WakeError,
    WakeProtocolError,
    extract_wake_credentials_from_zip_file,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "okam_local.wake_credentials"
STORAGE_VERSION = 1

ENV_ACCESS_KEY = "OKAM_WAKE_ACCESS_KEY"
ENV_SECRET_KEY = "OKAM_WAKE_SECRET_KEY"

DEFAULT_DOWNLOAD_TIMEOUT = 120.0
DOWNLOAD_CHUNK_BYTES = 65536
MAX_SDK_ZIP_BYTES = 128 * 1024 * 1024  # 128 MiB defensive cap (~41 MiB actual SDK zip)

_FETCH_LOCKS: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()


def _get_fetch_lock(hass: Any) -> asyncio.Lock:
    lock = _FETCH_LOCKS.get(hass)
    if lock is None:
        lock = asyncio.Lock()
        _FETCH_LOCKS[hass] = lock
    return lock


def _read_env_credentials() -> WakeCredentials | None:
    access_key = os.environ.get(ENV_ACCESS_KEY, "").strip()
    secret_key = os.environ.get(ENV_SECRET_KEY, "").strip()
    if access_key and secret_key:
        return WakeCredentials(access_key=access_key, secret_key=secret_key)
    return None


def _parse_cached_record(data: Any) -> tuple[WakeCredentials, str] | None:
    if not isinstance(data, dict):
        return None
    access_key = data.get("access_key")
    secret_key = data.get("secret_key")
    sdk_sha256 = data.get("sdk_sha256")
    if (
        not isinstance(access_key, str)
        or not access_key.strip()
        or not isinstance(secret_key, str)
        or not secret_key.strip()
        or not isinstance(sdk_sha256, str)
        or not sdk_sha256.strip()
    ):
        return None
    return (
        WakeCredentials(access_key=access_key, secret_key=secret_key),
        sdk_sha256.strip().lower(),
    )


def _create_temp_zip() -> tuple[str, Any]:
    fh = tempfile.NamedTemporaryFile(prefix="okam_wake_sdk_", suffix=".zip", delete=False)
    return fh.name, fh


def _write_chunk(fh: Any, chunk: bytes) -> None:
    fh.write(chunk)


def _close_and_unlink(fh: Any, tmp_path: str | None) -> None:
    if fh is not None:
        try:
            fh.close()
        except OSError:
            pass
    if tmp_path is not None:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


async def _download_and_extract_credentials(
    hass: HomeAssistant,
    *,
    url: str,
    expected_sha256: str,
    member_suffix: str,
    timeout: float,
    max_zip_bytes: int,
) -> tuple[WakeCredentials, str]:
    session = async_get_clientsession(hass)
    expected_norm = expected_sha256.strip().lower()
    tmp_path: str | None = None
    fh: Any = None
    hasher = hashlib.sha256()
    total_bytes = 0

    try:
        async with asyncio.timeout(timeout):
            async with session.get(url) as resp:
                if resp.status != 200:
                    raise WakeError(f"SDK download failed with HTTP status {resp.status}")
                tmp_path, fh = await hass.async_add_executor_job(_create_temp_zip)
                async for chunk in resp.content.iter_chunked(DOWNLOAD_CHUNK_BYTES):
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    if total_bytes > max_zip_bytes:
                        raise WakeProtocolError(
                            f"SDK download exceeded max allowed size ({max_zip_bytes} bytes)"
                        )
                    hasher.update(chunk)
                    await hass.async_add_executor_job(_write_chunk, fh, chunk)
                await hass.async_add_executor_job(fh.flush)
                await hass.async_add_executor_job(fh.close)
                fh = None

        actual_sha256 = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha256, expected_norm):
            raise WakeProtocolError(
                f"SDK archive SHA-256 mismatch: expected {expected_norm}, got {actual_sha256}"
            )

        creds = await hass.async_add_executor_job(
            lambda: extract_wake_credentials_from_zip_file(
                tmp_path,
                expected_sha256=None,  # already verified incrementally during stream download
                member_suffix=member_suffix,
            )
        )
        return creds, actual_sha256
    finally:
        # File close/unlink on the executor, not the event loop.
        await hass.async_add_executor_job(_close_and_unlink, fh, tmp_path)


async def async_get_wake_credentials(
    hass: HomeAssistant,
    *,
    enabled: bool,
    force_refresh: bool = False,
    url: str = OFFICIAL_SDK_URL,
    expected_sha256: str = OFFICIAL_SDK_SHA256,
    member_suffix: str = OFFICIAL_SDK_WAKE_SUFFIX,
    timeout: float = DEFAULT_DOWNLOAD_TIMEOUT,
    max_zip_bytes: int = MAX_SDK_ZIP_BYTES,
) -> WakeCredentials | None:
    """Return wake signing credentials when opt-in is enabled, else ``None``.

    Precedence when ``enabled=True``:
    1. Environment override (``OKAM_WAKE_ACCESS_KEY`` / ``OKAM_WAKE_SECRET_KEY``)
       without touching cache or network.
    2. Private HA ``Store`` cache matching ``expected_sha256`` (unless ``force_refresh``).
    3. Stream-download the SHA-256-pinned official SDK zip to a temp file, extract
       only the Dart wake helper, delete the temp zip immediately, and cache the
       result. Concurrent calls for the same ``hass`` share one lock so only one
       download runs at a time.

    A failed download/refresh never modifies or clears previously cached keys.
    """
    if not enabled:
        return None

    env_creds = _read_env_credentials()
    if env_creds is not None:
        return env_creds

    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY, private=True)
    expected_norm = expected_sha256.strip().lower()

    async with _get_fetch_lock(hass):
        # Re-check env override inside the lock in case it changed while waiting.
        env_creds = _read_env_credentials()
        if env_creds is not None:
            return env_creds

        cached_raw = await store.async_load()
        cached = _parse_cached_record(cached_raw)
        if not force_refresh and cached is not None:
            cached_creds, cached_sha = cached
            if hmac.compare_digest(cached_sha, expected_norm):
                return cached_creds

        _LOGGER.debug("Fetching pinned SDK archive for wake signing keys")
        creds, actual_sha256 = await _download_and_extract_credentials(
            hass,
            url=url,
            expected_sha256=expected_norm,
            member_suffix=member_suffix,
            timeout=timeout,
            max_zip_bytes=max_zip_bytes,
        )
        await store.async_save(
            {
                "access_key": creds.access_key,
                "secret_key": creds.secret_key,
                "sdk_sha256": actual_sha256,
            }
        )
        _LOGGER.debug("Cached wake signing keys (sdk sha256 prefix=%s)", actual_sha256[:12])
        return creds
