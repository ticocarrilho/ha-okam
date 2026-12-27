"""Camera adoption: take ownership of a camera without the stock app or cloud.

Live-verified recipe (docs/protocol/):

1. Discover the unbound camera (UDP 32108 add-mode beacon).
2. Authenticate with factory defaults (`loginpas=888888`, `pwd=888888`).
3. `set_users.cgi` - mint a new random owner password.
4. `set_ipc_binding_info.cgi` - bind a locally generated account (any authkey
   works; the camera stores it and validates subsequent eye4_authentication
   calls against it).
5. The camera is now owned locally. The vendor cloud is never contacted.

The returned Credentials are the ONLY copy of the new secrets - the caller
must persist them (HA stores them encrypted in its entry data).
"""

from __future__ import annotations

import base64
import json
import secrets
from dataclasses import dataclass

from .cipher import DEFAULT_P2P_KEY
from .commands import OkamClient
from .session import Credentials, OkamError, OkamSession, SessionConfig, is_ok_result


def _random_authkey() -> str:
    return base64.b64encode(secrets.token_bytes(64)).decode()


def _random_owner_password() -> str:
    return secrets.token_hex(7)


@dataclass
class AdoptionResult:
    credentials: Credentials
    """New credentials for the adopted camera. Persist these."""
    rtsp_unlocked: bool = True
    """Whether RTSP/ONVIF unlock succeeded during adoption."""


def factory_credentials(
    host: str,
    user_id: str = "0",
    transport_uid: str = "",
    p2p_key: str = DEFAULT_P2P_KEY,
) -> Credentials:
    """Credentials of an unbound (factory) camera."""
    return Credentials(
        host=host,
        owner_password="888888",
        user_id=user_id,
        login_token="",
        device_password="888888",
        transport_uid=transport_uid,
        p2p_key=p2p_key,
    )


def adopt(
    host: str,
    user_id: str,
    name: str,
    area: str = "3",
    rtsp_password: str = "888888",
    config: SessionConfig | None = None,
    transport_uid: str = "",
    p2p_key: str = DEFAULT_P2P_KEY,
) -> AdoptionResult:
    """Adopt an unbound camera. `user_id` may be any locally-unique numeric id."""
    new_password = _random_owner_password()
    new_authkey = _random_authkey()
    binding_body = json.dumps(
        {
            "authkey": new_authkey,
            # Required key in CgiSetIpcBindingInfo (0x43dce4), value unvalidated (0x4ffaac).
            "security": "0" * 32,
            "A": area,
            "D": "0",
            "U": user_id,
            "name": name,
        },
        separators=(",", ":"),
    )
    factory = factory_credentials(
        host, user_id, transport_uid=transport_uid, p2p_key=p2p_key
    )
    factory_client = OkamClient(factory)

    with OkamSession(factory, config) as session:
        # Bind first while factory password (888888) is still active, then rotate
        # owner password (both calls require the standard CGI auth params).
        factory_client.request(
            session,
            "set_ipc_binding_info.cgi",
            [("binding_body", binding_body)],
        )
        factory_client.request(
            session,
            "set_users.cgi",
            [
                ("pwd_change_realtime", "1"),
                ("user3", "admin"),
                ("pwd3", new_password),
                ("app_id", user_id),
            ],
        )

    creds = Credentials(
        host=host,
        owner_password=new_password,
        user_id=user_id,
        login_token=new_authkey,
        device_password="888888",
        transport_uid=transport_uid,
        p2p_key=getattr(session, "p2p_key", p2p_key),
    )
    # Verify with the new credentials, harvest vuid, and unlock RTSP + ONVIF.
    # Credentials are already rotated on the camera above, so if post-rotation
    # verification or RTSP/ONVIF unlock hits a transient blip we still return
    # the new credentials (with rtsp_unlocked=False, and empty vuid if
    # get_status failed) instead of discarding them and locking the user out.
    rtsp_unlocked = False
    try:
        with OkamSession(creds, config) as session:
            client = OkamClient(creds)
            vars_ = client.get_status(session).raw
            if is_ok_result(vars_):
                creds.vuid = vars_.get("realdeviceid", "") or vars_.get("deviceid", "")
                # unlock local RTSP (10554/10555) and ONVIF (10080) without rebooting
                client.enable_rtsp_onvif(session, rtsp_password=rtsp_password)
                rtsp_unlocked = True
    except (OkamError, OSError):
        rtsp_unlocked = False
    return AdoptionResult(credentials=creds, rtsp_unlocked=rtsp_unlocked)
