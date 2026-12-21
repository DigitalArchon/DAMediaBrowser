# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""HTTPS, or nothing.

Everything this app sends goes through here: MusicBrainz searches, cover
art, setlist.fm, the AI and the attestation services Privacy Mode checks.
Most of it names the videos in a library, the AI's carries frames from
them and the API key. So an address is used only if it is https - or if it
never leaves the local network, which is how a model server on this
machine or the one next to it is reached, and where there is usually no
certificate to be had:

    localhost, *.localhost, *.local
    127.0.0.0/8, ::1
    10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16
    169.254.0.0/16, fe80::/10            (link-local)
    fc00::/7                             (unique local)

- or if it is a Tor onion service (*.onion), which Tor encrypts and
authenticates end to end whatever the scheme: Tor Browser counts an onion
as secure for the same reason.

Anything else over plain http is refused, with the reason, before a byte is
sent: not rewritten to https, which might be another server altogether, and
not allowed with a warning. Certificates are always verified; nothing here
or anywhere else switches that off.

A name is judged as written. It is not looked up to see where it points: an
address that resolves to this network today can resolve elsewhere tomorrow.
An address with a backslash, a space or a control character in it is
refused outright, because parsers do not agree on where its host ends -
`http://evil.com\\@localhost` is localhost to one and evil.com to another.
So is one with a user name or password written into it
(`https://alice:secret@host/v1`): the app sends neither, and keeps no
password in its settings file (store.save_app_settings).

A request that carries a key, a body, or what was sent - the AI's, Privacy
Mode's checks with the key, setlist.fm's, a MusicBrainz search - follows no
redirect at all: a redirect sends the request on to wherever the server
points, the prompt or the key with it (urllib turns a 301, 302 or 303 on a
POST into a GET to the new address). It is an error saying where the
server pointed, without a password (Redirected), and nothing is sent
there. A public fetch with none of those - a cover, Intel's certificates,
RedPill's session records - follows one only to an address that could have
been used in the first place: never from https to plain http, and never
from a server out there to one on this machine's own network. Session and
requests_session, as DA Assistant's session() (b9ce823), follow none
unless made for public fetches (follow=True).

A server on this machine or its own network is reached directly, whatever
the environment's proxy says: plain http to it through a proxy elsewhere
would carry the key and what was sent across the network in the clear.
Everything else takes the environment's proxy as httpx and requests read it,
ALL_PROXY included, so that every request of the app's goes the same way;
one urllib can't go through - SOCKS, Tor's usual - means nothing is sent,
rather than sent around it from this machine's own address. And an onion
service over plain http goes only through a proxy on this machine: through
one elsewhere, it would cross the network in the clear before Tor.

Ported from DA Assistant's netguard.py (Nov 2026), whose rules these are;
it speaks requests, and this app urllib, so the transport is this app's own.
"""

from __future__ import annotations

import http.client
import ipaddress
import json as _json
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from urllib.parse import urljoin, urlparse

from . import safejson
from .services import USER_AGENT

LOCAL_NAMES = ("localhost",)
LOCAL_SUFFIXES = (".localhost", ".local")
ONION_SUFFIX = ".onion"
LOCAL_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "fe80::/10", "fc00::/7"))
UNSAFE = re.compile(r"[\\\s\x00-\x1f\x7f]")
# Everything of a text up to its last "@" before a query or a fragment, the
# scheme and "//" aside: where an address that cannot be read may have a user
# name and password.
_UP_TO_AT = re.compile(r"^((?:[^:/?#]+:)?//)?[^?#]*@")
# Headers that carry a secret, and so never follow a redirect to another server.
SECRET_HEADERS = ("Authorization", "X-api-key", "Proxy-Authorization")
# The most of one answer that is read: Intel's revocation lists and an
# enclave's attestation are a few hundred KB, the AI's reply far less. Counted
# as the bytes are once decoded (Accept-Encoding, below).
MAX_BODY_BYTES = 32 * 1024 * 1024
# The most of an error's answer that is read: its words are a few hundred bytes.
MAX_ERROR_BYTES = 64 * 1024
# What a request says it takes compressed: gzip and deflate, whose decoders can be
# stopped at any size (zlib's max_length), so that every cap here counts decoded
# bytes - a few KB of gzip can unpack to gigabytes. Never br or zstd, whose output
# for one piece of input has no bound a reader can set. Without it urllib asks for
# none, and a server that compresses anyway is refused (Undecodable).
ACCEPT_ENCODING = "gzip, deflate"
_READ_PIECE = 64 * 1024
# The longest line a stream may send (lines_of): an SSE event of the AI's is a few KB.
MAX_LINE_BYTES = 32 * 1024 * 1024
_NEWLINE = re.compile(rb"\r\n|\r|\n")


class InsecureURL(urllib.error.URLError):
    """An address that may not be used. A URLError, so that every caller
    already handles it, with the reason as `reason`."""


class RedirectRefused(urllib.error.URLError):
    """A redirect to somewhere the request could not have been sent in the
    first place. A URLError, like InsecureURL."""


class Redirected(urllib.error.URLError):
    """A redirect not followed, because the request carried a key, a body or what was
    sent (follows_redirects): a redirect would have sent it on to wherever the server
    pointed. The request itself went where it was made for, so it is no refusal
    (REFUSALS). `reason` says where the server pointed, without a password; a caller
    whose address the user sets says where to put a new one (said)."""

    def __init__(self, source, code, target):
        self.source, self.code, self.target = source, code, target
        super().__init__(self.said())

    def said(self, moved="") -> str:
        """The error in words (redirect_said); `moved`, what to do if the address has
        moved."""
        return redirect_said(self.source, self.code, self.target, moved)


# What a redirect from the AI endpoint says to do: the address is the user's to set, and
# nothing that carries the key or what was sent follows one (redirected).
ENDPOINT_MOVED = "if the endpoint has moved, put its new address in Settings → AI"


def redirected(source, target, status) -> str:
    """What a request to the AI endpoint answered with a redirect it did not follow says:
    where it pointed, without a password, that nothing was sent there, and where a moved
    endpoint's address goes. DA Assistant's name and order of arguments, which its
    privacy.py and sealed.py call (b9ce823), in this app's words (redirect_said)."""
    return redirect_said(source, status, target or None, ENDPOINT_MOVED)


def redirect_said(source, code, target, moved="") -> str:
    """A redirect not followed, in words: where `source` pointed (`target`, None when it
    named nowhere), without a password, and that nothing was sent there; `moved`, what
    to do if the address has moved, after it. SealedLore's e947938 has it so."""
    where = f" to {shown(target)[:200]}" if target else ""
    return (f"{shown(source)} redirected (HTTP {code}){where}. Nothing was sent there"
            + (f": {moved}" if moved else "") + ".")


class RequestError(Exception):
    """A request Session could not make: refused, or the network failed."""


class ProxyRefused(urllib.error.URLError):
    """Nothing was sent: the environment's proxy can't be used for it, and it
    would have gone around it."""


# Every way a request is refused before it is sent, for a caller to tell
# "nothing was sent" from "the network failed".
REFUSALS = (InsecureURL, RedirectRefused, ProxyRefused)


class TooLarge(urllib.error.URLError):
    """An answer far larger than any it should be, decoded: not read on. A URLError,
    so that every caller already says it; not a refusal - the request was sent."""


class Undecodable(urllib.error.URLError):
    """An answer that couldn't be decoded: compressed in a way it wasn't asked for,
    or its gzip or deflate damaged or cut short. A URLError, like TooLarge."""


def _unescaped(host):
    """`host` with an IPv6 literal's zone taken off - or None if it has a "%"
    that is not a zone's. Only an IPv6 address has a zone ("fe80::1%eth0");
    anywhere else a "%" is an escape, which a parser may decode into another
    name: "127.0.0.1%2eevil.com" would be judged 127.0.0.1 and sent to
    127.0.0.1.evil.com."""
    host = host.strip("[]")
    if "%" not in host:
        return host
    address, _zone = host.split("%", 1)
    return address if ":" in address else None


def is_local(host) -> bool:
    """Whether `host`, as written, is on this machine or its own network.

    An address written with a dot after it ("192.168.1.50.") is no address to
    glibc's resolver but a name, and DNS says where it goes: not local. A name's
    dot ("nas.local.") is the root's, and changes nothing. As DA Vibe Manager's
    netpolicy.is_local_host (Nov 2026)."""
    host = (host or "").strip().lower()
    dotted = host.endswith(".")
    host = _unescaped(host.rstrip("."))
    if not host:
        return False
    if host in LOCAL_NAMES or host.endswith(LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if dotted:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return any(address.version == network.version and address in network
               for network in LOCAL_NETWORKS)


def is_loopback(host) -> bool:
    """Whether `host`, as written, is this machine itself - 127.0.0.0/8, ::1, localhost
    and a name under .localhost - where what is sent never leaves it. Any other local
    host (is_local) is taken for another machine, nothing being looked up, and plain http
    to it can be read by anyone on the network between, a café's or a hotel's Wi-Fi
    included. As SealedLore's is_loopback_host and DA Assistant's (Nov 2026)."""
    text = (host or "").strip().lower()
    if not is_local(text):
        return False
    name = _unescaped(text.rstrip(".")) or ""
    if name in LOCAL_NAMES or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def in_the_clear(url) -> bool:
    """Whether a request to `url` crosses a network unencrypted: plain http to another
    machine on this one (is_local, not is_loopback). Allowed - problem() lets it go - but
    anyone on that network can read it, a key with it. Anywhere else plain http is
    refused outright (problem)."""
    try:
        parsed = urlparse(str(url or "").strip())
        host = parsed.hostname or ""
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    return bool(scheme) and scheme != "https" and is_local(host) and not is_loopback(host)


def is_onion(host) -> bool:
    """Whether `host` is a Tor onion service."""
    host = (host or "").strip().lower().rstrip(".")
    return "%" not in host and host.endswith(ONION_SUFFIX)


def problem(url) -> str | None:
    """Why `url` may not be used, or None when it may. The address is named
    as shown() has it, without a password written into it: these are shown
    in the window and copied into bug reports."""
    text = str(url or "").strip()
    if not text:
        return "No address given."
    if UNSAFE.search(text):
        return (f"Not a web address: {shown(text)!r}. An address has no spaces, "
                f"backslashes or control characters in it.")
    try:
        parsed = urlparse(text)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        _ = parsed.port         # raises on a port no address can have
    except ValueError:          # "http://[fd00::5", half typed
        return f"Not a web address: {shown(text)!r}."
    if scheme not in ("http", "https") or not host:
        return (f"Not a web address: {shown(text)!r}. It must start with https:// - or "
                f"http:// for this machine or its local network.")
    if parsed.username is not None or parsed.password is not None:
        # urllib cannot send them (an address with them fails before anything is
        # sent), Tinfoil's client would send them as Basic auth in place of the key, and
        # settings.json is no place for a password: refused, everywhere, before a byte
        # goes. Named as shown() has it.
        return (f"{shown(text)} has a user name or password written into it, which this "
                f"app never sends: take them out of the address. The API key goes in "
                f"its own field on Settings' AI tab, and is kept in the system keyring.")
    if scheme == "https":
        return None
    if _unescaped(host) is None:
        return f"Not a web address: {shown(text)!r}."
    if not (is_local(host) or is_onion(host)):
        return (f"{shown(text)} is not https, so the API key and everything sent with "
                f"it would cross the network unencrypted. Use an https:// address. "
                f"Plain http is accepted only for this machine and its local network "
                f"(localhost, 10.x, 172.16-31.x, 192.168.x, .local), and for Tor onion "
                f"services.")
    return None


def check(url) -> str:
    """Raise InsecureURL unless `url` may be used. Returns it stripped."""
    found = problem(url)
    if found:
        raise InsecureURL(found)
    return str(url).strip()


def redirect_problem(source, target) -> str | None:
    """Why a redirect from `source` to `target` may not be followed, or None."""
    found = problem(target)
    if found:
        return (f"The server sent the request on to {shown(target)}, which was not "
                f"followed: {found}")
    if urlparse(source).scheme.lower() == "https" and \
            urlparse(target).scheme.lower() != "https":
        return (f"The server sent the request on from https to {shown(target)}, which "
                f"was not followed: an https request is never carried on over plain "
                f"http.")
    if not is_local(urlparse(source).hostname) and is_local(urlparse(target).hostname):
        return (f"The server sent the request on to {shown(target)}, on this "
                f"computer's own network, which was not followed.")
    return None


def shown(url) -> str:
    """`url` as it may be shown, or copied into a bug report: without the user
    name and password an address may carry (https://alice:secret@host/v1).

    For any text at all, and never raising. One that cannot be read as an
    address says nothing certain of where its host begins, so all it has up
    to its last "@" goes."""
    text = str(url or "")
    try:
        parsed = urlparse(text)
        _ = parsed.port         # raises on a port that is not a number
    except ValueError:
        parsed = None
    if parsed is None or not parsed.netloc:
        return _UP_TO_AT.sub(r"\1…@", text, count=1)
    if "@" not in parsed.netloc:
        return text
    return parsed._replace(netloc="…@" + parsed.netloc.rsplit("@", 1)[1]).geturl()


def without_password(url) -> str:
    """`url` with any password written into it taken out and its user name kept -
    so that it is still refused, and problem() says how to put it right: what
    settings.json keeps of the AI endpoint's address (store.save_app_settings).
    Text with no "@" in it is returned as it is; one that cannot be read as an
    address loses all it has up to its last "@", as shown() has it. Never
    raises. (DA Assistant's of this name takes the user name out too: it keeps
    the password in the keyring, and sends them.)"""
    text = str(url or "")
    if "@" not in text:
        return text
    try:
        parsed = urlparse(text)
        _ = parsed.port         # raises on a port that is not a number
    except ValueError:
        parsed = None
    if parsed is None or not parsed.netloc:
        return _UP_TO_AT.sub(r"\1", text, count=1)
    if parsed.password is None:
        return text
    userinfo, _at, hostport = parsed.netloc.rpartition("@")
    user = userinfo.split(":", 1)[0]
    return parsed._replace(netloc=f"{user}@{hostport}" if user else hostport).geturl()


def key_problem(key, name="the service") -> str | None:
    """Why `key` cannot be sent as an API key, or None. A key is plain ASCII
    with no spaces in it; one pasted with a line break, or a zero-width space
    from a web page, is refused by http.client in words that quote it whole,
    and those would be shown in the window."""
    if key and (not key.isascii() or UNSAFE.search(key) or " " in key):
        return (f"The API key for {name} has a space, a line break or another "
                f"character no API key has in it, picked up where it was copied "
                f"from, perhaps. Paste it again in Settings.")
    return None


# --- the transport ----------------------------------------------------------


def _origin(url) -> tuple:
    parts = urlparse(url)
    return (parts.scheme.lower(), (parts.hostname or "").lower(), parts.port)


def follows_redirects(request) -> bool:
    """Whether a redirect of `request` may be followed at all: not if it carries a key
    (Authorization, X-api-key) or a body, nor if its caller said it carries what was
    sent (urlopen's follow_redirects) - a redirect would send that on to wherever the
    server pointed. A public fetch with none of them may, as redirect_problem allows."""
    if getattr(request, "follow_redirects", True) is False or request.data is not None:
        return False
    return not any(request.has_header(name) for name in ("Authorization", "X-api-key"))


class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    """No redirect for a request that carries a key, a body or what was sent
    (follows_redirects: Redirected, saying where); for any other, one followed only
    where the request could have gone in the first place (redirect_problem), and
    without a secret header when it goes to another server: urllib hands a redirect
    every header it was given."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urljoin(req.full_url, newurl)
        if getattr(req, "allow_redirects", True) is False:
            return None         # the 3xx itself is the answer (Session's allow_redirects)
        if not follows_redirects(req):
            fp.close()
            raise Redirected(req.full_url, code, newurl)
        found = redirect_problem(req.full_url, newurl)
        if found:
            raise RedirectRefused(found)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # Closed unread: urllib reads a redirect's whole body before it goes on,
            # with no end to how much (and nothing in it is wanted).
            fp.close()
        if new is not None and _origin(newurl) != _origin(req.full_url):
            for name in SECRET_HEADERS:
                new.remove_header(name)
                new.remove_header(name.capitalize())
        return new


def env_proxies() -> dict:
    """The environment's proxies as httpx and requests take them: a scheme's
    own, or ALL_PROXY's for one that has none. urllib by itself reads no
    ALL_PROXY, and with Tor set that way its requests went direct while the
    sealed client's went through Tor."""
    proxies = urllib.request.getproxies()
    every = proxies.get("all")
    for scheme in ("http", "https"):
        if every and not proxies.get(scheme):
            proxies[scheme] = every
    return proxies


class _LocalDirect(urllib.request.ProxyHandler):
    """The environment's proxy (env_proxies), for everything but this machine
    and its own network, which are reached directly: see the module's
    docstring."""

    def __init__(self):
        super().__init__(env_proxies())

    def proxy_open(self, req, proxy, type):
        host = urlparse(req.full_url).hostname
        if is_local(host):
            return None
        return super().proxy_open(req, proxy, type)


def _opener() -> urllib.request.OpenerDirector:
    # Made per request: the environment's proxy is read as it is now.
    return urllib.request.build_opener(_LocalDirect(), _GuardedRedirects())


def proxy_problem(url) -> str | None:
    """Why the environment's proxy won't do for `url`, or None: one urllib
    can't go through (SOCKS), or plain http to an onion service through a
    proxy that isn't on this machine."""
    proxy = env_proxy_for(url)
    if not proxy:
        return None
    try:
        parsed = urlparse(proxy)
        scheme, host = parsed.scheme.lower(), parsed.hostname
    except ValueError:
        scheme, host = "", None
    if scheme not in ("http", "https") or not host:
        return (f"The environment's proxy, {shown(proxy)}, isn't one this app's "
                f"requests can go through (an http:// proxy is: Tor's HTTPTunnelPort, "
                f"for one), so nothing was sent rather than sent around it.")
    target = urlparse(url)
    if target.scheme.lower() == "http" and is_onion(target.hostname) and not is_local(host):
        return (f"{shown(url)} is plain http, and the environment's proxy, "
                f"{shown(proxy)}, isn't on this computer: it would cross the network "
                f"unencrypted before reaching Tor. Nothing was sent.")
    return None


def _transport(request, timeout):
    """The one place a request leaves the app; tests stand in for it here,
    after every check of this module has been made."""
    return _opener().open(request, timeout=timeout)


def _coding_of(headers) -> str | None:
    """The one compression an answer's Content-Encoding names - "gzip" or
    "deflate" - or None for none. Undecodable for any other, or more than one:
    nothing else was asked for (ACCEPT_ENCODING)."""
    value = headers.get("Content-Encoding") if hasattr(headers, "get") else None
    codings = [part.strip().lower() for part in str(value or "").split(",")]
    codings = [part for part in codings if part and part != "identity"]
    if not codings:
        return None
    if len(codings) == 1 and codings[0] in ("gzip", "x-gzip", "deflate"):
        return "deflate" if codings[0] == "deflate" else "gzip"
    raise Undecodable(f"the server answered compressed as {', '.join(codings)[:40]!r}, "
                      f"which it wasn't asked for; it was not read")


class _Decoded:
    """An answer that came compressed (gzip or deflate), read as the bytes it
    stands for: read(n) gives at most `n` of them, decoded a piece at a time with
    zlib's max_length, so that no more is ever unpacked than was asked for -
    every cap on an answer counts decoded bytes. Everything else - the status,
    the headers, geturl, close - is the answer's own. As urllib3 and httpx decode
    what they asked for (gzip of several members, deflate with or without its
    zlib wrapper)."""

    def __init__(self, handle, coding):
        self._handle = handle
        self._coding = coding
        self._inflater = self._new()
        self._input = b""           # compressed bytes not yet decoded
        self._before = b""          # what was fed before anything came out (deflate)
        self._out = False           # whether anything has come out yet
        self._done = False

    def _new(self, raw=False):
        if self._coding == "gzip":
            return zlib.decompressobj(16 + zlib.MAX_WBITS)
        return zlib.decompressobj(-zlib.MAX_WBITS if raw else zlib.MAX_WBITS)

    def __getattr__(self, name):
        return getattr(self._handle, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._handle.close()

    def read(self, amt=None):
        if amt is None or amt < 0:
            body = self.read(MAX_BODY_BYTES + 1)
            if len(body) > MAX_BODY_BYTES:
                raise TooLarge("the answer was far larger than any it should be, "
                               "once unpacked; it was not read")
            return body
        pieces, got = [], 0
        while got < amt and not self._done:
            if not self._input:
                raw = self._handle.read(_READ_PIECE)
                if not raw:
                    self._end()
                    break
                self._input = raw
                if not self._out and len(self._before) < _READ_PIECE:
                    self._before += raw
            try:
                piece = self._inflater.decompress(self._input, amt - got)
            except zlib.error as exc:
                if self._coding == "deflate" and not self._out and self._before:
                    # deflate without its zlib wrapper, as some servers send it
                    self._coding = "raw"
                    self._inflater = zlib.decompressobj(-zlib.MAX_WBITS)
                    self._input, self._before = self._before, b""
                    continue
                raise Undecodable(f"the answer's compression was damaged ({exc}); it "
                                  f"was not read") from exc
            self._input = self._inflater.unconsumed_tail
            if piece:
                self._out = True
                pieces.append(piece)
                got += len(piece)
            if self._inflater.eof:
                rest = self._inflater.unused_data
                if self._coding == "gzip" and rest[:2] == b"\x1f\x8b":
                    self._inflater, self._input = self._new(), rest     # another member
                else:
                    self._input, self._done = b"", True
        return b"".join(pieces)

    def _end(self):
        """The compressed answer has ended: it must have ended whole."""
        self._done = True
        if not self._inflater.eof:
            raise Undecodable("the answer's compression was cut short; it was not read")


def _decoded(handle):
    """`handle`, read decoded when its answer came compressed (_Decoded)."""
    coding = _coding_of(getattr(handle, "headers", None))
    return _Decoded(handle, coding) if coding else handle


def read_body(handle, limit=MAX_BODY_BYTES) -> bytes:
    """An answer's body, whole: at most `limit` decoded bytes, TooLarge past them,
    and nothing read beyond the first byte too many."""
    body = handle.read(limit + 1)
    if len(body) > limit:
        raise TooLarge(f"the answer was larger than {limit // (1024 * 1024)} MB, far "
                       f"larger than any it should be; it was not read")
    return body


def read_error(exc) -> bytes:
    """What an error's answer says: at most MAX_ERROR_BYTES of it, read only that
    far; b"" when it can't be read."""
    try:
        return exc.read(MAX_ERROR_BYTES) or b""
    except Exception:  # noqa: BLE001 - its status is what matters
        return b""


def urlopen(request, timeout, follow_redirects=True):
    """urllib.request.urlopen, held to this module's rules. Raises
    InsecureURL (a URLError) before anything is sent to an address that may
    not be used, Redirected for a redirect of a request that carries a key, a
    body or - `follow_redirects` False - what was sent, RedirectRefused for
    one that may not be followed, and urllib's own errors for the rest."""
    if isinstance(request, str):
        request = urllib.request.Request(request)
    if not follow_redirects:
        request.follow_redirects = False
    check(request.full_url)
    refused = proxy_problem(request.full_url)
    if refused:
        raise ProxyRefused(refused)
    for name in ("Authorization", "X-api-key"):
        value = request.get_header(name) or request.get_header(name.capitalize()) or ""
        secret = value[7:] if value.startswith("Bearer ") else value
        found = key_problem(secret, urlparse(request.full_url).hostname)
        if found:
            raise InsecureURL(found)
    if not request.has_header("Accept-encoding"):
        request.add_header("Accept-Encoding", ACCEPT_ENCODING)
    # The app's fixed name (services.USER_AGENT), never urllib's own Python-urllib/3.12,
    # which says the runtime and its version: the DA apps send nothing that describes the
    # software sending, or this computer (Dec 2026). MusicBrainz, its Cover Art Archive and
    # setlist.fm are asked with the name, version and address their rules ask for, which
    # say nothing of either.
    if not request.has_header("User-agent"):
        request.add_header("User-Agent", USER_AGENT)
    try:
        handle = _transport(request, timeout)
    except urllib.error.HTTPError as exc:
        # An error's answer is read decoded too (read_error).
        coding = _coding_of(exc.headers) if exc.fp is not None else None
        if coding is None:
            raise
        raise urllib.error.HTTPError(exc.url, exc.code, exc.msg, exc.headers,
                                     _Decoded(exc.fp, coding)) from None
    try:
        return _decoded(handle)
    except Undecodable:
        handle.close()
        raise


def reason(exc, url=None) -> str:
    """What went wrong with a request to `url`, in words that never quote a
    key, nor a user name or password written into its address.

    urllib sends neither: an address with them in it fails before anything
    is sent - "nonnumeric port: 'secret@host'", which quotes the password,
    or a name no lookup finds - and that is said instead. The error is shown
    in the window and on What Was Sent, whose Copy takes it to the
    clipboard."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if _has_userinfo(url):
        return ("its address has a user name or password written into it, which this "
                "app cannot send: take it out of the address")
    found = getattr(exc, "reason", None) or exc
    return str(found) or type(exc).__name__


def _has_userinfo(url) -> bool:
    """Whether `url` has a user name or password written into it - as far as
    can be told of an address that cannot be read: anything before an "@"
    in it (shown)."""
    if not url:
        return False
    try:
        parsed = urlparse(str(url))
        return parsed.username is not None or parsed.password is not None
    except ValueError:
        return shown(url) != str(url)


# --- a small Session, for the attestation checks ---------------------------


class Headers(dict):
    """A response's headers, looked up in any case, as requests' are: a redirect's
    "location" is the server's "Location"."""

    def _key(self, name):
        if dict.__contains__(self, name):
            return name
        lowered = str(name).lower()
        return next((key for key in self if str(key).lower() == lowered), name)

    def get(self, name, default=None):
        return dict.get(self, self._key(name), default)

    def __getitem__(self, name):
        return dict.__getitem__(self, self._key(name))

    def __contains__(self, name):
        return dict.__contains__(self, self._key(name))


class Response:
    """Just enough of a requests Response for what the attestation checks
    read: the status, the headers, the body."""

    def __init__(self, status_code: int, headers, content: bytes, url: str):
        self.status_code = status_code
        self.headers = Headers(headers or {})
        self.content = content
        self.url = url

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        """The body as JSON; ValueError when it isn't."""
        return safejson.loads(self.content.decode("utf-8", errors="replace"))

    def close(self) -> None:
        pass


class StreamedResponse:
    """An answer still open, read a piece at a time, as a requests Response
    asked for with stream=True is (Session.get(..., stream=True)): for a body
    that may be larger than should be read, RedPill's session records
    (private_ai._session_record). Its headers are http.client's, looked up in
    any case."""

    def __init__(self, handle, url: str):
        self._handle = handle
        self.status_code = handle.status
        self.headers = handle.headers
        self.url = url

    def iter_content(self, chunk_size=65536):
        """The body, at most `chunk_size` bytes a piece, as it comes; a network
        that fails part way is a RequestError."""
        while True:
            try:
                chunk = self._handle.read(chunk_size)
            except (OSError, ValueError, http.client.HTTPException) as exc:
                raise RequestError(f"{shown(self.url)}: {reason(exc, self.url)}") from exc
            if not chunk:
                return
            yield chunk

    def close(self) -> None:
        self._handle.close()


class LineTooLong(ValueError):
    """A stream sent a line longer than MAX_LINE_BYTES without ending it: not read on."""


def lines_of(chunks):
    """The lines of a stream that comes as `chunks` of bytes, split at CRLF, CR or LF,
    without them. Each chunk is split once, so a long line costs its length and no more;
    one past MAX_LINE_BYTES is LineTooLong, and nothing more is read. Before (Nov 2026),
    the line not yet ended was joined to every piece that came, so a stream that never
    sent a line break cost the square of its length, and held all of it. As SealedLore's
    providers/streaming.read_lines."""
    line = []               # the line not yet ended, in the pieces it came in
    length = 0
    held_cr = False         # a CR at a chunk's end may be the first half of a CRLF

    def ended(piece, final):
        nonlocal length, held_cr
        if held_cr:
            piece = b"\r" + piece
        held_cr = not final and piece.endswith(b"\r")
        if held_cr:
            piece = piece[:-1]
        parts = _NEWLINE.split(piece)
        for index, part in enumerate(parts):
            length += len(part)
            if length > MAX_LINE_BYTES:
                raise LineTooLong(f"the server sent a line of more than "
                                  f"{MAX_LINE_BYTES // (1024 * 1024)} MB with no end; it "
                                  f"was not read")
            line.append(part)
            if index < len(parts) - 1:
                yield b"".join(line)
                line.clear()
                length = 0

    for chunk in chunks:
        yield from ended(chunk, final=False)
    yield from ended(b"", final=True)
    if line and length:
        yield b"".join(line)


class Session:
    """GET and POST as requests has them, over this module's urlopen: an
    answer with an error status comes back as a Response, as requests gives
    one; a refused address, a refused redirect or a network failure raises
    RequestError.

    It follows no redirect: one is a RequestError saying where it pointed
    (Redirected), as DA Assistant's netguard.session() has it. `follow`: for a
    public fetch - Intel's and NVIDIA's evidence, RedPill's session records -
    which may follow one where redirect_problem allows, unless the request
    carries a key or a body after all (follows_redirects). With a request's
    `allow_redirects` False, as requests has it, a 3xx comes back as the
    Response it is, for the caller to say."""

    def __init__(self, follow=False):
        self.follow = follow

    def get(self, url, params=None, headers=None, timeout=30, stream=False,
            allow_redirects=True):
        return self.request("GET", url, params=params, headers=headers, timeout=timeout,
                            stream=stream, allow_redirects=allow_redirects)

    def post(self, url, json=None, headers=None, timeout=30, data=None, stream=False,
             allow_redirects=True):
        return self.request("POST", url, json=json, data=data, headers=headers,
                            timeout=timeout, stream=stream, allow_redirects=allow_redirects)

    def request(self, method, url, params=None, json=None, headers=None,
                timeout=30, stream=False, allow_redirects=True, data=None):
        """A Response; with `stream`, a StreamedResponse - the answer still open,
        for the caller to read as much of as it will and close - unless it is an
        error status, which comes back read, as ever. `data`: the body as bytes, as
        requests takes it (`json` is one made from an object). `timeout`: seconds, or
        requests' (connect, read) pair, of which urllib, which has one for both, takes
        the longer - DA Assistant's shared clients (chutes.py, anthropic.py) give a
        pair."""
        if params:
            query = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None})
            url = f"{url}{'&' if '?' in url else '?'}{query}"
        headers = dict(headers or {})
        if json is not None:
            data = _json.dumps(json).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif data is not None and not isinstance(data, bytes):
            data = str(data).encode("utf-8")
        if isinstance(timeout, (tuple, list)):
            timeout = max(t for t in timeout if t is not None)
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        if not allow_redirects:
            request.allow_redirects = False
        try:
            handle = urlopen(request, timeout, follow_redirects=self.follow)
            if stream:
                return StreamedResponse(handle, handle.geturl())
            with handle:
                return Response(handle.status, handle.headers.items(), read_body(handle),
                                handle.geturl())
        except urllib.error.HTTPError as exc:
            return Response(exc.code, exc.headers.items() if exc.headers else (),
                            read_error(exc), url)
        except Redirected as exc:
            raise RequestError(exc.said()) from exc
        except (urllib.error.URLError, OSError, ValueError,
                http.client.HTTPException) as exc:
            raise RequestError(f"{shown(url)}: {reason(exc, url)}") from exc

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# --- the environment's proxy, for the sealed client -------------------------


def env_proxy_for(url) -> str | None:
    """The proxy the environment gives `url`, as urllib would use it, or
    None: for this machine and its own network, always None. For the
    end-to-end encrypted client, whose transport takes a proxy only when it
    is told one: without it, that request alone of all the app's would have
    gone around the proxy the environment set."""
    parsed = urlparse(url)
    if is_local(parsed.hostname):
        return None
    if urllib.request.proxy_bypass(parsed.hostname or ""):
        return None
    return env_proxies().get(parsed.scheme.lower()) or None


# --- requests, as Tinfoil's SDK is given it ---------------------------------


def requests_session(follow=False):
    """A requests Session held to this module's rules - for Tinfoil's SDK,
    which fetches with requests, and is the only part of the app that does
    (see sealed.guard_sdk_requests). requests follows a redirect anywhere,
    https to plain http included; this follows none (RedirectRefused-like
    InvalidRedirect, in redirected()'s words), or with `follow` - for public
    fetches, as the SDK's are - one only where the request could have gone in
    the first place; and it reaches a server on this machine's own network
    directly. DA Assistant's netguard.session(follow=...). Raises ImportError
    without requests, which only the SDK brings."""
    import requests

    class InvalidRedirect(requests.exceptions.InvalidURL):
        pass

    class GuardedSession(requests.Session):
        def get_redirect_target(self, response):
            target = super().get_redirect_target(response)
            if target:
                absolute = urljoin(response.url, target)
                found = (redirect_problem(response.url, absolute) if follow
                         else redirected(response.url, absolute, response.status_code))
                if found:
                    try:
                        response.close()        # its connection, back to the pool
                    except Exception:  # noqa: BLE001
                        pass
                    raise InvalidRedirect(found, response=response)
            return target

        def send(self, request, **kwargs):
            found = problem(request.url)
            if found:
                raise requests.exceptions.InvalidURL(found, request=request)
            if is_local(urlparse(request.url).hostname):
                kwargs["proxies"] = {}
                request.headers.pop("Proxy-Authorization", None)
            return super().send(request, **kwargs)

    made = GuardedSession()
    # requests asks for br and zstd too where their libraries are installed, whose
    # output has no bound a reader can set (ACCEPT_ENCODING).
    made.headers["Accept-Encoding"] = ACCEPT_ENCODING
    return made
