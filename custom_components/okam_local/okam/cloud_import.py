"""One-time O-KAM / Eye4 cloud credential import (keep-app full local control).

Uses the un-signed WebViewer API (`api-{1..5}.eye4.cn`) ONCE during setup to
fetch the camera's local `owner_password`, `user_id`, and `login_token`.
The user's O-KAM account password is NEVER stored; all subsequent camera
control runs 100% locally over P2P UDP while keeping the stock O-KAM app working.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .session import OkamError

_API_AREAS = (1, 2, 3, 4, 5)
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
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise OkamCloudError(f"Could not reach Eye4 cloud service: {err}") from err
    except json.JSONDecodeError as err:
        raise OkamCloudError("Unexpected non-JSON response from Eye4 cloud service") from err


def _resolve_account(account: str, timeout: float = _DEFAULT_TIMEOUT) -> tuple[str, int]:
    """Find (userid, dbArea) across api-1..api-5.eye4.cn."""
    payload = urllib.parse.urlencode({"name": account.strip(), "oemid": _OEM_ID}).encode("utf-8")
    for area in _API_AREAS:
        status, data = _http_json(
            f"https://api-{area}.eye4.cn/user/summary",
            data=payload,
            timeout=timeout,
        )
        if status == 404:
            continue
        if status != 200 or not isinstance(data, dict):
            raise OkamCloudError(f"Unexpected status {status} from api-{area}.eye4.cn")
        userid = data.get("userid")
        db_area = data.get("dbArea", area)
        if userid is not None:
            return str(userid), int(db_area)
    raise OkamCloudUserNotFound("Account not found on any O-KAM / Eye4 region")


def fetch_cloud_cameras(
    account: str,
    account_password: str,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
) -> list[CloudCameraRecord]:
    """One-time login to Eye4 WebViewer API to extract local camera credentials.

    Raises OkamCloudUserNotFound, OkamCloudAuthError, or OkamCloudError.
    Never retries on 401 (Eye4 rate-limits repeated failed logins).
    """
    userid, db_area = _resolve_account(account, timeout=timeout)
    base = f"https://api-{db_area}.eye4.cn"
    pwd_md5 = hashlib.md5(account_password.encode("utf-8")).hexdigest()

    qs_token = urllib.parse.urlencode({"userid": userid, "password": pwd_md5, "type": "PC"})
    status, token_data = _http_json(f"{base}/login/token?{qs_token}", timeout=timeout)
    if status == 401:
        raise OkamCloudAuthError("Invalid O-KAM account password (or temporary auth lockout)")
    if status == 404:
        raise OkamCloudUserNotFound("Account not found on regional host")
    if status != 200 or not isinstance(token_data, dict) or not token_data.get("token"):
        raise OkamCloudError(f"Login failed with status {status}")
    login_token = str(token_data["token"])

    qs_devs = urllib.parse.urlencode({"userid": userid, "pwd": pwd_md5})
    status, devices = _http_json(f"{base}/PC/device/show?{qs_devs}", timeout=timeout)
    if status == 401:
        raise OkamCloudAuthError("Device list rejected credentials")
    if status != 200 or not isinstance(devices, list):
        raise OkamCloudError(f"Could not fetch device list (status {status})")

    out: list[CloudCameraRecord] = []
    for item in devices:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("uid") or "").strip()
        if not uid:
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
    return out
