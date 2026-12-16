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


def _soap_post(
    host: str,
    path: str,
    body_xml: str,
    username: str,
    password: str,
    port: int = ONVIF_PORT,
    timeout: float = 4.0,
) -> tuple[int, str]:
    envelope = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
        f"{_wsse_header(username, password)}"
        f"<s:Body>{body_xml}</s:Body>"
        "</s:Envelope>"
    ).encode("utf-8")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(
            "POST",
            path,
            body=envelope,
            headers={"Content-Type": "application/soap+xml; charset=utf-8"},
        )
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8", "replace")
    finally:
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

    def get_profile_token(self) -> str:
        if self._profile_token:
            return self._profile_token
        status, text = _soap_post(
            self.host,
            _MEDIA_PATH,
            '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>',
            self.username,
            self.password,
            self.port,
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

    def move(self, direction: str, speed: float = 0.5) -> bool:
        vectors = {
            "up": (0.0, speed),
            "down": (0.0, -speed),
            "left": (-speed, 0.0),
            "right": (speed, 0.0),
        }
        if direction not in vectors:
            raise ValueError(f"invalid direction: {direction}")
        x, y = vectors[direction]
        token = escape(self.get_profile_token())
        body = (
            '<ContinuousMove xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{token}</ProfileToken>"
            "<Velocity>"
            f'<PanTilt x="{x:.2f}" y="{y:.2f}" xmlns="http://www.onvif.org/ver10/schema"/>'
            "</Velocity>"
            "</ContinuousMove>"
        )
        status, _ = _soap_post(
            self.host, _PTZ_PATH, body, self.username, self.password, self.port
        )
        return status == 200

    def stop(self) -> bool:
        token = escape(self.get_profile_token())
        body = (
            '<Stop xmlns="http://www.onvif.org/ver20/ptz/wsdl">'
            f"<ProfileToken>{token}</ProfileToken>"
            "<PanTilt>true</PanTilt><Zoom>true</Zoom>"
            "</Stop>"
        )
        status, _ = _soap_post(
            self.host, _PTZ_PATH, body, self.username, self.password, self.port
        )
        return status == 200
