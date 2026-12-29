"""Minimal pure-Python ONVIF PTZ client (TCP 10080, WS-UsernameToken Digest).

Used in Keep-App coexistence mode (ExUser 254) where P2P PTZ CGIs are blocked
by the firmware but local ONVIF ContinuousMove/Stop on port 10080 works using
the app's Plaintext password (ExPwd).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import http.client
import os
import re
import socket
import threading
import time
from collections.abc import Callable
from xml.sax.saxutils import escape

ONVIF_PORT = 10080
_PTZ_PATH = "/onvif/ptz_service"
_MEDIA_PATH = "/onvif/media_service"


def _wsse_header(username: str, password: str) -> str:
    nonce_raw = os.urandom(16)
    nonce_b64 = base64.b64encode(nonce_raw).decode("ascii")
    created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest_raw = hashlib.sha1(
        nonce_raw + created.encode("ascii") + password.encode("utf-8")
    ).digest()
    digest_b64 = base64.b64encode(digest_raw).decode("ascii")
    return (
        "<s:Header>"
        '<Security s:mustUnderstand="1" '
        'xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        "<UsernameToken>"
        f"<Username>{escape(username)}</Username>"
        '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
        f"{digest_b64}</Password>"
        '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
        f"{nonce_b64}</Nonce>"
        '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
        f"{created}</Created>"
        "</UsernameToken></Security></s:Header>"
    )


def _remaining(deadline: float, label: str = "ONVIF request") -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(f"{label} deadline expired")
    return remaining


def _soap_post(
    host: str,
    path: str,
    body_xml: str,
    username: str,
    password: str,
    port: int = ONVIF_PORT,
    timeout: float = 4.0,
    *,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[int, str]:
    if timeout <= 0:
        raise TimeoutError("ONVIF request deadline expired")
    deadline = time.monotonic() + timeout
    envelope = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
        f"{_wsse_header(username, password)}"
        f"<s:Body>{body_xml}</s:Body>"
        "</s:Envelope>"
    ).encode("utf-8")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    timed_out = threading.Event()

    def interrupt() -> None:
        timed_out.set()
        sock = getattr(conn, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # Start one outer watchdog before connect so connect + request + response
    # share a single budget even if data trickles in. Native getaddrinfo may
    # still outlive the Python timeout on unresponsive resolvers.
    watchdog = threading.Timer(timeout, interrupt)
    watchdog.daemon = True
    watchdog.start()
    try:
        conn.connect()
        remaining = _remaining(deadline)
        if timed_out.is_set():
            raise TimeoutError("ONVIF request deadline expired")
        sock = getattr(conn, "sock", None)
        if sock is not None:
            sock.settimeout(remaining)
        if check_cancelled is not None:
            check_cancelled()
        conn.request(
            "POST",
            path,
            body=envelope,
            headers={"Content-Type": "application/soap+xml; charset=utf-8"},
        )
        remaining = _remaining(deadline, "ONVIF response")
        if sock is not None:
            sock.settimeout(remaining)
        with conn.getresponse() as resp:
            remaining = _remaining(deadline, "ONVIF response")
            if sock is not None:
                sock.settimeout(remaining)
            raw = resp.read(1024 * 1024)
            if timed_out.is_set():
                raise TimeoutError("ONVIF response deadline expired")
            return resp.status, raw.decode("utf-8", "replace")
    except http.client.HTTPException as err:
        if timed_out.is_set():
            raise TimeoutError("ONVIF response deadline expired") from err
        raise OSError("ONVIF response interrupted") from err
    finally:
        watchdog.cancel()
        conn.close()


class OnvifPtzClient:
    """Zero-dependency ONVIF PTZ ContinuousMove / Stop client for O-KAM cameras."""

    def __init__(
        self,
        host: str,
        password: str,
        username: str = "admin",
        port: int = ONVIF_PORT,
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.port = port
        self._profile_token: str | None = None

    def get_profile_token(self, timeout: float = 4.0) -> str:
        if self._profile_token:
            return self._profile_token
        status, text = _soap_post(
            self.host,
            _MEDIA_PATH,
            '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>',
            self.username,
            self.password,
            self.port,
            timeout=timeout,
        )
        if status in (401, 403):
            raise RuntimeError(f"ONVIF authentication failed (HTTP {status})")
        if status == 200:
            match = re.search(r'Profiles[^>]+token="([^"]+)"', text)
            if match:
                self._profile_token = match.group(1)
                return self._profile_token
        self._profile_token = "Profile_0"
        return self._profile_token

    def move(
        self, direction: str, speed: float = 0.5, timeout: float = 4.0,
        *, check_cancelled: Callable[[], None] | None = None,
    ) -> bool:
        vectors = {
            "up": (0.0, speed),
            "down": (0.0, -speed),
            "left": (-speed, 0.0),
            "right": (speed, 0.0),
        }
        if direction not in vectors:
            raise ValueError(f"invalid direction: {direction}")
        deadline = time.monotonic() + timeout
        x, y = vectors[direction]
        token = escape(self.get_profile_token(timeout=_remaining(deadline)))
        body = (
            '<ContinuousMove xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{token}</ProfileToken>"
            "<Velocity>"
            f'<PanTilt x="{x:.2f}" y="{y:.2f}" xmlns="http://www.onvif.org/ver10/schema"/>'
            "</Velocity>"
            "</ContinuousMove>"
        )
        if check_cancelled is not None:
            check_cancelled()
        status, _ = _soap_post(
            self.host,
            _PTZ_PATH,
            body,
            self.username,
            self.password,
            self.port,
            timeout=_remaining(deadline),
            check_cancelled=check_cancelled,
        )
        return status == 200

    def stop(self, timeout: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout
        token = escape(self.get_profile_token(timeout=_remaining(deadline)))
        body = (
            '<Stop xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{token}</ProfileToken>"
            "<PanTilt>true</PanTilt><Zoom>true</Zoom>"
            "</Stop>"
        )
        status, _ = _soap_post(
            self.host,
            _PTZ_PATH,
            body,
            self.username,
            self.password,
            self.port,
            timeout=_remaining(deadline),
        )
        return status == 200
