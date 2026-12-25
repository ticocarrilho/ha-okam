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
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .session import OkamError

_API_AREAS = (1, 2, 3, 4, 5)
_LOGGER = logging.getLogger(__name__)
_CLIENT_VERSION = "10.0.1"
_OEM_ID = "VSTC"
_APP_CRYPTO_SALT = "_+Vstarcam++20200715"
_DEFAULT_TIMEOUT = 10.0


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


def _http_json(
    url: str,
    *,
    data: bytes | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> tuple[int, object]:
    headers = {"client_version": _CLIENT_VERSION}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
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
            double_check = str(item.get("doubleCheck") or userid)
            security = str(item.get("security") or "").strip()
            fallback_pwd = str(item.get("password") or "").strip()
            owner_pwd = ""
            if security:
                try:
                    owner_pwd = derive_owner_password(security, double_check)
                except (ValueError, UnicodeDecodeError):
                    owner_pwd = fallback_pwd
            else:
                owner_pwd = fallback_pwd
            if not owner_pwd:
                continue
            seen_keys.add(key)
            out.append(
                CloudCameraRecord(
                    uid=uid,
                    nickname=str(item.get("nickname") or uid).strip(),
                    owner_password=owner_pwd,
                    user_id=userid,
                    login_token=login_token,
                    model=str(item.get("model") or ""),
                    version=str(item.get("version") or ""),
                )
            )

    if succeeded:
        return out
    if token_auth_error:
        raise OkamCloudAuthError("Invalid O-KAM account password (or temporary auth lockout)")
    if device_auth_error:
        raise OkamCloudAuthError("Device list rejected credentials")
    raise OkamCloudError(
        f"All Eye4 regions failed ({'; '.join(region_errors)})"
    ) from last_error
