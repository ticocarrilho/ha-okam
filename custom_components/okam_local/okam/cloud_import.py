"""One-time O-KAM / Eye4 cloud credential import (keep-app full local control).

Uses the un-signed WebViewer API (`api-{1..5}.eye4.cn`) ONCE during setup to
fetch the camera's local `owner_password`, `user_id`, and `login_token`.
The user's O-KAM account password is NEVER stored; all subsequent camera
control runs 100% locally over P2P UDP while keeping the stock O-KAM app working.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .hlp2p import parse_transport_uid
from .session import OkamError

_API_AREAS = (1, 2, 3, 4, 5)
_LOGGER = logging.getLogger(__name__)
_CLIENT_VERSION = "10.0.1"
_OEM_ID = "VSTC"
_APP_CRYPTO_SALT = "_+Vstarcam++20200715"
_DEFAULT_TIMEOUT = 10.0
_ENRICHMENT_REQUEST_TIMEOUT = 3.0
_ENRICHMENT_BUDGET_SECONDS = 7.0
_ENRICHMENT_MAX_WORKERS = 4
_VUID_RESOLVE_URL = "https://vuid.eye4.cn"
_INITSTRING_URL = "https://authentication.eye4.cn/getInitstring"
_VUID_HOST = urllib.parse.urlparse(_VUID_RESOLVE_URL).netloc
_INITSTRING_HOST = urllib.parse.urlparse(_INITSTRING_URL).netloc
_VIRTUAL_ID_PATTERN = re.compile(r"^[A-Za-z]+\d{7,}.*[A-Za-z]$")
_P2P_KEY_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_ALNUM_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]+$")
_DEFAULT_FACTORY_PASSWORD = "888888"


class OkamCloudError(OkamError):
    """Base error for one-time O-KAM cloud import."""


class OkamCloudUserNotFound(OkamCloudError):
    """Account was not found on any api-{1..5}.eye4.cn region."""


class OkamCloudAuthError(OkamCloudError):
    """Account password rejected (or temporarily rate-limited)."""


@dataclass(frozen=True)
class CloudCameraRecord:
    """Local credentials extracted from a single O-KAM cloud device record."""

    uid: str
    nickname: str
    owner_password: str
    user_id: str
    login_token: str
    model: str = ""
    version: str = ""
    p2p_key: str = ""
    transport_uid: str = ""
    password_candidates: tuple[str, ...] = ()

    def candidate_passwords(self) -> tuple[str, ...]:
        """Ordered deduplicated local owner-password candidates to try."""
        if self.password_candidates:
            return self.password_candidates
        return (self.owner_password,) if self.owner_password else ()


def classify_initstring(initstring: str) -> tuple[str, str]:
    """Classify an Eye4 getInitstring value into `(transport_class, p2p_key)`.

    Returns:
    - `("hlp2p", "")` for `DAS-...` initstrings.
    - `("cs2", "<key>")` for CS2 PPPP `<encoded>:<key>` initstrings.
    - `("ilnk", "")` for iLnk/XQP2P `-$$` initstrings.
    - `("unknown", "")` for empty, malformed, or unrecognized values.
    Never logs or echoes the input value.
    """
    if not isinstance(initstring, str):
        return "unknown", ""
    value = initstring.strip()
    if not value or len(value) > 4096:
        return "unknown", ""
    if value.startswith("DAS-"):
        return "hlp2p", ""
    if "://" in value:
        return "unknown", ""
    if "-$$" in value:
        return "ilnk", ""
    if ":" in value:
        prefix, _, key = value.rpartition(":")
        if (
            len(prefix) >= 8
            and prefix.isascii()
            and prefix.isalpha()
            and prefix.isupper()
            and _P2P_KEY_PATTERN.fullmatch(key)
            and any(ch.isalpha() for ch in key)
        ):
            return "cs2", key
    return "unknown", ""


class _EnrichmentState:
    """Per-fetch cache, deadline, and dead-host state for transport enrichment."""

    def __init__(self, budget: float) -> None:
        self._lock = threading.Lock()
        self.deadline = time.monotonic() + budget
        self._dead_hosts: set[str] = set()
        self._vuid_cache: dict[str, str] = {}
        self._vuid_inflight: dict[str, threading.Event] = {}
        self._initstring_cache: dict[str, tuple[str, str]] = {}
        self._initstring_inflight: dict[str, threading.Event] = {}

    def remaining(self) -> float | None:
        rem = self.deadline - time.monotonic()
        return rem if rem > 0 else None

    def remaining_timeout(self, req_timeout: float) -> float | None:
        rem = self.remaining()
        if rem is None:
            return None
        return min(req_timeout, rem)

    def is_host_dead(self, host: str) -> bool:
        with self._lock:
            return host in self._dead_hosts

    def mark_host_dead(self, host: str) -> None:
        with self._lock:
            already = host in self._dead_hosts
            self._dead_hosts.add(host)
        if not already:
            _LOGGER.debug(
                "Skipping remaining enrichment calls to %s for this fetch after failure",
                host,
            )

    def begin_vuid(self, raw_uid: str) -> tuple[bool, str | None, threading.Event | None]:
        with self._lock:
            if raw_uid in self._vuid_cache:
                return False, self._vuid_cache[raw_uid], None
            if _VUID_HOST in self._dead_hosts:
                return False, raw_uid, None
            inflight = self._vuid_inflight.get(raw_uid)
            if inflight is not None:
                return False, None, inflight
            event = threading.Event()
            self._vuid_inflight[raw_uid] = event
            return True, None, event

    def finish_vuid(
        self, raw_uid: str, resolved: str, event: threading.Event, *, cache: bool
    ) -> None:
        with self._lock:
            if cache:
                self._vuid_cache[raw_uid] = resolved
            if self._vuid_inflight.get(raw_uid) is event:
                self._vuid_inflight.pop(raw_uid, None)
            event.set()

    def get_vuid_cached(self, raw_uid: str) -> str:
        with self._lock:
            return self._vuid_cache.get(raw_uid, raw_uid)

    def begin_initstring(
        self, prefix4: str
    ) -> tuple[bool, tuple[str, str] | None, threading.Event | None]:
        with self._lock:
            if prefix4 in self._initstring_cache:
                return False, self._initstring_cache[prefix4], None
            if _INITSTRING_HOST in self._dead_hosts:
                return False, ("unknown", ""), None
            inflight = self._initstring_inflight.get(prefix4)
            if inflight is not None:
                return False, None, inflight
            event = threading.Event()
            self._initstring_inflight[prefix4] = event
            return True, None, event

    def finish_initstring(
        self,
        prefix4: str,
        result: tuple[str, str],
        event: threading.Event,
        *,
        cache: bool,
    ) -> None:
        with self._lock:
            if cache:
                self._initstring_cache[prefix4] = result
            if self._initstring_inflight.get(prefix4) is event:
                self._initstring_inflight.pop(prefix4, None)
            event.set()

    def get_initstring_cached(self, prefix4: str) -> tuple[str, str]:
        with self._lock:
            return self._initstring_cache.get(prefix4, ("unknown", ""))


def _resolve_vuid_unauth(
    uid: str,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    state: _EnrichmentState | None = None,
) -> str:
    """Resolve a virtual UID via unauthenticated GET vuid.eye4.cn (non-fatal)."""
    raw = (uid or "").strip()
    if not raw or _VIRTUAL_ID_PATTERN.fullmatch(raw) is None:
        return raw
    prefix = raw[:4]
    req_timeout = min(timeout, _ENRICHMENT_REQUEST_TIMEOUT)
    event: threading.Event | None = None
    if state is not None:
        is_owner, cached, event = state.begin_vuid(raw)
        if not is_owner:
            if cached is not None:
                if state.is_host_dead(_VUID_HOST) and cached == raw:
                    _LOGGER.debug(
                        "Skipping VUID resolve for prefix %s: %s unavailable",
                        prefix,
                        _VUID_HOST,
                    )
                return cached
            assert event is not None
            wait_timeout = state.remaining()
            if wait_timeout is None or not event.wait(timeout=wait_timeout):
                return raw
            return state.get_vuid_cached(raw)
    resolved_out = raw
    cache_result = False
    try:
        if state is not None:
            eff_timeout = state.remaining_timeout(req_timeout)
            if eff_timeout is None:
                return raw
            if state.is_host_dead(_VUID_HOST):
                return raw
        else:
            eff_timeout = req_timeout
        query = urllib.parse.urlencode({"vuid": raw})
        try:
            status, data = _http_json(
                f"{_VUID_RESOLVE_URL}?{query}",
                timeout=eff_timeout,
                accept="application/json",
            )
        except OkamCloudError as err:
            if state is not None:
                state.mark_host_dead(_VUID_HOST)
            _LOGGER.debug(
                "VUID resolve failed for prefix %s: %s", prefix, type(err).__name__
            )
            return raw
        if status != 200 or not isinstance(data, dict):
            _LOGGER.debug("VUID resolve returned HTTP %s for prefix %s", status, prefix)
            cache_result = True
            return raw
        resolved = data.get("uid")
        if isinstance(resolved, str) and 4 <= len(resolved.strip()) <= 256:
            resolved_out = resolved.strip()
            cache_result = True
            return resolved_out
        _LOGGER.debug("VUID resolve returned invalid payload for prefix %s", prefix)
        cache_result = True
        return raw
    finally:
        if state is not None and event is not None:
            state.finish_vuid(raw, resolved_out, event, cache=cache_result)


def _lookup_initstring(
    prefix4: str,
    *,
    timeout: float,
    state: _EnrichmentState | None = None,
) -> tuple[str, str]:
    """Fetch and classify `getInitstring` for a 4-char UID prefix (non-fatal)."""
    req_timeout = min(timeout, _ENRICHMENT_REQUEST_TIMEOUT)
    event: threading.Event | None = None
    if state is not None:
        is_owner, cached, event = state.begin_initstring(prefix4)
        if not is_owner:
            if cached is not None:
                if state.is_host_dead(_INITSTRING_HOST) and cached == ("unknown", ""):
                    _LOGGER.debug(
                        "Skipping getInitstring for prefix %s: %s unavailable",
                        prefix4,
                        _INITSTRING_HOST,
                    )
                return cached
            assert event is not None
            wait_timeout = state.remaining()
            if wait_timeout is None or not event.wait(timeout=wait_timeout):
                return "unknown", ""
            return state.get_initstring_cached(prefix4)
    result = ("unknown", "")
    cache_result = False
    try:
        if state is not None:
            eff_timeout = state.remaining_timeout(req_timeout)
            if eff_timeout is None:
                return result
            if state.is_host_dead(_INITSTRING_HOST):
                return result
        else:
            eff_timeout = req_timeout
        body = json.dumps({"uid": [prefix4]}, separators=(",", ":")).encode("ascii")
        try:
            status, data = _http_json(
                _INITSTRING_URL,
                data=body,
                timeout=eff_timeout,
                content_type="application/json; charset=utf-8",
                accept="application/json",
            )
        except OkamCloudError as err:
            if state is not None:
                state.mark_host_dead(_INITSTRING_HOST)
            _LOGGER.debug(
                "getInitstring failed for prefix %s: %s", prefix4, type(err).__name__
            )
            return result
        if (
            status != 200
            or not isinstance(data, list)
            or not data
            or not isinstance(data[0], str)
        ):
            _LOGGER.debug(
                "getInitstring returned unexpected response (HTTP %s) for prefix %s",
                status,
                prefix4,
            )
            cache_result = True
            return result
        tclass, key = classify_initstring(data[0])
        _LOGGER.debug(
            "Resolved transport for prefix %s: class=%s key=%s",
            prefix4,
            tclass,
            key or "-",
        )
        result = (tclass, key)
        cache_result = True
        return result
    finally:
        if state is not None and event is not None:
            state.finish_initstring(prefix4, result, event, cache=cache_result)


def _resolve_cloud_transport_with_state(
    uid: str,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    state: _EnrichmentState | None = None,
) -> tuple[str, str, str]:
    """Resolve `(transport_class, p2p_key, transport_uid)` with optional fetch state."""
    raw = (uid or "").strip()
    if len(raw) < 4 or len(raw) > 256:
        return "unknown", "", ""
    req_timeout = min(timeout, _ENRICHMENT_REQUEST_TIMEOUT)
    resolved_uid = _resolve_vuid_unauth(raw, timeout=req_timeout, state=state)
    prefix4 = resolved_uid[:4]
    if len(prefix4) != 4 or not prefix4.isalnum():
        return "unknown", "", ""
    tclass, key = _lookup_initstring(prefix4, timeout=req_timeout, state=state)
    if tclass == "hlp2p":
        tuid = resolved_uid if parse_transport_uid(resolved_uid) is not None else ""
        return "hlp2p", "", tuid
    if tclass == "cs2":
        return "cs2", key, ""
    return tclass, "", ""


def resolve_cloud_transport(
    uid: str, *, timeout: float = _DEFAULT_TIMEOUT
) -> tuple[str, str, str]:
    """Resolve `(transport_class, p2p_key, transport_uid)` unauthenticated.

    Calls `vuid.eye4.cn` when `uid` matches the virtual-ID pattern, then
    `POST authentication.eye4.cn/getInitstring` with `{"uid": [prefix4]}`.
    Per-request timeouts are capped at 3.0 seconds. All errors are non-fatal
    and return `("unknown", "", "")`. Logs only the 4-char prefix, transport
    class, and CS2 key name (never full UIDs or IPs).
    """
    return _resolve_cloud_transport_with_state(uid, timeout=timeout, state=None)


def _enrich_cloud_records(
    records: list[CloudCameraRecord],
    *,
    timeout: float,
    budget: float,
) -> list[CloudCameraRecord]:
    """Enrich cloud records concurrently within a bounded wall-clock budget.

    Caches `getInitstring` by `prefix4`, caps each enrichment HTTP call at
    3.0 seconds, short-circuits dead enrichment hosts for the rest of the
    fetch, and leaves unfinished records on defaults when `budget` expires.
    """
    if not records or budget <= 0:
        return list(records)
    req_timeout = min(timeout, _ENRICHMENT_REQUEST_TIMEOUT)
    state = _EnrichmentState(budget=budget)
    resolved = list(records)
    max_workers = min(_ENRICHMENT_MAX_WORKERS, len(records))
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    not_done: set[concurrent.futures.Future[tuple[str, str, str]]] = set()
    try:
        futures = {
            executor.submit(
                _resolve_cloud_transport_with_state,
                rec.uid,
                timeout=req_timeout,
                state=state,
            ): idx
            for idx, rec in enumerate(records)
        }
        wait_timeout = max(0.0, state.remaining() or 0.0)
        done, not_done = concurrent.futures.wait(futures.keys(), timeout=wait_timeout)
        for fut in done:
            if fut.cancelled() or fut.exception() is not None:
                continue
            idx = futures[fut]
            rec = records[idx]
            tclass, p2p_key, transport_uid = fut.result()
            if tclass == "cs2" and p2p_key:
                resolved[idx] = CloudCameraRecord(
                    uid=rec.uid,
                    nickname=rec.nickname,
                    owner_password=rec.owner_password,
                    user_id=rec.user_id,
                    login_token=rec.login_token,
                    model=rec.model,
                    version=rec.version,
                    p2p_key=p2p_key,
                    transport_uid="",
                    password_candidates=rec.password_candidates,
                )
            elif tclass == "hlp2p" and transport_uid:
                resolved[idx] = CloudCameraRecord(
                    uid=rec.uid,
                    nickname=rec.nickname,
                    owner_password=rec.owner_password,
                    user_id=rec.user_id,
                    login_token=rec.login_token,
                    model=rec.model,
                    version=rec.version,
                    p2p_key="",
                    transport_uid=transport_uid,
                    password_candidates=rec.password_candidates,
                )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    if not_done:
        _LOGGER.debug(
            "Cloud transport enrichment budget expired with %d/%d record(s) left on defaults",
            len(not_done),
            len(records),
        )
    return resolved


def derive_owner_password(security_hex: str, double_check: str) -> str:
    """Derive a camera's local owner password from Eye4 `security` + `doubleCheck`."""
    raw = bytes.fromhex(security_hex.strip())
    if not raw or len(raw) % 16 != 0:
        raise ValueError("security ciphertext must be a non-empty multiple of 16 bytes")
    key = hashlib.md5(f"{double_check}{_APP_CRYPTO_SALT}".encode("utf-8")).digest()
    decryptor = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).decryptor()
    padded = decryptor.update(raw) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plaintext = unpadder.update(padded) + unpadder.finalize()
    return plaintext.decode("utf-8")


def _is_printable_ascii_candidate(value: str) -> bool:
    return bool(value) and len(value) <= 64 and all(0x20 <= ord(ch) <= 0x7E for ch in value)


def _append_unique_candidate(target: list[str], value: str) -> None:
    cleaned = value.strip()
    if cleaned and cleaned not in target:
        target.append(cleaned)


def _try_decrypt_candidate(blob: str, key: str) -> str | None:
    try:
        plain = derive_owner_password(blob, key).strip()
    except (ValueError, UnicodeDecodeError):
        return None
    return plain or None


def _extract_password_candidates(item: dict, userid: str) -> tuple[str, ...]:
    """Return ordered deduplicated local owner-password candidates for a cloud record.

    Follows the O-KAM Pro fallback chain (minus ``encryptionPwd`` / ``decryptOld``,
    which is deferred pending precise native/Dart derivation confirmation):
    1. ``securityPwd`` decrypted with ``doubleCheck``, then ``userid`` (alnum preferred).
    2. ``security`` decrypted with ``doubleCheck``, then ``userid`` (alnum preferred).
    3. Raw ``password`` when non-empty and not ``"888888"``.
    4. Any printable ASCII non-alphanumeric decrypted fallbacks (length <= 64).
    5. ``"888888"`` when ``password == "888888"`` or no other candidate exists.

    Never logs candidate values.
    """
    candidates: list[str] = []
    non_alnum_fallback: list[str] = []
    double_check = str(item.get("doubleCheck") or "").strip()
    uid_key = str(userid or "").strip()
    keys: list[str] = []
    if double_check:
        keys.append(double_check)
    if uid_key and uid_key != double_check:
        keys.append(uid_key)

    for field_name in ("securityPwd", "security"):
        blob = str(item.get(field_name) or "").strip()
        if not blob:
            continue
        for key in keys:
            dec = _try_decrypt_candidate(blob, key)
            if not dec:
                continue
            if _ALNUM_PASSWORD_RE.fullmatch(dec):
                _append_unique_candidate(candidates, dec)
            elif _is_printable_ascii_candidate(dec):
                _append_unique_candidate(non_alnum_fallback, dec)

    raw_password = str(item.get("password") or "").strip()
    if raw_password and raw_password != _DEFAULT_FACTORY_PASSWORD:
        _append_unique_candidate(candidates, raw_password)
    for fallback in non_alnum_fallback:
        _append_unique_candidate(candidates, fallback)
    if raw_password == _DEFAULT_FACTORY_PASSWORD or not candidates:
        _append_unique_candidate(candidates, _DEFAULT_FACTORY_PASSWORD)
    return tuple(candidates)


def _set_response_timeout(resp: object, remaining: float) -> None:
    """Shrink the underlying HTTPResponse socket timeout to remaining seconds."""
    fp = getattr(resp, "fp", None)
    raw_fp = getattr(fp, "raw", None)
    sock = (
        getattr(raw_fp, "_sock", None)
        or getattr(fp, "_sock", None)
        or getattr(resp, "_sock", None)
    )
    if sock is not None and hasattr(sock, "settimeout"):
        sock.settimeout(remaining)


def _http_json(
    url: str,
    *,
    data: bytes | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
    content_type: str | None = None,
    accept: str | None = None,
) -> tuple[int, object]:
    headers = {"client_version": _CLIENT_VERSION}
    if accept is not None:
        headers["Accept"] = accept
    if data is not None:
        headers["Content-Type"] = content_type or "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        if timeout <= 0:
            raise TimeoutError("Cloud response deadline expired")
        # Share one outer deadline across connect, headers, and body reads,
        # shrinking the socket timeout before each read so trickling responses
        # cannot exceed the overall timeout.
        deadline = time.monotonic() + timeout
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Cloud response deadline expired")
                _set_response_timeout(resp, remaining)
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError("Cloud response deadline expired")
                raw.extend(chunk)
                if len(raw) > 16 * 1024 * 1024:
                    raise OkamCloudError("Cloud response too large")
            body = raw.decode("utf-8", errors="replace")
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as err:
        return err.code, {}
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as err:
        raise OkamCloudError(f"Could not reach Eye4 cloud service: {err}") from err
    except json.JSONDecodeError as err:
        raise OkamCloudError("Unexpected non-JSON response from Eye4 cloud service") from err


def _resolve_accounts(
    account: str,
    timeout: float = _DEFAULT_TIMEOUT,
) -> list[tuple[str, int]]:
    """Find all (userid, dbArea) hits across api-1..api-5.eye4.cn concurrently.

    Probes all regions in parallel and waits for every region to finish (no
    early exit and no abandoned threads) so duplicate-username accounts living
    in multiple regions are all collected. Hits are deduplicated by
    ``(str(userid), int(db_area))`` and returned in deterministic ascending
    ``db_area`` order. Transient transport errors, timeouts, non-JSON bodies,
    and unexpected HTTP statuses are skipped per region. Raises OkamCloudError
    only when no hit was found and no region produced a usable absent response
    (404 or 200 JSON dict); otherwise raises OkamCloudUserNotFound.
    """
    payload = urllib.parse.urlencode({"name": account.strip(), "oemid": _OEM_ID}).encode("utf-8")
    last_error_by_area: dict[int, OkamCloudError] = {}
    region_errors_by_area: dict[int, str] = {}
    hits: set[tuple[str, int]] = set()
    saw_absent = False

    def _probe_area(area: int) -> tuple[int, tuple[int, object] | OkamCloudError]:
        try:
            return area, _http_json(
                f"https://api-{area}.eye4.cn/user/summary",
                data=payload,
                timeout=timeout,
            )
        except OkamCloudError as err:
            return area, err

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(_API_AREAS)) as executor:
        futures = [executor.submit(_probe_area, area) for area in _API_AREAS]
        for future in concurrent.futures.as_completed(futures):
            area, result = future.result()
            if isinstance(result, OkamCloudError):
                _LOGGER.debug("Eye4 region api-%s.eye4.cn lookup failed: %s", area, result)
                last_error_by_area[area] = result
                region_errors_by_area[area] = f"api-{area}: {result}"
                continue
            status, data = result
            if status == 404:
                saw_absent = True
                continue
            if status != 200 or not isinstance(data, dict):
                detail = f"HTTP {status}" if status != 200 else "non-object JSON body"
                _LOGGER.debug(
                    "Eye4 region api-%s.eye4.cn returned unexpected response (%s)",
                    area,
                    detail,
                )
                last_error_by_area[area] = OkamCloudError(
                    f"Unexpected response ({detail}) from api-{area}.eye4.cn"
                )
                region_errors_by_area[area] = f"api-{area}: {detail}"
                continue
            userid = data.get("userid")
            if userid is not None:
                raw_db_area = data.get("dbArea")
                if raw_db_area is None or raw_db_area == "":
                    db_area_int = area
                elif isinstance(raw_db_area, bool):
                    db_area_int = None
                else:
                    try:
                        db_area_int = int(raw_db_area)
                    except (TypeError, ValueError):
                        db_area_int = None
                if db_area_int is None:
                    detail = "invalid dbArea"
                    _LOGGER.debug(
                        "Eye4 region api-%s.eye4.cn returned unexpected response (%s)",
                        area,
                        detail,
                    )
                    last_error_by_area[area] = OkamCloudError(
                        f"Unexpected response ({detail}) from api-{area}.eye4.cn"
                    )
                    region_errors_by_area[area] = f"api-{area}: {detail}"
                    continue
                hits.add((str(userid), db_area_int))
                continue
            saw_absent = True

    if hits:
        return sorted(hits, key=lambda h: (h[1], h[0]))

    ordered_areas = [a for a in _API_AREAS if a in region_errors_by_area]
    if not saw_absent and ordered_areas:
        region_errors = [region_errors_by_area[a] for a in ordered_areas]
        last_error = last_error_by_area[ordered_areas[-1]]
        raise OkamCloudError(
            f"All Eye4 regions failed ({'; '.join(region_errors)})"
        ) from last_error
    raise OkamCloudUserNotFound("Account not found on any O-KAM / Eye4 region")


def fetch_cloud_cameras(
    account: str,
    account_password: str,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    enrichment_budget: float = _ENRICHMENT_BUDGET_SECONDS,
) -> list[CloudCameraRecord]:
    """One-time login to Eye4 WebViewer API to extract local camera credentials.

    Collects all matching ``(userid, dbArea)`` hits across ``api-1..5.eye4.cn``
    and queries each hit's ``/login/token`` and ``/PC/device/show`` at most once
    in ascending ``dbArea`` order. Records from successful regions are
    aggregated (deduplicated by ``(uid, user_id)``, keeping the lowest
    ``dbArea``); failed hits are ignored whenever at least one region succeeds
    (including a successful region with zero devices). Never retries on 401
    (Eye4 rate-limits repeated failed logins).

    Raises OkamCloudUserNotFound, OkamCloudAuthError, or OkamCloudError.
    """
    hits = _resolve_accounts(account, timeout=timeout)
    pwd_md5 = hashlib.md5(account_password.encode("utf-8")).hexdigest()

    out: list[CloudCameraRecord] = []
    seen_keys: set[tuple[str, str]] = set()
    succeeded = False
    token_auth_error = False
    device_auth_error = False
    region_errors: list[str] = []
    last_error: OkamCloudError | None = None

    for userid, db_area in hits:
        base = f"https://api-{db_area}.eye4.cn"
        qs_token = urllib.parse.urlencode({"userid": userid, "password": pwd_md5, "type": "PC"})
        try:
            status, token_data = _http_json(f"{base}/login/token?{qs_token}", timeout=timeout)
        except OkamCloudError as err:
            _LOGGER.debug("Eye4 region api-%s.eye4.cn token login failed: %s", db_area, err)
            last_error = err
            region_errors.append(f"api-{db_area}: {err}")
            continue
        if status == 401:
            _LOGGER.debug("Eye4 region api-%s.eye4.cn token login rejected (HTTP 401)", db_area)
            token_auth_error = True
            continue
        if status != 200 or not isinstance(token_data, dict) or not token_data.get("token"):
            detail = (
                f"HTTP {status}"
                if status != 200
                else "missing token"
            )
            _LOGGER.debug(
                "Eye4 region api-%s.eye4.cn token login failed (%s)",
                db_area,
                detail,
            )
            last_error = OkamCloudError(f"Login failed with status {status}")
            region_errors.append(f"api-{db_area}: login failed ({detail})")
            continue
        login_token = str(token_data["token"])

        qs_devs = urllib.parse.urlencode({"userid": userid, "pwd": pwd_md5})
        try:
            status, devices = _http_json(f"{base}/PC/device/show?{qs_devs}", timeout=timeout)
        except OkamCloudError as err:
            _LOGGER.debug("Eye4 region api-%s.eye4.cn device list failed: %s", db_area, err)
            last_error = err
            region_errors.append(f"api-{db_area}: {err}")
            continue
        if status == 401:
            _LOGGER.debug("Eye4 region api-%s.eye4.cn device list rejected (HTTP 401)", db_area)
            device_auth_error = True
            continue
        if status != 200 or not isinstance(devices, list):
            detail = f"HTTP {status}" if status != 200 else "non-list JSON body"
            _LOGGER.debug(
                "Eye4 region api-%s.eye4.cn device list failed (%s)",
                db_area,
                detail,
            )
            last_error = OkamCloudError(f"Could not fetch device list (status {status})")
            region_errors.append(f"api-{db_area}: device list failed ({detail})")
            continue

        succeeded = True
        if _LOGGER.isEnabledFor(logging.DEBUG):
            field_names: set[str] = set()
            for item in devices:
                if isinstance(item, dict):
                    field_names.update(str(k) for k in item)
            _LOGGER.debug(
                "Eye4 region api-%s.eye4.cn device record fields: %s",
                db_area,
                sorted(field_names),
            )
        for item in devices:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("uid") or "").strip()
            if not uid:
                continue
            key = (uid, userid)
            if key in seen_keys:
                continue
            password_candidates = _extract_password_candidates(item, userid)
            seen_keys.add(key)
            out.append(
                CloudCameraRecord(
                    uid=uid,
                    nickname=str(item.get("nickname") or uid).strip(),
                    owner_password=password_candidates[0],
                    user_id=userid,
                    login_token=login_token,
                    model=str(item.get("model") or ""),
                    version=str(item.get("version") or ""),
                    password_candidates=password_candidates,
                )
            )

    if succeeded:
        return _enrich_cloud_records(
            out, timeout=timeout, budget=enrichment_budget
        )
    if token_auth_error:
        raise OkamCloudAuthError("Invalid O-KAM account password (or temporary auth lockout)")
    if device_auth_error:
        raise OkamCloudAuthError("Device list rejected credentials")
    raise OkamCloudError(
        f"All Eye4 regions failed ({'; '.join(region_errors)})"
    ) from last_error
