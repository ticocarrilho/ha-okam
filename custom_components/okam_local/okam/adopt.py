"""Camera adoption: take ownership of a camera without the stock app or cloud.

Live-verified recipe (docs/protocol/):

1. Discover the unbound camera (UDP 32108 add-mode beacon).
2. Authenticate with factory defaults (`loginpas=888888`, `pwd=888888`).
3. `set_ipc_binding_info.cgi` - bind a locally generated account (any authkey
   works; the camera stores it and validates subsequent eye4_authentication
   calls against it).
4. `set_users.cgi` - set the new random owner password.
5. The camera is now owned locally. The vendor cloud is never contacted.

Stage the new credentials privately before mutation. The caller must also
save the verified result in the camera entry.
"""

from __future__ import annotations

import base64
import json
import secrets
from dataclasses import dataclass, replace
from pathlib import Path

from . import recovery
from .cipher import DEFAULT_P2P_KEY
from .commands import OkamClient
from .hlp2p import probe_hlp2p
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


class _IdentityMismatch(OkamError):
    """A different camera must never receive a recovery write."""


@dataclass(frozen=True)
class AdoptionIdentity:
    host: str
    transport_uid: str = ""
    fingerprint: str = ""
    device_ids: tuple[str, ...] = ()
    manual: bool = False

    def confirm(self, host, session, status):
        live = {str(status.get(k) or "").strip() for k in ("realdeviceid", "deviceid")}
        live.discard("")
        peer = getattr(session, "peer", None)
        if (
            (isinstance(peer, tuple) and peer[0] != host and host.replace(".", "").isdigit())
            or host != self.host or not is_ok_result(status)
            or not (self.manual or self.device_ids or self.transport_uid or self.fingerprint)
            or (self.device_ids and set(self.device_ids) != live)
            or (self.fingerprint and self.fingerprint != getattr(session, "ppp_fingerprint", ""))
            or (self.transport_uid and probe_hlp2p(host) != self.transport_uid)
        ):
            raise _IdentityMismatch("Camera identity changed or unavailable. Retry by manual IP.")


def adopt(
    host: str,
    user_id: str,
    name: str,
    area: str = "3",
    rtsp_password: str = "888888",
    config: SessionConfig | None = None,
    transport_uid: str = "",
    p2p_key: str = DEFAULT_P2P_KEY,
    expected: AdoptionIdentity | None = None,
    pending_path: Path | None = None,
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

    identity = expected or AdoptionIdentity(host, transport_uid)
    if identity.host != host or identity.transport_uid != transport_uid:
        raise OkamError("Selection does not match adoption target")
    with OkamSession(factory, config) as session:
        status = factory_client.request(
            session, "get_status.cgi", [], expect="deviceid" if identity.device_ids else "result="
        )
        identity.confirm(host, session, status)
        ids = tuple(dict.fromkeys(
            v.strip() for k in ("realdeviceid", "deviceid") if (v := status.get(k, "")).strip()
        ))
        fp = getattr(session, "ppp_fingerprint", "")
        identity = replace(
            identity, device_ids=ids,
            fingerprint=identity.fingerprint or (fp if isinstance(fp, str) and not transport_uid else ""),
        )
        key = getattr(session, "p2p_key", p2p_key)
        creds = Credentials(
            host, new_password, user_id, login_token=new_authkey,
            transport_uid=transport_uid, vuid=ids[0] if ids else "",
            p2p_key=key if isinstance(key, str) else p2p_key,
        )
        recovery.stage(
            pending_path, identity, creds, name, rtsp_password,
            previous_password=factory.owner_password,
        )
        try:
            factory_client.request(
                session, "set_ipc_binding_info.cgi", [("binding_body", binding_body)]
            )
        except (OkamError, OSError):
            # A lost bind reply is ambiguous. Reconnect with the newly minted
            # token and original password before proceeding, never replay bind.
            acknowledged = _finish_rotation(creds, identity, factory.owner_password, config)
        else:
            acknowledged = _rotate(factory_client, session, creds)

    # After a lost password reply only a verified new login is a success.
    # An acknowledged rotation still needs saving if the later unlock fails.
    try:
        return verify_adoption(creds, identity, rtsp_password, config, unlock=True)
    except (OkamError, OSError):
        if not acknowledged:
            raise recovery.RecoveryError("Password change unconfirmed. Retry by manual IP.") from None
        return AdoptionResult(creds, rtsp_unlocked=False)


def _rotate(client, session, creds):
    params = [
        ("pwd_change_realtime", "1"), ("user3", "admin"),
        ("pwd3", creds.owner_password), ("app_id", creds.user_id),
    ]
    try:
        return is_ok_result(client.request(session, "set_users.cgi", params))
    except (OkamError, OSError):
        return False


def _finish_rotation(creds, identity, previous_password, config):
    """Resume a binding with its staged token and original owner password."""
    bound = replace(creds, owner_password=previous_password)
    with _owner_session(bound, identity, config) as session:
        client = OkamClient(bound)
        identity.confirm(creds.host, session, client.get_status(session).raw)
        return _rotate(client, session, creds)


def _camera_still_factory(identity, config):
    """True when the camera still answers factory credentials (never bound).

    A bind that died before reaching the camera leaves it unbound, so the
    staged record can never authenticate with its freshly minted token. The
    factory probe is read-only (status only) and identity-checked, so it is
    safe to try before concluding recovery is impossible.
    """
    factory = factory_credentials(identity.host, identity.transport_uid)
    try:
        with _owner_session(factory, identity, config) as session:
            client = OkamClient(factory)
            status = client.get_status(session).raw
            identity.confirm(identity.host, session, status)
    except (OkamError, OSError):
        return False
    return True


def recover_adoption(creds, identity, record, config=None):
    """Prefer a read-only login. Never repeat binding or mint new credentials."""
    if not (identity.device_ids or identity.transport_uid or identity.fingerprint):
        raise _IdentityMismatch("Missing recovery identity")
    rtsp_password = record["rtsp_password"]
    try:
        return verify_adoption(creds, identity, rtsp_password, config)
    except _IdentityMismatch:
        raise
    except (OkamError, OSError):
        # Older records were staged exclusively from factory credentials.
        previous = record.get("previous_password") or factory_credentials(creds.host).owner_password
        try:
            _finish_rotation(creds, identity, previous, config)
        except (OkamError, OSError):
            if _camera_still_factory(identity, config):
                raise recovery.RecoveryError(
                    "Camera is still in factory state; the staged record was "
                    "never used. Discard it and set up the camera again."
                ) from None
            raise
    # A write reply can be lost. Require a fresh login even after an ACK.
    return verify_adoption(creds, identity, rtsp_password, config, unlock=True)


def _owner_session(creds, identity, config):
    """Check transport identity before sending the new login token."""
    if creds.host != identity.host or creds.transport_uid != identity.transport_uid:
        raise _IdentityMismatch("Recovery identity mismatch")
    if identity.transport_uid and probe_hlp2p(creds.host) != identity.transport_uid:
        raise _IdentityMismatch("Camera identity changed before authentication")
    if identity.fingerprint:
        config = replace(config or SessionConfig(), expected_fingerprint=identity.fingerprint)
    return OkamSession(creds, config)


def verify_adoption(creds, identity, rtsp_password, config=None, *, unlock=False):
    """Confirm the new login and device identity before optional setup writes."""
    with _owner_session(creds, identity, config) as session:
        client = OkamClient(creds)
        status = client.get_status(session).raw
        if not is_ok_result(status):
            raise OkamError("Owner login unconfirmed")
        identity.confirm(creds.host, session, status)
        creds.vuid = (status.get("realdeviceid", "") or status.get("deviceid", "")).strip()
        if unlock:
            try:
                client.enable_rtsp_onvif(session, rtsp_password=rtsp_password)
            except (OkamError, OSError):
                unlock = False
        return AdoptionResult(creds, rtsp_unlocked=unlock)
