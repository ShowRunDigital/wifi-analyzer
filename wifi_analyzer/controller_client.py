"""Read-only RESTCONF client for a Cisco 9800 controller. Standard library only, no Qt.

What this module can do: send GET requests, over HTTPS, to four fixed read-only paths. Nothing
else exists in it. There is no argument that chooses a method or a body (a test reads the source
to prove it), no plain-http handler, no proxy, no redirect handler that follows (a redirect is
refused, so the credentials can never reach another host), and no way to switch certificate
verification off: the TLS context always verifies the certificate and the host name. The user may
name one CA or certificate file to trust instead of the system store.

The password lives in a Secret that has no text form and cannot be pickled, copied or encoded to
JSON; the Authorization header is built for each request and is not kept. Error messages are built
from fixed wording and never contain the password, the header or the response body.

Everything a controller sends is untrusted data: size-capped, strict JSON (no NaN), and handed to
controller_model, which tolerates anything.

NOT verified against a real controller: the JSON shape, and the privilege level needed.
"""

from __future__ import annotations

import base64
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MAX_RESPONSE_BYTES = 32 * 1024 * 1024  # per list; a large campus is some MB
TIMEOUT_S = 10.0  # connect and each read
DEADLINE_S = 60.0  # one whole response, however slowly it trickles in
MIN_AUTO_REFRESH_S = 30  # automatic refresh is never faster than this
MAX_AUTO_REFRESH_S = 3600
MAX_CA_FILE_BYTES = 1024 * 1024
_CHUNK = 64 * 1024

_AP_OPER = "Cisco-IOS-XE-wireless-access-point-oper:access-point-oper-data/"
LIST_PATHS: dict[str, str] = {
    "ap-name-mac-map": _AP_OPER + "ap-name-mac-map",
    "capwap-data": _AP_OPER + "capwap-data",
    "radio-oper-data": _AP_OPER + "radio-oper-data",
    "rrm-measurement": "Cisco-IOS-XE-wireless-rrm-oper:rrm-oper-data/rrm-measurement",
}
_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_V6 = re.compile(r"[0-9A-Fa-f:.]{2,45}")
# kinds that end a refresh; the others only mark one list as missing
_FATAL = frozenset({"config", "cert", "auth", "privilege", "redirect", "connect", "timeout"})


class ControllerError(Exception):
    """A failure in plain words that is safe to show. kind says what went wrong."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message

    @property
    def fatal(self) -> bool:
        return self.kind in _FATAL


class Secret:
    """A password. It prints as ****, and cannot be pickled, copied or turned into JSON."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __repr__(self) -> str:
        return "Secret(****)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return format("****", spec)

    def __reduce__(self) -> Any:
        raise TypeError("a Secret cannot be pickled or copied")

    def __copy__(self) -> Any:
        raise TypeError("a Secret cannot be pickled or copied")

    def __deepcopy__(self, memo: Any) -> Any:
        raise TypeError("a Secret cannot be pickled or copied")


@dataclass(frozen=True)
class ConnectionSettings:
    """Where to connect. No password, no switch for verification."""

    host: str
    port: int = 443
    username: str = ""
    ca_file: str = ""  # optional: one CA or certificate file to trust instead of the system's


def parse_host(text: str) -> tuple[str, int]:
    """'host', 'host:port', '192.0.2.10' or '[2001:db8::1]:443' -> (host, port). No scheme,
    path, user name or anything else is accepted."""
    text = text.strip() if isinstance(text, str) else ""
    bad = ControllerError(
        "config",
        "Enter the controller as a host name or address, with an optional :port "
        "(for example controller.example or 192.0.2.10:443). No https:// and no path.",
    )
    if not text or len(text) > 260 or not text.isascii():
        raise bad
    port_text = ""
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise bad
        host, rest = text[1:end], text[end + 1 :]
        if rest and not rest.startswith(":"):
            raise bad
        port_text = rest[1:]
        if not _V6.fullmatch(host) or ":" not in host:
            raise bad
    else:
        host, _, port_text = text.partition(":")
        if ":" in port_text or not _HOST.fullmatch(host):
            raise bad
    port = 443
    if port_text or text.endswith(":"):
        if not port_text.isdigit() or not 1 <= int(port_text) <= 65535 or len(port_text) > 5:
            raise ControllerError("config", "The port must be a number from 1 to 65535.")
        port = int(port_text)
    return host, port


def clamp_auto_refresh(seconds: float | None) -> int:
    """0 means manual refresh only. Anything else is at least MIN_AUTO_REFRESH_S."""
    if not seconds or seconds < 0:
        return 0
    return int(min(max(seconds, MIN_AUTO_REFRESH_S), MAX_AUTO_REFRESH_S))


def make_ssl_context(ca_file: str = "") -> ssl.SSLContext:
    """A client context that always verifies the certificate and the host name."""
    try:
        if ca_file:
            from pathlib import Path

            path = Path(ca_file)
            if not path.is_file() or path.stat().st_size > MAX_CA_FILE_BYTES:
                raise OSError("not a usable file")
            ctx = ssl.create_default_context(cafile=str(path))
        else:
            ctx = ssl.create_default_context()
    except (OSError, ssl.SSLError, ValueError):
        raise ControllerError(
            "config",
            "The CA or certificate file could not be read. Choose a PEM file "
            "(the CA that signed the controller's certificate).",
        ) from None
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class _GetRequest(urllib.request.Request):
    """A request that is a GET with no body. It takes neither a method nor data."""

    def __init__(self, url: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(url, headers=headers or {})

    def get_method(self) -> str:
        return "GET"


class _RefuseRedirects(urllib.request.BaseHandler):
    """A redirect is an error: it would send the credentials to wherever the reply points."""

    def _refuse(self, req: Any, fp: Any, code: int, msg: str, headers: Any) -> Any:
        raise ControllerError(
            "redirect",
            "The controller answered with a redirect. It was not followed, so nothing was "
            "sent anywhere else. Check the host name and that RESTCONF is on that address.",
        )

    http_error_301 = http_error_302 = http_error_303 = _refuse
    http_error_307 = http_error_308 = _refuse


def _build_opener(
    ctx: ssl.SSLContext, https_handler: urllib.request.BaseHandler | None
) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()  # nothing by default: no proxy, no http, no file
    for handler in (
        https_handler or urllib.request.HTTPSHandler(context=ctx),
        urllib.request.HTTPDefaultErrorHandler(),
        _RefuseRedirects(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    opener.addheaders = []
    return opener


def _read_capped(resp: Any, cap: int, clock: Callable[[], float], deadline_s: float) -> bytes:
    """Read a body in chunks, never more than cap bytes, never longer than the deadline."""
    start = clock()
    chunks: list[bytes] = []
    total = 0
    while True:
        if clock() - start > deadline_s:
            raise ControllerError("timeout", "The controller answered too slowly.")
        chunk = resp.read(min(_CHUNK, cap + 1 - total))
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > cap:
            raise ControllerError(
                "too-large",
                f"The controller's answer is larger than {cap // (1024 * 1024)} MB "
                "and was not read.",
            )
        chunks.append(chunk)


def _no_constant(_name: str) -> Any:
    raise ValueError("not JSON")


@dataclass
class RawFetch:
    docs: dict[str, Any]  # list name -> parsed JSON, or None when the list was missing
    notes: dict[str, str] = field(default_factory=dict)  # list name -> why it is missing


class Client:
    def __init__(
        self,
        settings: ConnectionSettings,
        password: Secret,
        *,
        https_handler: urllib.request.BaseHandler | None = None,
        max_bytes: int = MAX_RESPONSE_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        host, port = settings.host, settings.port
        if not _HOST.fullmatch(host) and not (_V6.fullmatch(host) and ":" in host):
            raise ControllerError("config", "The host name is not valid.")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ControllerError("config", "The port must be a number from 1 to 65535.")
        user = settings.username
        if not user or len(user) > 128 or ":" in user or not user.isprintable():
            raise ControllerError(
                "config", "Enter the user name (no colon, at most 128 characters)."
            )
        if not isinstance(password, Secret) or not password:
            raise ControllerError("config", "Enter the password. It is asked for every session.")
        self._host = f"[{host}]" if ":" in host else host
        self._port = port
        self._user = user
        self._password = password
        self._max = max_bytes
        self._clock = clock
        self._opener = _build_opener(make_ssl_context(settings.ca_file), https_handler)

    def __repr__(self) -> str:
        return f"Client(host={self._host!r}, port={self._port})"

    def _auth(self) -> str:
        raw = f"{self._user}:{self._password.reveal()}".encode()
        return "Basic " + base64.b64encode(raw).decode("ascii")

    def get_json(self, name: str) -> Any | None:
        """One GET of one of the four lists. None if the controller has nothing there."""
        path = LIST_PATHS[name]  # KeyError for anything but the four known lists
        url = f"https://{self._host}:{self._port}/restconf/data/{path}"
        req = _GetRequest(
            url, {"Accept": "application/yang-data+json", "Authorization": self._auth()}
        )
        try:
            with self._opener.open(req, timeout=TIMEOUT_S) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                body = _read_capped(resp, self._max, self._clock, DEADLINE_S)
        except ControllerError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 404:  # RESTCONF answers 404 for a list that has no entries
                return None
            raise self._http_error(exc.code) from None
        except urllib.error.URLError as exc:
            raise self._connect_error(exc.reason) from None
        except (TimeoutError, OSError) as exc:  # a read that fails after the connection is up
            raise self._connect_error(exc) from None
        except ValueError:
            raise ControllerError("format", "The controller's answer was not understood.") from None
        if status == 204 or not body.strip():
            return None
        try:
            return json.loads(body.decode("utf-8"), parse_constant=_no_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ControllerError(
                "format", f"The answer for {name} was not valid JSON and was ignored."
            ) from None

    @staticmethod
    def _http_error(code: int) -> ControllerError:
        if code == 401:
            return ControllerError(
                "auth", "The controller rejected the user name or password (HTTP 401)."
            )
        if code == 403:
            return ControllerError(
                "privilege",
                "The account is not allowed to read this data (HTTP 403). The documented "
                "requirement is privilege 15; this has not been checked on a real controller.",
            )
        return ControllerError("http", f"The controller answered HTTP {code}.")

    def _connect_error(self, reason: object) -> ControllerError:
        if isinstance(reason, ssl.SSLCertVerificationError):
            why = getattr(reason, "verify_message", "") or "it did not verify"
            return ControllerError(
                "cert",
                f"The controller's certificate could not be verified ({why}). "
                "Certificate checking cannot be turned off. Choose the CA or certificate "
                "file that signed it, or install a certificate from a CA you trust on the "
                "controller.",
            )
        if isinstance(reason, ssl.SSLError):
            return ControllerError(
                "connect", "The secure (TLS) connection to the controller failed."
            )
        if isinstance(reason, TimeoutError):
            return ControllerError("timeout", "The controller did not answer in time.")
        detail = ""
        if isinstance(reason, OSError) and reason.strerror:
            detail = f" ({reason.strerror})"
        return ControllerError(
            "connect", f"Could not connect to {self._host}:{self._port}{detail}."
        )

    def fetch_all(self) -> RawFetch:
        """One request per list, in a fixed order. A fatal error (login, certificate,
        connection) stops at once; any other problem only marks that list as missing."""
        out = RawFetch({})
        for name in LIST_PATHS:
            try:
                doc = self.get_json(name)
            except ControllerError as exc:
                if exc.fatal:
                    raise
                out.docs[name] = None
                out.notes[name] = exc.message
                continue
            out.docs[name] = doc
            if doc is None:
                out.notes[name] = "The controller returned nothing for this list."
        return out
