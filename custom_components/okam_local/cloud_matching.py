"""Match cloud records to local cameras using read-only probes."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from .bulk_setup import (
    DEFAULT_CLASSIFY_CONCURRENCY,
    format_pppp_fingerprint_suffix,
)
from .const import (
    DEFAULT_DEVICE_PASSWORD,
)
from .flow_validation import MAX_NAME_CHARS
from .okam.cipher import DEFAULT_P2P_KEY, normalize_p2p_key
from .okam.cloud_import import (
    CloudCameraRecord,
)
from .okam.commands import (
    OkamClient,
)
from .okam.hlp2p import parse_transport_uid
from .okam.session import (
    Credentials,
    OkamError,
    OkamSession,
    SessionConfig,
    is_ok_result,
)

_LOGGER = logging.getLogger(f"{__package__}.config_flow")


def _is_auth_rejection(err: Exception) -> bool:
    """Return True if an OkamError indicates the camera rejected the request."""
    msg = str(err)
    return bool(re.search(r"\bresult\s*=\s*-\d+", msg))


def _is_transport_unreachable_error(err: Exception) -> bool:
    """Return True only when an error proves the transport handshake failed.

    Mid-session request timeouts (such as 'no response frames received' or
    'no HLP2P response') occur after discovery/session open already succeeded
    and do not prove the transport is unreachable.
    """
    if _is_auth_rejection(err):
        return False
    if isinstance(err, OSError):
        return True
    text = str(err).lower()
    if "camera rejected request" in text:
        return False
    return any(
        marker in text
        for marker in (
            "no discovery response",
            "no hlp2p discovery response",
            "hlp2p session open failed",
            "hlp2p requires a valid transport uid",
            "cannot reach",
        )
    )

class _CloudIdentityConflict(Exception):
    """Raised when an authenticated cloud-record probe contradicts camera identity."""


def _is_eye4_auth_required_error(err: Exception) -> bool:
    """Return True when the camera rejected get_status with result=-2."""
    return bool(re.search(r"\bresult\s*=\s*-2\b", str(err)))


def _read_status_and_webpwd(
    client: OkamClient,
    session: OkamSession,
    fallback_vuid: str,
    *,
    authenticate_creds: Credentials | None = None,
    identity_check: Callable[[dict[str, str]], str] | None = None,
) -> tuple[dict[str, str], str, str] | None:
    """Read get_status (result 0/ok) and best-effort WebPwd from get_params.cgi.

    Strictly read-only: never calls enable_rtsp_onvif or any set_* CGI.
    When ``authenticate_creds`` is supplied (reused unauthenticated probe
    session), defers ``eye4_authentication.cgi`` until ``get_status`` succeeds.
    When ``identity_check`` returns ``"conflict"``, raises
    ``_CloudIdentityConflict`` before sending ``eye4_authentication.cgi`` or
    ``get_params.cgi``.
    """
    status_vars = client.get_status(session).raw
    if not is_ok_result(status_vars):
        return None
    if identity_check is not None and identity_check(status_vars) == "conflict":
        raise _CloudIdentityConflict()
    live_vuid = (
        status_vars.get("realdeviceid")
        or status_vars.get("deviceid")
        or fallback_vuid
    )
    detected_rtsp = ""
    try:
        if (
            authenticate_creds is not None
            and authenticate_creds.login_token
            and authenticate_creds.user_id
        ):
            auth_fn = getattr(session, "authenticate_eye4", None)
            if callable(auth_fn):
                auth_fn(authenticate_creds)
        params_vars = client.request(session, "get_params.cgi", [], expect="result=")
        detected_rtsp = params_vars.get("WebPwd", "").strip()
    except OkamError:
        pass
    return status_vars, live_vuid, detected_rtsp


def _sanitize_cloud_nickname(raw: str, fallback: str = "") -> str:
    """Normalize a cloud camera nickname so it always passes entry validation."""
    for candidate in (raw, fallback, "O-KAM Camera"):
        cleaned = "".join(
            ch if (ord(ch) >= 0x20 and ord(ch) != 0x7F) else " "
            for ch in (candidate or "")
        )
        cleaned = " ".join(cleaned.split())
        if cleaned:
            return cleaned[:MAX_NAME_CHARS].rstrip() or "O-KAM Camera"
    return "O-KAM Camera"


@dataclass
class _StagedCloudCamera:
    """In-memory staged match between an O-KAM cloud record and a LAN host."""

    host: str
    nickname: str
    cloud_uid: str
    owner_password: str = field(repr=False)
    user_id: str
    login_token: str = field(repr=False)
    transport_uid: str = ""
    live_vuid: str = ""
    detected_rtsp_password: str = field(default="", repr=False)
    ppp_fingerprint: str = ""
    p2p_key: str = ""
    live_device_ids: tuple[str, ...] | None = None
    verified_transport: bool = False


def _dedupe_unmatched_cloud_nicknames(
    candidates: list[CloudCameraRecord],
    claimed_uids: set[str] | None = None,
) -> list[str]:
    """Return unmatched cloud nicknames, deduplicated by physical camera UID."""
    claimed = claimed_uids or set()
    seen_uids: set[str] = set()
    out: list[str] = []
    for cam in candidates:
        uid = cam.uid.strip()
        if uid in claimed or uid in seen_uids:
            continue
        seen_uids.add(uid)
        out.append(_sanitize_cloud_nickname(cam.nickname, cam.uid))
    return out


def _uid_matches_transport_uid(cloud_uid: str, transport_uid: str) -> bool:
    """True when cloud_uid matches transport_uid directly or by HLP2P prefix+number."""
    c_uid = (cloud_uid or "").strip()
    t_uid = (transport_uid or "").strip()
    if not c_uid or not t_uid:
        return False
    if c_uid.upper() == t_uid.upper():
        return True
    c_parsed = parse_transport_uid(c_uid)
    t_parsed = parse_transport_uid(t_uid)
    return c_parsed is not None and c_parsed == t_parsed


def _extract_live_device_ids(status_vars: dict[str, str]) -> tuple[str, ...]:
    """Return deduplicated non-empty realdeviceid/deviceid values from get_status."""
    seen: list[str] = []
    for key in ("realdeviceid", "deviceid"):
        val = status_vars.get(key)
        if isinstance(val, str):
            cleaned = val.strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
    return tuple(seen)


def _record_matches_transport_uid(cam: CloudCameraRecord, transport_uid: str) -> bool:
    """True when a cloud record's UID or resolved transport_uid matches transport_uid."""
    return _uid_matches_transport_uid(cam.uid, transport_uid) or (
        bool(cam.transport_uid)
        and _uid_matches_transport_uid(cam.transport_uid, transport_uid)
    )


def _assess_cloud_match_identity(
    cam: CloudCameraRecord,
    transport_uid: str,
    status_vars: dict[str, str],
    all_candidates: Sequence[CloudCameraRecord],
) -> str:
    """Classify identity confidence of an authenticated cloud-record probe.

    Returns:
    - ``"conflict"`` when the camera's transport UID or reported device ID
      contradicts this record (for example, disagrees with the record's own
      resolved transport UID or matches a different account record).
    - ``"verified"`` when the record matches the discovered transport UID or
      a live device ID reported by ``get_status.cgi``.
    - ``"compatible"`` when auth succeeded without conflict, preserving
      differing-ID firmware families (virtual UIDs or legacy PPPP devices
      where ``realdeviceid`` differs from the cloud UID).
    """
    tuid = (transport_uid or "").strip()
    live_ids = _extract_live_device_ids(status_vars)
    cam_uid = cam.uid.strip()

    if tuid:
        if cam.transport_uid and not _uid_matches_transport_uid(cam.transport_uid, tuid):
            return "conflict"
        if (
            parse_transport_uid(cam_uid) is not None
            and parse_transport_uid(tuid) is not None
            and not _uid_matches_transport_uid(cam_uid, tuid)
        ):
            return "conflict"

    matches_self_live = any(_record_matches_transport_uid(cam, lid) for lid in live_ids)
    matches_self_tuid = bool(tuid) and _record_matches_transport_uid(cam, tuid)
    observed = {value.upper() for value in live_ids}
    for other in all_candidates:
        if other.uid.strip() == cam_uid:
            continue
        # Prefix and number discard the suffix. Only a complete identifier
        # can attribute an observation to a competing record.
        competing = {other.uid.strip().upper(), (other.transport_uid or "").strip().upper()}
        if (
            observed & competing
            or (not live_ids and not matches_self_tuid)
            or (
                not live_ids and tuid.upper() not in {
                    cam_uid.upper(), (cam.transport_uid or "").strip().upper()
                }
                and _record_matches_transport_uid(other, tuid)
            )
            or (tuid and tuid.upper() == (other.transport_uid or "").strip().upper())
            or (parse_transport_uid(tuid) is not None and tuid.upper() in competing)
        ):
            return "conflict"

    if matches_self_live or matches_self_tuid:
        return "verified"
    return "compatible"


def _prioritize_cloud_candidates(
    candidates: list[CloudCameraRecord],
    transport_uid: str,
) -> list[CloudCameraRecord]:
    """Order cloud records whose UID matches transport_uid first.

    Prioritizes verified transport-UID correspondence before fallback probes.
    """
    tuid = (transport_uid or "").strip()
    if not tuid:
        return list(candidates)
    direct = [c for c in candidates if _record_matches_transport_uid(c, tuid)]
    others = [c for c in candidates if not _record_matches_transport_uid(c, tuid)]
    return direct + others


def _cloud_candidate_creds(
    host: str,
    cam: CloudCameraRecord,
    transport_uid: str,
    p2p_key: str = "",
    *,
    owner_password: str | None = None,
) -> Credentials:
    """Build per-candidate Credentials for read-only cloud matching."""
    return Credentials(
        host=host,
        owner_password=cam.owner_password if owner_password is None else owner_password,
        user_id=cam.user_id,
        login_token=cam.login_token,
        device_password=DEFAULT_DEVICE_PASSWORD,
        vuid=cam.uid,
        transport_uid=transport_uid,
        p2p_key=normalize_p2p_key(cam.p2p_key or p2p_key),
    )


def _open_cloud_probe_session(
    host: str,
    transport_uid: str = "",
    p2p_key: str = DEFAULT_P2P_KEY,
    *,
    OkamSession,
) -> OkamSession:
    """Open an unauthenticated probe OkamSession (skips eye4_authentication at open)."""
    creds = Credentials(
        host=host,
        owner_password="",
        user_id="",
        login_token="",
        device_password=DEFAULT_DEVICE_PASSWORD,
        vuid="",
        transport_uid=transport_uid,
        p2p_key=normalize_p2p_key(p2p_key),
    )
    session = OkamSession(
        creds,
        SessionConfig(discovery_timeout=2.5, request_timeout=4.0, retries=1),
    )
    return session.__enter__()


def _probe_cloud_candidate_on_session(
    host: str,
    cam: CloudCameraRecord,
    transport_uid: str,
    session: OkamSession,
    candidates: Sequence[CloudCameraRecord] = (),
    *,
    OkamClient,
) -> _StagedCloudCamera | None:
    """Probe one cloud candidate on an already-open unauthenticated session.

    Iterates ``cam.candidate_passwords()`` and sends per-candidate credentials
    via OkamClient._base(); eye4_authentication.cgi and get_params.cgi are
    deferred until get_status returns result 0/ok. Auth rejections (result=-1)
    continue on the same session; result=-2 propagates for dedicated fallback.
    """
    session_key = normalize_p2p_key(getattr(session, "p2p_key", DEFAULT_P2P_KEY))
    for candidate_pwd in cam.candidate_passwords():
        creds = _cloud_candidate_creds(
            host,
            cam,
            transport_uid,
            p2p_key=session_key,
            owner_password=candidate_pwd,
        )
        client = OkamClient(creds)
        try:
            harvested = _read_status_and_webpwd(
                client,
                session,
                cam.uid,
                authenticate_creds=creds,
                identity_check=lambda sv: _assess_cloud_match_identity(
                    cam, transport_uid, sv, candidates
                ),
            )
        except _CloudIdentityConflict:
            return None
        except (OkamError, OSError) as err:
            if _is_eye4_auth_required_error(err):
                raise
            if _is_auth_rejection(err):
                continue
            raise
        if harvested is None:
            continue
        status_vars, live_vuid, detected_rtsp = harvested
        return _StagedCloudCamera(
            host=host,
            nickname=_sanitize_cloud_nickname(cam.nickname, cam.uid),
            cloud_uid=cam.uid.strip(),
            owner_password=candidate_pwd,
            user_id=cam.user_id,
            login_token=cam.login_token,
            transport_uid=transport_uid,
            live_vuid=live_vuid,
            detected_rtsp_password=detected_rtsp,
            p2p_key="" if transport_uid else session_key,
            live_device_ids=_extract_live_device_ids(status_vars),
        )
    return None


def _try_cloud_candidate_readonly_or_raise(
    host: str,
    cam: CloudCameraRecord,
    transport_uid: str,
    p2p_key: str = "",
    candidates: Sequence[CloudCameraRecord] = (),
    *,
    OkamClient,
    OkamSession,
) -> _StagedCloudCamera | None:
    """Authenticate one cloud record on a dedicated session; propagate transport errors."""
    for candidate_pwd in cam.candidate_passwords():
        creds = _cloud_candidate_creds(
            host,
            cam,
            transport_uid,
            p2p_key=p2p_key,
            owner_password=candidate_pwd,
        )
        client = OkamClient(creds)
        try:
            with OkamSession(
                creds,
                SessionConfig(discovery_timeout=2.5, request_timeout=4.0, retries=1),
            ) as session:
                harvested = _read_status_and_webpwd(
                    client,
                    session,
                    cam.uid,
                    identity_check=lambda sv: _assess_cloud_match_identity(
                        cam, transport_uid, sv, candidates
                    ),
                )
                if harvested is None:
                    continue
                status_vars, live_vuid, detected_rtsp = harvested
                session_key = normalize_p2p_key(
                    getattr(session, "p2p_key", creds.p2p_key)
                )
                return _StagedCloudCamera(
                    host=host,
                    nickname=_sanitize_cloud_nickname(cam.nickname, cam.uid),
                    cloud_uid=cam.uid.strip(),
                    owner_password=candidate_pwd,
                    user_id=cam.user_id,
                    login_token=cam.login_token,
                    transport_uid=transport_uid,
                    live_vuid=live_vuid,
                    detected_rtsp_password=detected_rtsp,
                    p2p_key="" if transport_uid else session_key,
                    live_device_ids=_extract_live_device_ids(status_vars),
                )
        except _CloudIdentityConflict:
            return None
        except (OkamError, OSError) as err:
            if _is_auth_rejection(err):
                continue
            raise
    return None


async def _async_match_cloud_cameras(
    hass: Any,
    hosts: list[str],
    hlp2p_uids: dict[str, str],
    candidates: list[CloudCameraRecord],
    *,
    account_records: Sequence[CloudCameraRecord] | None = None,
    max_concurrency: int = DEFAULT_CLASSIFY_CONCURRENCY,
    progress_cb: Callable[[int, int], None] | None = None,
    ppp_fingerprints: dict[str, str] | None = None,
    ppp_keys: dict[str, str] | None = None,
    _open_cloud_probe_session,
    _probe_cloud_candidate_on_session,
    _try_cloud_candidate_readonly_or_raise,
    _safe_probe_hlp2p,
) -> tuple[
    list[_StagedCloudCamera],
    list[str],
    list[tuple[str, str]],
    dict[str, str],
]:
    """Read-only tiered matching of LAN hosts to cloud camera records.

    Tiers:
    1. Direct transport_uid == cloud uid (strip-compared) tried first.
    2. Per-host probe_hlp2p when transport_uid is missing.
    3. Fallback read-only auth probe per remaining host over unclaimed records.

    Efficiency guards for read-only matching:
    - Dynamic claimed pruning: skips records already claimed by concurrent hosts
      before every attempt (with collision-retry rounds retained).
    - Dead-transport skip: caches unreachable (no-response) transports per host;
      auth rejections never mark a transport unreachable.
    - PPPP session reuse: opens at most one unauthenticated OkamSession per
      (host, "") and sends per-candidate credentials via OkamClient._base(),
      deferring eye4_authentication.cgi + get_params.cgi until get_status
      returns result 0/ok (falling back to a dedicated session on result=-2).
      HLP2P keeps per-candidate authenticated sessions.

    Authentication is necessary but identity conflicts veto a match. Never calls enable_rtsp_onvif or set_*.
    Optional `progress_cb(done, total)` is invoked as hosts resolve.
    Returns (matched, unmatched_cloud_nicknames, unmatched_hosts, updated_uids).
    """
    ordered_hosts = sorted(set(hosts))
    total_hosts = len(ordered_hosts)
    resolved_hosts: set[str] = set()

    def _report_progress(host: str | None = None) -> None:
        if progress_cb is None:
            return
        if host is not None:
            resolved_hosts.add(host)
        progress_cb(min(len(resolved_hosts), total_hosts), total_hosts)

    sem = asyncio.Semaphore(max(1, max_concurrency))
    updated_uids = dict(hlp2p_uids)
    tried_pairs: dict[str, set[tuple[str, str, str]]] = {}
    dead_transports: dict[str, set[str]] = {}
    hlp2p_fallback_probed: set[str] = set()
    matched_by_host: dict[str, _StagedCloudCamera] = {}
    claimed_uids: set[str] = set()

    account = account_records if account_records is not None else candidates

    def _staged_identity_status(
        cam: CloudCameraRecord, tuid: str, hit: _StagedCloudCamera
    ) -> str:
        ids = hit.live_device_ids
        if ids is None:
            ids = (hit.live_vuid,) if hit.live_vuid else ()
        status_vars: dict[str, str] = {}
        if ids:
            status_vars["realdeviceid"] = ids[0]
            if len(ids) > 1:
                status_vars["deviceid"] = ids[1]
        hit.verified_transport = bool(tuid) and _record_matches_transport_uid(cam, tuid)
        return _assess_cloud_match_identity(cam, tuid, status_vars, account)

    async def _try_hlp2p_candidates(
        host: str, tuid: str, pool: list[CloudCameraRecord]
    ) -> _StagedCloudCamera | None:
        dead = dead_transports.setdefault(host, set())
        if tuid in dead:
            return None
        tried = tried_pairs.setdefault(host, set())
        for cam in pool:
            cuid = cam.uid.strip()
            key = (cuid, cam.user_id, tuid)
            if tuid in dead:
                break
            if cuid in claimed_uids or key in tried:
                continue
            try:
                hit = await hass.async_add_executor_job(
                    _try_cloud_candidate_readonly_or_raise, host, cam, tuid, "", account
                )
            except (OkamError, OSError) as err:
                if _is_transport_unreachable_error(err):
                    dead.add(tuid)
                    break
                tried.add(key)
                continue
            if hit is not None:
                if _staged_identity_status(cam, tuid, hit) == "conflict":
                    tried.add(key)
                    continue
                if hit.cloud_uid in claimed_uids:
                    tried.add(key)
                    continue
                return hit
            tried.add(key)
        return None

    async def _try_pppp_candidates(
        host: str, pool: list[CloudCameraRecord]
    ) -> _StagedCloudCamera | None:
        dead = dead_transports.setdefault(host, set())
        if "" in dead:
            return None
        tried = tried_pairs.setdefault(host, set())
        host_p2p_key = (ppp_keys or {}).get(host, "")
        initial_p2p_key = host_p2p_key or next(
            (c.p2p_key for c in pool if c.p2p_key), ""
        )
        session: OkamSession | None = None
        use_dedicated = False

        async def _close_session() -> None:
            nonlocal session
            if session is not None:
                closing = session
                session = None
                try:
                    await hass.async_add_executor_job(
                        closing.__exit__, None, None, None
                    )
                except Exception:  # noqa: BLE001 - best-effort socket close
                    pass

        try:
            for cam in pool:
                cuid = cam.uid.strip()
                key = (cuid, cam.user_id, "")
                if "" in dead:
                    break
                if cuid in claimed_uids or key in tried:
                    continue
                if use_dedicated:
                    try:
                        hit = await hass.async_add_executor_job(
                            _try_cloud_candidate_readonly_or_raise,
                            host, cam, "", host_p2p_key, account,
                        )
                    except (OkamError, OSError) as err:
                        if _is_transport_unreachable_error(err):
                            dead.add("")
                            break
                        tried.add(key)
                        continue
                else:
                    if session is None:
                        try:
                            if initial_p2p_key and initial_p2p_key != DEFAULT_P2P_KEY:
                                session = await hass.async_add_executor_job(
                                    _open_cloud_probe_session,
                                    host,
                                    "",
                                    initial_p2p_key,
                                )
                            else:
                                session = await hass.async_add_executor_job(
                                    _open_cloud_probe_session, host, ""
                                )
                        except (OkamError, OSError) as err:
                            if _is_transport_unreachable_error(err):
                                dead.add("")
                                break
                            tried.add(key)
                            continue
                    # Re-check claimed_uids after the session-open await.
                    if cuid in claimed_uids:
                        continue
                    try:
                        hit = await hass.async_add_executor_job(
                            _probe_cloud_candidate_on_session, host, cam, "", session, account
                        )
                    except (OkamError, OSError) as err:
                        if _is_eye4_auth_required_error(err):
                            # Close unauthenticated session first so we never hold
                            # two simultaneous P2P slots on the same camera, and
                            # keep using dedicated authenticated sessions for this host.
                            await _close_session()
                            use_dedicated = True
                            try:
                                hit = await hass.async_add_executor_job(
                                    _try_cloud_candidate_readonly_or_raise,
                                    host, cam, "", host_p2p_key, account,
                                )
                            except (OkamError, OSError) as fallback_err:
                                if _is_transport_unreachable_error(fallback_err):
                                    dead.add("")
                                    break
                                tried.add(key)
                                continue
                        elif _is_auth_rejection(err):
                            tried.add(key)
                            continue
                        elif _is_transport_unreachable_error(err):
                            await _close_session()
                            dead.add("")
                            break
                        else:
                            # Mid-session drop/timeout (e.g. camera closed the reused
                            # session after failed auth attempts or UDP packet loss):
                            # reopen once and retry this candidate before giving up.
                            await _close_session()
                            try:
                                if initial_p2p_key and initial_p2p_key != DEFAULT_P2P_KEY:
                                    session = await hass.async_add_executor_job(
                                        _open_cloud_probe_session,
                                        host,
                                        "",
                                        initial_p2p_key,
                                    )
                                else:
                                    session = await hass.async_add_executor_job(
                                        _open_cloud_probe_session, host, ""
                                    )
                            except (OkamError, OSError) as reopen_err:
                                if _is_transport_unreachable_error(reopen_err):
                                    dead.add("")
                                    break
                                tried.add(key)
                                continue
                            if cuid in claimed_uids:
                                continue
                            try:
                                hit = await hass.async_add_executor_job(
                                    _probe_cloud_candidate_on_session,
                                    host,
                                    cam,
                                    "",
                                    session,
                                    account,
                                )
                            except (OkamError, OSError) as retry_err:
                                if _is_eye4_auth_required_error(retry_err):
                                    await _close_session()
                                    use_dedicated = True
                                    try:
                                        hit = await hass.async_add_executor_job(
                                            _try_cloud_candidate_readonly_or_raise,
                                            host, cam, "", host_p2p_key, account,
                                        )
                                    except (OkamError, OSError) as fb_err:
                                        if _is_transport_unreachable_error(fb_err):
                                            dead.add("")
                                            break
                                        tried.add(key)
                                        continue
                                else:
                                    if not _is_auth_rejection(retry_err):
                                        await _close_session()
                                    if _is_transport_unreachable_error(retry_err):
                                        dead.add("")
                                        break
                                    tried.add(key)
                                    continue
                if hit is not None:
                    if _staged_identity_status(cam, "", hit) == "conflict":
                        await _close_session()
                        tried.add(key)
                        continue
                    if hit.cloud_uid in claimed_uids:
                        # authenticate_eye4 may have bound this reused session to
                        # the colliding candidate; reset before trying more records.
                        await _close_session()
                        tried.add(key)
                        continue
                    return hit
                tried.add(key)
            return None
        finally:
            await _close_session()

    async def _pass1(host: str) -> tuple[str, str, _StagedCloudCamera | None]:
        tuid = (updated_uids.get(host) or "").strip()
        host_p2p_key = (ppp_keys or {}).get(host, "")
        async with sem:
            try:
                if not tuid and not host_p2p_key:
                    tuid = await hass.async_add_executor_job(_safe_probe_hlp2p, host, 1.5)
                if tuid:
                    direct = [
                        c for c in candidates if _record_matches_transport_uid(c, tuid)
                    ]
                    hit = await _try_hlp2p_candidates(host, tuid, direct)
                    if hit is not None:
                        if hit.cloud_uid not in claimed_uids:
                            claimed_uids.add(hit.cloud_uid)
                            matched_by_host[host] = hit
                            _report_progress(host)
                            return host, tuid, hit
                        return host, tuid, hit
            except Exception as err:  # noqa: BLE001 - isolate crashing host
                _LOGGER.debug("Cloud pass-1 match failed for %s: %s", host, err)
                return host, tuid, None
        return host, tuid, None

    remaining_hosts: list[str] = []

    if progress_cb is not None:
        progress_cb(0, total_hosts)

    if ordered_hosts and candidates:
        p1_results = await asyncio.gather(*(_pass1(h) for h in ordered_hosts))
        for host, tuid, hit in p1_results:
            if tuid:
                updated_uids[host] = tuid
            if host in matched_by_host:
                continue
            if hit is not None and hit.cloud_uid not in claimed_uids:
                claimed_uids.add(hit.cloud_uid)
                matched_by_host[host] = hit
            else:
                remaining_hosts.append(host)

        unclaimed = [c for c in candidates if c.uid.strip() not in claimed_uids]
        while remaining_hosts and unclaimed:
            round_unclaimed = list(unclaimed)

            async def _pass2(
                host: str, pool: list[CloudCameraRecord] = round_unclaimed
            ) -> tuple[str, _StagedCloudCamera | None]:
                tuid = (updated_uids.get(host) or "").strip()
                ordered = _prioritize_cloud_candidates(pool, tuid)
                async with sem:
                    try:
                        if tuid:
                            hit = await _try_hlp2p_candidates(host, tuid, ordered)
                            if hit is not None:
                                if hit.cloud_uid not in claimed_uids:
                                    claimed_uids.add(hit.cloud_uid)
                                    matched_by_host[host] = hit
                                _report_progress(host)
                                return host, hit
                        hit = await _try_pppp_candidates(host, ordered)
                        if hit is not None:
                            if hit.cloud_uid not in claimed_uids:
                                claimed_uids.add(hit.cloud_uid)
                                matched_by_host[host] = hit
                            _report_progress(host)
                            return host, hit
                        # If pass 1 skipped HLP2P because ppp_keys had a latched
                        # key (e.g., stale key after DHCP IP reuse), fall back to
                        # unicast HLP2P once after PPPP fails.
                        if (
                            not tuid
                            and (ppp_keys or {}).get(host)
                            and host not in hlp2p_fallback_probed
                        ):
                            hlp2p_fallback_probed.add(host)
                            fb_tuid = await hass.async_add_executor_job(
                                _safe_probe_hlp2p, host, 1.5
                            )
                            if fb_tuid:
                                updated_uids[host] = fb_tuid
                                fb_ordered = _prioritize_cloud_candidates(
                                    pool, fb_tuid
                                )
                                hit = await _try_hlp2p_candidates(
                                    host, fb_tuid, fb_ordered
                                )
                                if hit is not None:
                                    if hit.cloud_uid not in claimed_uids:
                                        claimed_uids.add(hit.cloud_uid)
                                        matched_by_host[host] = hit
                                    _report_progress(host)
                                    return host, hit
                    except Exception as err:  # noqa: BLE001 - isolate crashing host
                        _LOGGER.debug("Cloud pass-2 match failed for %s: %s", host, err)
                        _report_progress(host)
                        return host, None
                _report_progress(host)
                return host, None

            p2_results = await asyncio.gather(*(_pass2(h) for h in remaining_hosts))
            claimed_any = False
            collided_hosts: list[str] = []
            for host, hit in p2_results:
                if host in matched_by_host:
                    claimed_any = True
                    continue
                if hit is None:
                    continue
                if hit.cloud_uid not in claimed_uids:
                    claimed_uids.add(hit.cloud_uid)
                    matched_by_host[host] = hit
                    claimed_any = True
                else:
                    collided_hosts.append(host)
            if not claimed_any or not collided_hosts:
                break
            remaining_hosts = collided_hosts
            unclaimed = [c for c in candidates if c.uid.strip() not in claimed_uids]

    if progress_cb is not None:
        progress_cb(total_hosts, total_hosts)

    matched = [matched_by_host[h] for h in ordered_hosts if h in matched_by_host]
    raw_fps = ppp_fingerprints or {}
    unmatched_hosts: list[tuple[str, str]] = []
    for h in ordered_hosts:
        if h not in matched_by_host:
            raw_tuid = (updated_uids.get(h) or "").strip()
            if raw_tuid:
                suffix = raw_tuid[-6:] if len(raw_tuid) > 6 else raw_tuid
            else:
                fp_tag = format_pppp_fingerprint_suffix(raw_fps.get(h) or "")
                suffix = f"ppp:{fp_tag}" if fp_tag else ""
            unmatched_hosts.append((h, suffix))
    unmatched_cloud = _dedupe_unmatched_cloud_nicknames(candidates, claimed_uids)
    return matched, unmatched_cloud, unmatched_hosts, updated_uids
