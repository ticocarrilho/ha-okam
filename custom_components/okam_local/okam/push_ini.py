"""Guarded `/tmp/push.ini` builder and telnet cycle helpers (stdlib only).

Encodes firmware constraints verified on ZH161.8.53.31 and statically matched
on 10.201.120.54:
  - `/tmp/push.ini` is read via `fgets(buf, 0x100)` with an unconditional
    last-byte chop (`buf[len - 1] = '\\0'`). Content MUST be exact ASCII
    `http://...` + single LF (`\\n`, NO CRLF).
  - Post-chop URL length MUST be in `11..127` (raw bytes `12..128`).
  - Both firmwares pass zero `CURLOPT_SSL_*` options, so `https://` URLs
    cannot work and are rejected.
  - In-cycle telnet readback can return truncated/empty bytes even when the
    write succeeded; always confirm with a fresh telnet cycle before failing.
  - Always disable telnet (`cmd=2101 command=2`) in `finally:` with retries
    and verify TCP port 23 is refused afterward.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import secrets
import shlex
import socket
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .commands import OkamClient
from .session import OkamError, OkamSession

_LOGGER = logging.getLogger(__name__)

PUSH_INI_PATH = "/tmp/push.ini"
PUSH_INI_MIN_URL_LEN = 11
PUSH_INI_MAX_URL_LEN = 127
PUSH_PLAN_ENABLE_HUMANOID = 5
PUSH_PLAN1_ALL_DAY = 2144989184  # 0x7fd9f000: 00:00-23:59, all 7 days

TIMING_PLAN_INI_PATH = "/system/param/timingPlanInfo.ini"
TIMING_PLAN1_ENABLE_OFFSET = 100
TIMING_PLAN1_WORD_OFFSET = 116
PUSH_SERVER_INI_PATH = "/system/param/pushServer.ini"
PUSH_SERVER_URL_OFFSET = 0x100
GUARD_REPORT_INI_PATH = "/system/param/guard_report_h001.ini"

TELNET_PORT = 23
# Hardcoded factory telnet login documented in docs/protocol/cgi-reference.md
TELNET_USER = "vstarcam2017"
TELNET_PASS = "20170912"

_IAC = 255
_DONT = 254
_DO = 253
_WONT = 252
_WILL = 251
_SB = 250
_SE = 240

_TELNET_DISABLE_RETRIES = 3
_TELNET_RETRY_DELAY_SECONDS = 0.5
_MAX_READ_CHUNK_BYTES = 256 * 1024  # well below the ~4 MB telnet write stall
_WRITE_CHUNK_SIZE = 128  # safe for embedded PTY line buffers


class TelnetClosureError(RuntimeError):
    """Port closure was not confirmed. Never convert this to a successful install."""


class PushIniError(RuntimeError):
    """Raised when `/tmp/push.ini` install/read/remove fails."""


class TelnetTransport(Protocol):
    """Minimal interface for a telnet session (real socket or unit-test fake)."""

    def read_file(self, path: str) -> bytes | None: ...

    def write_file_atomic(self, path: str, payload: bytes) -> None: ...

    def remove_file(self, path: str) -> None: ...

    def file_exists(self, path: str) -> bool: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class PushIniResult:
    """Sanitized result of a `/tmp/push.ini` install or remove operation."""

    ok: bool
    sha256: str | None = None
    verified_on_retry_cycle: bool = False
    port23_closed: bool = True
    error: str | None = None


def build_push_url(source_ip: str, port: int, token: str) -> str:
    """Build and validate the plain-HTTP event push URL (post-chop 11..127 chars)."""
    host = source_ip.strip()
    tok = token.strip()
    if not host or not tok:
        raise ValueError("source_ip and token are required")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if not (1 <= int(port) <= 65535):
        raise ValueError(f"invalid event port: {port}")
    url = f"http://{host}:{int(port)}/api/okam_local/event/{tok}"
    validate_push_url(url)
    return url


def validate_push_url(url: str) -> None:
    """Validate URL constraints required by firmware `/tmp/push.ini` reader."""
    if not url.startswith("http://"):
        raise ValueError("push URL must use plain http:// (camera has zero TLS options)")
    if any(ch in url for ch in ("\r", "\n", "\x00", " ", "\t")):
        raise ValueError("push URL must not contain whitespace, CR, LF, or NUL")
    try:
        raw = url.encode("ascii")
    except UnicodeEncodeError as err:
        raise ValueError("push URL must be pure ASCII") from err
    if not (PUSH_INI_MIN_URL_LEN <= len(raw) <= PUSH_INI_MAX_URL_LEN):
        raise ValueError(
            f"push URL length {len(raw)} outside firmware range "
            f"{PUSH_INI_MIN_URL_LEN}..{PUSH_INI_MAX_URL_LEN}"
        )


def build_push_ini_bytes(url: str) -> bytes:
    """Encode exact `/tmp/push.ini` content: ASCII URL + single LF (NO CRLF)."""
    validate_push_url(url)
    data = (url + "\n").encode("ascii")
    # Post-chop length is len(data) - 1; raw must be 12..128.
    assert PUSH_INI_MIN_URL_LEN + 1 <= len(data) <= PUSH_INI_MAX_URL_LEN + 1
    return data


def parse_push_plan_vars(vars_: dict[str, str]) -> tuple[int, int | None] | None:
    """Conservatively parse `cmd=2017&command=11` vars; return None if unparseable.

    Accepts `motion_push_enable` (live ZH161 readback key) and
    `motion_push_plan_enable` (legacy/write-side key). When both keys are
    present with non-None values, `motion_push_enable` takes precedence
    deterministically (even if its value is unparseable, returning None rather
    than falling back). `motion_push_plan1` is read for the schedule word.
    """
    raw_enable = vars_.get("motion_push_enable")
    if raw_enable is None:
        raw_enable = vars_.get("motion_push_plan_enable")
    if raw_enable is None:
        return None
    try:
        enable = int(str(raw_enable).strip())
    except ValueError:
        return None
    if enable < 0 or enable > 255:
        return None
    raw_plan1 = vars_.get("motion_push_plan1")
    plan1: int | None = None
    if raw_plan1 is not None:
        try:
            plan1 = int(str(raw_plan1).strip())
        except ValueError:
            plan1 = None
    return enable, plan1


def parse_timing_plan_baseline(data: bytes | None) -> dict[str, int] | None:
    """Extract only `motion_push_plan_enable` and `motion_push_plan1` from timingPlanInfo.ini."""
    if not data or len(data) < TIMING_PLAN1_WORD_OFFSET + 4:
        return None
    enable = struct.unpack_from("<I", data, TIMING_PLAN1_ENABLE_OFFSET)[0]
    plan1 = struct.unpack_from("<I", data, TIMING_PLAN1_WORD_OFFSET)[0]
    return {
        "motion_push_plan_enable": int(enable & 0xFF),
        "motion_push_plan1": int(plan1),
    }


def is_push_server_configured(
    push_server_bytes: bytes | None,
    guard_report_bytes: bytes | None = None,
) -> bool | None:
    """Check firmware H4 pre-check (`sp+0x16b0`): non-empty pushServer.ini or guard_report_h001.ini.

    Returns True if either file contains a non-empty URL string, False if we read
    at least one file and both readable files are empty/missing URL, or None if
    neither file could be inspected.
    """
    if push_server_bytes is None and guard_report_bytes is None:
        return None
    if push_server_bytes is not None and len(push_server_bytes) > PUSH_SERVER_URL_OFFSET:
        url_slice = push_server_bytes[PUSH_SERVER_URL_OFFSET:].split(b"\x00", 1)[0].strip()
        if url_slice:
            return True
    if guard_report_bytes is not None:
        cleaned = guard_report_bytes.replace(b"\x00", b"").strip()
        if b"http://" in cleaned or b"https://" in cleaned:
            return True
    return False


def is_telnet_port_open(host: str, port: int = TELNET_PORT, timeout: float = 0.8) -> bool:
    """Best-effort check whether TCP port 23 is accepting connections."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return False


def _strip_telnet_iac(
    chunk: bytes,
    sock: socket.socket,
    pending: bytearray | None = None,
) -> bytes:
    """Strip telnet IAC negotiation bytes and refuse WILL/DO options.

    When `pending` is provided, incomplete IAC sequences split across recv()
    boundaries are buffered until the next call.
    """
    data = bytes(pending) + chunk if pending else chunk
    if pending is not None:
        pending.clear()
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        byte = data[i]
        if byte != _IAC:
            out.append(byte)
            i += 1
            continue
        if i + 1 >= n:
            if pending is not None:
                pending.extend(data[i:])
            break
        cmd = data[i + 1]
        if cmd == _IAC:
            out.append(_IAC)
            i += 2
        elif cmd in (_DO, _DONT, _WILL, _WONT):
            if i + 2 >= n:
                if pending is not None:
                    pending.extend(data[i:])
                break
            opt = data[i + 2]
            if cmd == _DO:
                sock.sendall(bytes([_IAC, _WONT, opt]))
            elif cmd == _WILL:
                sock.sendall(bytes([_IAC, _DONT, opt]))
            i += 3
        elif cmd == _SB:
            end = data.find(bytes([_IAC, _SE]), i + 2)
            if end == -1:
                if pending is not None:
                    pending.extend(data[i:])
                break
            i = end + 2
        else:
            i += 2
    return bytes(out)


class MinimalTelnetClient:
    """Tiny stdlib-socket telnet client (Python 3.13+ removed telnetlib)."""

    def __init__(
        self,
        host: str,
        port: int = TELNET_PORT,
        timeout: float = 5.0,
        username: str = TELNET_USER,
        password: str = TELNET_PASS,
    ) -> None:
        self._host = host
        self._port = port
        self._timeout = timeout
        self._username = username
        self._password = password
        self._sock: socket.socket | None = None
        self._iac_pending = bytearray()

    def connect(self) -> None:
        self._iac_pending.clear()
        self._sock = socket.create_connection((self._host, self._port), timeout=self._timeout)
        self._sock.settimeout(0.5)
        self._read_until((b"login:", b"Login:"), timeout=self._timeout)
        self._sock.sendall((self._username + "\n").encode("ascii"))
        self._read_until((b"Password:", b"password:"), timeout=self._timeout)
        self._sock.sendall((self._password + "\n").encode("ascii"))
        self._read_until((b"#", b"$"), timeout=self._timeout)
        # Confirm shell is live and flush any echoed login prompt via nonce marker.
        ready = self._run("echo __OKAM_READY__", timeout=self._timeout)
        if b"__OKAM_READY__" not in {ln.strip() for ln in ready.splitlines()}:
            raise PushIniError("telnet shell readiness check failed")

    def _read_until(self, needles: tuple[bytes, ...], timeout: float = 5.0) -> bytes:
        assert self._sock is not None
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            try:
                raw = self._sock.recv(4096)
            except TimeoutError:
                continue
            if not raw:
                break
            buf.extend(_strip_telnet_iac(raw, self._sock, self._iac_pending))
            if any(needle in buf for needle in needles):
                return bytes(buf)
        raise PushIniError("telnet read timed out waiting for marker")

    def _drain(self, wait: float = 0.05) -> None:
        """Drain any stale trailing bytes (such as prompts) from the socket buffer."""
        assert self._sock is not None
        prev_timeout = self._sock.gettimeout()
        self._sock.settimeout(0.02)
        end = time.monotonic() + wait
        try:
            while time.monotonic() < end:
                try:
                    raw = self._sock.recv(4096)
                except TimeoutError:
                    break
                if not raw:
                    break
                _strip_telnet_iac(raw, self._sock, self._iac_pending)
        finally:
            self._sock.settimeout(prev_timeout)

    def _run(self, cmd: str, timeout: float = 8.0) -> bytes:
        """Run `cmd` framed by per-call split-nonce printf markers.

        Using `%s` in the format string ensures the echoed command line never
        contains the literal BEGIN or END marker, even under PTY line wrapping.
        """
        assert self._sock is not None
        self._drain()
        nonce = secrets.token_hex(4)
        begin_token = f"\n__OKAM_B_{nonce}__\n".encode("ascii")
        end_token = f"\n__OKAM_E_{nonce}__\n".encode("ascii")
        wire = (
            f"printf '\\n__OKAM_B_%s__\\n' {nonce}; "
            f"{cmd}; "
            f"printf '\\n__OKAM_E_%s__\\n' {nonce}\n"
        )
        self._sock.sendall(wire.encode("ascii"))
        deadline = time.monotonic() + timeout
        buf = bytearray()
        while time.monotonic() < deadline:
            try:
                raw = self._sock.recv(4096)
            except TimeoutError:
                continue
            if not raw:
                break
            buf.extend(_strip_telnet_iac(raw, self._sock, self._iac_pending))
            norm = bytes(buf).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            bi = norm.find(begin_token)
            if bi == -1:
                continue
            body_start = bi + len(begin_token)
            ei = norm.find(end_token, body_start)
            if ei != -1:
                return norm[body_start:ei]
        raise PushIniError("telnet read timed out waiting for marker")

    def read_file(self, path: str) -> bytes | None:
        quoted = shlex.quote(path)
        check = self._run(f"test -f {quoted} && echo __EXISTS__ || echo __MISSING__")
        lines = {line.strip() for line in check.splitlines() if line.strip()}
        if b"__MISSING__" in lines and b"__EXISTS__" not in lines:
            return None
        if b"__EXISTS__" not in lines:
            raise PushIniError(f"unexpected file check response for {path}")
        b64_out = self._run(f"base64 {quoted} 2>/dev/null")
        b64_clean = b"".join(
            line.strip() for line in b64_out.splitlines() if line.strip()
        )
        if not b64_clean:
            return b""
        try:
            return base64.b64decode(b64_clean, validate=True)
        except (ValueError, binascii.Error):
            return None

    def write_file_atomic(self, path: str, payload: bytes) -> None:
        quoted = shlex.quote(path)
        tmp_quoted = shlex.quote(f"{path}.tmp")
        b64_quoted = shlex.quote(f"{path}.tmp.b64")
        encoded = base64.b64encode(payload).decode("ascii")
        # Always remove stale temp AND .b64 files before writing.
        rm_out = self._run(f"rm -f {tmp_quoted} {b64_quoted} && echo __OK__")
        if b"__OK__" not in {ln.strip() for ln in rm_out.splitlines()}:
            raise PushIniError(f"failed to clear temp files for {path}")
        if not encoded:
            touch_out = self._run(f": > {b64_quoted} && echo __OK__")
            if b"__OK__" not in {ln.strip() for ln in touch_out.splitlines()}:
                raise PushIniError(f"failed to initialize empty temp file for {path}")
        else:
            for offset in range(0, len(encoded), _WRITE_CHUNK_SIZE):
                chunk = encoded[offset : offset + _WRITE_CHUNK_SIZE]
                op = ">" if offset == 0 else ">>"
                ack = self._run(
                    f"printf '%s' {shlex.quote(chunk)} {op} {b64_quoted} && echo __OK__"
                )
                if b"__OK__" not in {ln.strip() for ln in ack.splitlines()}:
                    raise PushIniError(f"chunk write failed for {path}")
        commit = self._run(
            f"base64 -d < {b64_quoted} > {tmp_quoted} "
            f"&& mv {tmp_quoted} {quoted} "
            f"&& rm -f {b64_quoted} "
            f"&& echo __OK__"
        )
        if b"__OK__" not in {ln.strip() for ln in commit.splitlines()}:
            try:
                self._run(f"rm -f {tmp_quoted} {b64_quoted}")
            except PushIniError:
                pass
            raise PushIniError(f"atomic commit failed for {path}")

    def remove_file(self, path: str) -> None:
        quoted = shlex.quote(path)
        self._run(f"rm -f {quoted} {shlex.quote(f'{path}.tmp')} {shlex.quote(f'{path}.tmp.b64')}")

    def file_exists(self, path: str) -> bool:
        quoted = shlex.quote(path)
        status = self._run(f"test -f {quoted}; echo __STATUS_$?__").strip()
        if status == b"__STATUS_0__":
            return True
        if status == b"__STATUS_1__":
            return False
        raise PushIniError(f"failed or ambiguous file check for {path}")

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None


def _default_telnet_factory(host: str) -> TelnetTransport:
    client = MinimalTelnetClient(host)
    client.connect()
    return client


def run_guarded_telnet_cycle(
    client: OkamClient,
    session: OkamSession,
    fn: Callable[[TelnetTransport], object],
    *,
    telnet_factory: Callable[[str], TelnetTransport] | None = None,
    port_check: Callable[[str, int], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    connect_delay: float = 0.6,
    connect_retries: int = 5,
    connect_retry_delay: float = 0.4,
    fresh_session_factory: Callable[[], OkamSession] | None = None,
) -> tuple[object, bool]:
    """Run `fn(tn)` inside a single cmd=2101 enable/disable cycle.

    Always attempt disable and check that TCP port 23 refuses connections.
    Raise TelnetClosureError when closure is uncertain, including on failure.
    The caller holds the coordinator lock throughout the cycle.
    """
    factory = telnet_factory or _default_telnet_factory
    check_open = port_check or (lambda h, p: is_telnet_port_open(h, p, timeout=0.8))
    host = client.creds.host
    tn: TelnetTransport | None = None
    try:
        client.telnet(session, True)
        if connect_delay > 0:
            sleep_fn(connect_delay)
        max_attempts = max(1, connect_retries)
        for attempt in range(max_attempts):
            try:
                tn = factory(host)
                break
            except ConnectionRefusedError:
                if attempt + 1 < max_attempts:
                    sleep_fn(connect_retry_delay)
                    continue
                raise
        assert tn is not None
        result = fn(tn)
    finally:
        if tn is not None:
            try:
                tn.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            last_err: Exception | None = None
            for attempt in range(_TELNET_DISABLE_RETRIES):
                try:
                    if attempt == 0:
                        client.telnet(session, False)
                    elif fresh_session_factory is not None:
                        with fresh_session_factory() as fresh_session:
                            client.telnet(fresh_session, False)
                    elif isinstance(session, OkamSession):
                        with OkamSession(client.creds, session.config) as fresh_session:
                            client.telnet(fresh_session, False)
                    else:
                        client.telnet(session, False)
                    last_err = None
                    break
                except (OkamError, OSError) as err:
                    last_err = err
                    if attempt + 1 < _TELNET_DISABLE_RETRIES:
                        sleep_fn(_TELNET_RETRY_DELAY_SECONDS)
            if last_err is not None:
                _LOGGER.warning("Failed to disable telnet on %s after retries: %s", host, last_err)
        finally:
            try:
                closed = check_open(host, TELNET_PORT) is False
            except Exception as err:
                raise TelnetClosureError("Could not verify telnet closure") from err
            if not closed:
                raise TelnetClosureError("Telnet may still be open")
    return result, True


def install_push_ini(
    client: OkamClient,
    session: OkamSession,
    url: str,
    *,
    telnet_factory: Callable[[str], TelnetTransport] | None = None,
    port_check: Callable[[str, int], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    fresh_session_factory: Callable[[], OkamSession] | None = None,
) -> PushIniResult:
    """Atomically install `/tmp/push.ini` (LF-only) with sha256 + fresh-cycle confirm."""
    payload = build_push_ini_bytes(url)
    expected_sha = hashlib.sha256(payload).hexdigest()

    def _write_and_read(tn: TelnetTransport) -> bytes | None:
        tn.write_file_atomic(PUSH_INI_PATH, payload)
        return tn.read_file(PUSH_INI_PATH)

    try:
        readback, closed = run_guarded_telnet_cycle(
            client,
            session,
            _write_and_read,
            telnet_factory=telnet_factory,
            port_check=port_check,
            sleep_fn=sleep_fn,
            fresh_session_factory=fresh_session_factory,
        )
    except (OSError, PushIniError) as err:
        return PushIniResult(ok=False, error=str(err))

    if isinstance(readback, bytes) and hashlib.sha256(readback).hexdigest() == expected_sha:
        return PushIniResult(ok=True, sha256=expected_sha, port23_closed=closed)

    # Known live artifact: in-cycle readback can return empty/truncated bytes
    # even when the file on camera is exact. Confirm with ONE fresh cycle.
    _LOGGER.debug(
        "In-cycle %s readback mismatch/empty; re-reading in a fresh telnet cycle",
        PUSH_INI_PATH,
    )
    try:
        reread, closed2 = run_guarded_telnet_cycle(
            client,
            session,
            lambda tn: tn.read_file(PUSH_INI_PATH),
            telnet_factory=telnet_factory,
            port_check=port_check,
            sleep_fn=sleep_fn,
            fresh_session_factory=fresh_session_factory,
        )
    except (OSError, PushIniError) as err:
        return PushIniResult(ok=False, port23_closed=closed, error=str(err))

    if isinstance(reread, bytes) and hashlib.sha256(reread).hexdigest() == expected_sha:
        return PushIniResult(
            ok=True,
            sha256=expected_sha,
            verified_on_retry_cycle=True,
            port23_closed=closed2,
        )
    got_len = None if not isinstance(reread, bytes) else len(reread)
    got_sha = (
        None
        if not isinstance(reread, bytes)
        else hashlib.sha256(reread).hexdigest()[:12]
    )
    _LOGGER.debug(
        "%s mismatch after fresh cycle: expected_len=%d expected_sha=%s got_len=%s got_sha=%s",
        PUSH_INI_PATH,
        len(payload),
        expected_sha[:12],
        got_len,
        got_sha,
    )
    return PushIniResult(
        ok=False,
        port23_closed=closed2,
        error="sha256 mismatch after fresh telnet cycle re-read",
    )


def remove_push_ini(
    client: OkamClient,
    session: OkamSession,
    *,
    telnet_factory: Callable[[str], TelnetTransport] | None = None,
    port_check: Callable[[str, int], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    fresh_session_factory: Callable[[], OkamSession] | None = None,
) -> PushIniResult:
    """Remove `/tmp/push.ini` in a guarded telnet cycle with fresh-cycle confirmation."""

    def _remove_and_check(tn: TelnetTransport) -> bool:
        tn.remove_file(PUSH_INI_PATH)
        return tn.file_exists(PUSH_INI_PATH) is False

    try:
        absent, closed = run_guarded_telnet_cycle(
            client,
            session,
            _remove_and_check,
            telnet_factory=telnet_factory,
            port_check=port_check,
            sleep_fn=sleep_fn,
            fresh_session_factory=fresh_session_factory,
        )
    except (OSError, PushIniError) as err:
        return PushIniResult(ok=False, error=str(err))

    if absent is True:
        return PushIniResult(ok=True, port23_closed=closed)

    try:
        still_present, closed2 = run_guarded_telnet_cycle(
            client,
            session,
            lambda tn: tn.file_exists(PUSH_INI_PATH),
            telnet_factory=telnet_factory,
            port_check=port_check,
            sleep_fn=sleep_fn,
            fresh_session_factory=fresh_session_factory,
        )
    except (OSError, PushIniError) as err:
        return PushIniResult(ok=False, port23_closed=closed, error=str(err))

    if still_present is False:
        return PushIniResult(ok=True, verified_on_retry_cycle=True, port23_closed=closed2)
    return PushIniResult(
        ok=False,
        port23_closed=closed2,
        error="/tmp/push.ini still present after fresh telnet cycle check",
    )


def read_timing_plan_baseline_telnet(
    client: OkamClient,
    session: OkamSession,
    *,
    telnet_factory: Callable[[str], TelnetTransport] | None = None,
    port_check: Callable[[str, int], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    fresh_session_factory: Callable[[], OkamSession] | None = None,
) -> dict[str, int] | None:
    """Read only baseline enable + plan1 ints from timingPlanInfo.ini via guarded telnet."""
    raw, _closed = run_guarded_telnet_cycle(
        client,
        session,
        lambda tn: tn.read_file(TIMING_PLAN_INI_PATH),
        telnet_factory=telnet_factory,
        port_check=port_check,
        sleep_fn=sleep_fn,
        fresh_session_factory=fresh_session_factory,
    )
    if not isinstance(raw, bytes):
        return None
    return parse_timing_plan_baseline(raw)


def check_push_server_configured_telnet(
    client: OkamClient,
    session: OkamSession,
    *,
    telnet_factory: Callable[[str], TelnetTransport] | None = None,
    port_check: Callable[[str, int], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    fresh_session_factory: Callable[[], OkamSession] | None = None,
) -> bool | None:
    """Check H4 pre-check (`pushServer.ini` / `guard_report_h001.ini`) without logging contents."""

    def _read_both(tn: TelnetTransport) -> tuple[bytes | None, bytes | None]:
        ps = tn.read_file(PUSH_SERVER_INI_PATH)
        gr = tn.read_file(GUARD_REPORT_INI_PATH)
        return ps, gr

    try:
        (ps, gr), _closed = run_guarded_telnet_cycle(
            client,
            session,
            _read_both,
            telnet_factory=telnet_factory,
            port_check=port_check,
            sleep_fn=sleep_fn,
            fresh_session_factory=fresh_session_factory,
        )
    except (OSError, PushIniError):
        return None
    return is_push_server_configured(ps, gr)
