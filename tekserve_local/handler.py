"""HTTP request handling: authenticated browsing, ranged downloads and streaming uploads."""

from __future__ import annotations

import errno
import gzip
import http.cookies
import json
import mimetypes
import os
import secrets
import shutil
import ssl
import stat
import urllib.parse
from datetime import datetime
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler
from typing import List, Optional, Sequence, Tuple

from tekserve_local import auth as auth_mod
from tekserve_local import fileops, pages, safepath
from tekserve_local.safepath import PathError

CHUNK = 256 * 1024
MAX_FORM_BYTES = 16384  # a rename carries a percent-encoded path plus a name
GZIP_MIN_BYTES = 1024

for _ext, _type in {
    ".avif": "image/avif",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".mkv": "video/x-matroska",
    ".m4v": "video/x-m4v",
    ".md": "text/markdown",
}.items():
    mimetypes.add_type(_type, _ext)

Headers = Sequence[Tuple[str, str]]


class _ClientGone(Exception):
    """The peer disconnected or stalled while we were reading its request body."""


class _Unsatisfiable(Exception):
    """A Range header that cannot be satisfied for this file."""


def parse_range(header: str, size: int) -> Optional[Tuple[int, int]]:
    """Parse a single `bytes=` range into inclusive (start, end).

    Returns None when the header should be ignored (malformed or multi-range);
    raises _Unsatisfiable when it is valid but outside the file.
    """
    if not header.startswith("bytes=") or "," in header or size <= 0:
        return None
    first, sep, last = header[6:].strip().partition("-")
    if not sep:
        return None
    try:
        if first == "":  # suffix range: last N bytes
            count = int(last)
            if count <= 0:
                raise _Unsatisfiable
            return max(0, size - count), size - 1
        start = int(first)
        end = int(last) if last else size - 1
    except ValueError:
        return None
    if start < 0 or (last and end < start):
        return None
    if start >= size:
        raise _Unsatisfiable
    return start, min(end, size - 1)


class RequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60  # seconds an idle or stalled connection may hold a thread

    # ------------------------------------------------------------------ plumbing
    def setup(self) -> None:
        conn = self.request
        if isinstance(conn, ssl.SSLSocket):
            conn.settimeout(self.timeout)
            conn.do_handshake()  # a stalled or non-TLS client fails here, in its own thread
        super().setup()

    @property
    def ctx(self):
        return self.server.ctx  # type: ignore[attr-defined]

    def version_string(self) -> str:
        return "TekServeLocal"

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass  # frozen GUI builds have no stderr; the in-app request log replaces it

    def log_request(self, code="-", size="-"):
        path = (getattr(self, "path", "") or "").split("?", 1)[0]
        self.ctx.log.add(self.client_address[0], getattr(self, "command", None) or "?", path, code)

    @property
    def _cookie_name(self) -> str:
        return f"tekserve_{self.server.server_address[1]}"  # cookies are shared across ports

    def _begin(self, code: int, ctype: str, length: int, *, extra: Headers = (),
               close: bool = False, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        # NOT "no-referrer": browsers then send "Origin: null" on form POSTs, which the CSRF check must reject.
        self.send_header("Referrer-Policy", "same-origin")
        if cache:
            self.send_header("Cache-Control", cache)
        for key, value in extra:
            self.send_header(key, value)
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

    def _send_bytes(self, code: int, body: bytes, ctype: str, *, extra: Headers = (),
                    close: bool = False, cache: str = "no-store") -> None:
        self._begin(code, ctype, len(body), extra=extra, close=close, cache=cache)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _text(self, code: int, message: str, *, extra: Headers = (), close: bool = False) -> None:
        self._send_bytes(code, (message + "\n").encode("utf-8"), "text/plain; charset=utf-8",
                         extra=extra, close=close)

    def _redirect(self, location: str, code: int = 303, extra: Headers = ()) -> None:
        self._begin(code, "text/plain; charset=utf-8", 0, extra=[("Location", location), *extra])

    def _html(self, code: int, builder, *, close: bool = False, extra: Headers = (), scripts: bool = False,
              gzip_ok: bool = False) -> None:
        nonce = secrets.token_urlsafe(16)
        body = builder(nonce).encode("utf-8", "replace")
        headers = [("Content-Security-Policy", pages.csp(nonce, scripts)), *extra]
        if gzip_ok and len(body) > GZIP_MIN_BYTES and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, compresslevel=5, mtime=0)
            headers += [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
        self._send_bytes(code, body, "text/html; charset=utf-8", extra=headers, close=close)

    # ---------------------------------------------------------------------- auth
    def _session_token(self) -> Optional[str]:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            jar = http.cookies.SimpleCookie(raw)
        except http.cookies.CookieError:
            return None
        morsel = jar.get(self._cookie_name)
        return morsel.value if morsel else None

    def _authenticated(self) -> bool:
        auth = self.ctx.auth
        if auth.validate_session(self._session_token()):
            return True
        header = self.headers.get("Authorization", "")
        if header[:7].lower() == "bearer ":  # scripting convenience: curl -H "Authorization: Bearer <passcode>"
            ip = self.client_address[0]
            if auth.retry_after(ip):
                return False
            if auth.check_passcode(header[7:].strip()):
                return True
            auth.record_failure(ip)
        return False

    def _deny(self, route: str, *, close: bool = False) -> None:
        wait = self.ctx.auth.retry_after(self.client_address[0])
        if wait:
            self._text(429, f"Too many failed attempts. Try again in {wait} seconds.",
                       extra=[("Retry-After", str(wait))], close=close)
        elif self.command in ("GET", "HEAD") and "text/html" in self.headers.get("Accept", ""):
            nxt = auth_mod.safe_next(route)
            self._html(401, lambda n: pages.login_page(n, next_path=nxt))
        else:
            self._text(401, "Authentication required", close=close)

    def _same_origin(self) -> bool:
        """Reject cross-site browser requests; non-browser clients send no Origin header."""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return urllib.parse.urlsplit(origin).netloc == self.headers.get("Host", "")

    # ------------------------------------------------------------------- routing
    def _split(self) -> Tuple[str, dict]:
        parts = urllib.parse.urlsplit(self.path)
        path = "/" + parts.path.lstrip("/")
        return path, urllib.parse.parse_qs(parts.query, keep_blank_values=True)

    def do_HEAD(self) -> None:
        self._read()

    def do_GET(self) -> None:
        self._read()

    def _method_not_allowed(self) -> None:
        self._text(405, "Method not allowed", extra=[("Allow", "GET, HEAD, PUT, POST")], close=True)

    do_PATCH = do_OPTIONS = _method_not_allowed

    # --------------------------------------------------------------------- reads
    def _read(self) -> None:
        route, query = self._split()
        if route == "/__login":
            if self._authenticated():
                self._redirect("/")
            else:
                nxt = auth_mod.safe_next((query.get("next") or [""])[0])
                self._html(200, lambda n: pages.login_page(n, next_path=nxt))
            return
        if not self._authenticated():
            self._deny(route)
            return
        try:
            parts = safepath.split_url_path(route)
            target = safepath.resolve_parts(self.ctx.root, parts)
            st = os.stat(target)
        except PathError:
            self._text(400, "Invalid path")
            return
        except OSError:
            self._text(404, "Not found")
            return

        if stat.S_ISDIR(st.st_mode):
            if not route.endswith("/"):
                suffix = "?" + urllib.parse.urlsplit(self.path).query if "?" in self.path else ""
                self._redirect(urllib.parse.quote(route, safe="/%") + "/" + suffix, code=301)
                return
            self._serve_listing(target, parts)
        elif stat.S_ISREG(st.st_mode) and not safepath.is_temp_name(os.path.basename(target)):
            self._serve_file(target, "download" in query)
        else:
            self._text(404, "Not found")

    def _serve_listing(self, directory: str, parts: List[str]) -> None:
        rows: List[pages.Row] = []
        entries = []
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    name = entry.name
                    if safepath.is_temp_name(name):
                        continue
                    try:
                        name.encode("utf-8")
                        st = entry.stat()  # follows symlinks
                        is_dir = stat.S_ISDIR(st.st_mode)
                        if not (is_dir or stat.S_ISREG(st.st_mode)):
                            continue
                        if entry.is_symlink() and not safepath.is_inside(self.ctx.root, entry.path):
                            continue
                    except (OSError, UnicodeEncodeError):
                        continue
                    entries.append((is_dir, name, st))
        except OSError:
            self._text(403, "Cannot read this folder")
            return
        entries.sort(key=lambda e: (not e[0], e[1].casefold()))
        for is_dir, name, st in entries:
            rows.append(pages.Row(
                name=name,
                is_dir=is_dir,
                mtime=datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                size="—" if is_dir else pages.format_size(st.st_size),
            ))
        ctx = self.ctx
        self._html(
            200,
            lambda n: pages.listing_page(n, parts, rows, ctx.allow_uploads, ctx.max_upload_bytes, ctx.allow_modify),
            scripts=ctx.allow_uploads or ctx.allow_modify,
            gzip_ok=True,
        )

    def _serve_file(self, path: str, as_download: bool) -> None:
        try:
            fh = open(path, "rb")
        except OSError:
            self._text(404, "Not found")
            return
        with fh:
            st = os.fstat(fh.fileno())
            size = st.st_size
            ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
            if ctype.startswith("text/"):
                ctype += "; charset=utf-8"
            extra: List[Tuple[str, str]] = [
                ("Last-Modified", formatdate(st.st_mtime, usegmt=True)),
                ("Accept-Ranges", "bytes"),
            ]
            if as_download:
                extra.append(("Content-Disposition", _attachment(os.path.basename(path))))

            since = self.headers.get("If-Modified-Since")
            if since and not self.headers.get("Range"):
                try:
                    if int(st.st_mtime) <= parsedate_to_datetime(since).timestamp():
                        self._begin(304, ctype, size, extra=extra, cache="private, no-cache")
                        return
                except (TypeError, ValueError, OverflowError):
                    pass

            start, end, code = 0, size - 1, 200
            try:
                rng = parse_range(self.headers.get("Range", ""), size)
            except _Unsatisfiable:
                self._text(416, "Range not satisfiable", extra=[("Content-Range", f"bytes */{size}")])
                return
            if rng:
                start, end = rng
                code = 206
                extra.append(("Content-Range", f"bytes {start}-{end}/{size}"))

            length = end - start + 1 if size else 0
            self._begin(code, ctype, length, extra=extra, cache="private, no-cache")
            if self.command == "HEAD" or not length:
                return
            try:
                fh.seek(start)
                remaining = length
                while remaining:
                    chunk = fh.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
                if remaining:  # file shrank mid-transfer: do not leave the client waiting
                    self.close_connection = True
            except OSError:  # client went away (or timed out) mid-download
                self.close_connection = True

    # -------------------------------------------------------------------- writes
    def do_PUT(self) -> None:
        ctx = self.ctx
        if not self._authenticated():
            self._deny("/", close=True)
            return
        if not self._same_origin():
            self._text(403, "Cross-origin request refused", close=True)
            return
        if not ctx.allow_uploads:
            self._text(403, "Uploads are disabled on this server", close=True)
            return

        raw = urllib.parse.urlsplit(self.path).path
        try:
            parts = safepath.split_url_path(raw, lenient_last=True)
            if not parts or raw.endswith("/"):
                self._text(400, "Missing filename", close=True)
                return
            name = safepath.sanitize_filename(parts[-1])
            directory = safepath.resolve_parts(ctx.root, parts[:-1])
        except PathError:
            self._text(400, "Invalid path or filename", close=True)
            return
        if not os.path.isdir(directory):
            self._text(404, "Target folder not found", close=True)
            return

        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            self._text(411, "Content-Length required (chunked uploads are not supported)", close=True)
            return
        try:
            length = int(self.headers["Content-Length"])
            if length < 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            self._text(411, "Valid Content-Length required", close=True)
            return
        if ctx.max_upload_bytes and length > ctx.max_upload_bytes:
            self._text(413, f"File too large (limit {pages.format_size(ctx.max_upload_bytes)})", close=True)
            return
        try:
            if length > shutil.disk_usage(directory).free:
                self._text(507, "Not enough free disk space on the server", close=True)
                return
        except OSError:
            pass

        tmp_path: Optional[str] = None
        placeholder: Optional[str] = None
        try:
            tmp_path = os.path.join(directory, f"{safepath.TEMP_PREFIX}{secrets.token_hex(8)}{safepath.TEMP_SUFFIX}")
            fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o666)
            with os.fdopen(fd, "wb") as out:
                remaining = length
                while remaining:
                    try:
                        chunk = self.rfile.read(min(CHUNK, remaining))
                    except OSError:
                        raise _ClientGone
                    if not chunk:
                        raise _ClientGone
                    out.write(chunk)
                    remaining -= len(chunk)
            final_name, placeholder = safepath.claim_unique_file(directory, name)
            os.replace(tmp_path, placeholder)
            tmp_path = placeholder = None
        except _ClientGone:
            self.close_connection = True
            self.log_request("ABORT")
            return
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                self._text(507, "Not enough free disk space on the server", close=True)
            elif isinstance(exc, PermissionError):
                self._text(403, "The shared folder is not writable", close=True)
            else:
                self._text(500, "Could not save the file", close=True)
            return
        finally:
            for leftover in (tmp_path, placeholder):
                if leftover:
                    try:
                        os.unlink(leftover)
                    except OSError:
                        pass

        location = urllib.parse.quote("/" + "/".join(parts[:-1] + [final_name]), safe="/")
        payload = json.dumps({"name": final_name, "size": length}).encode("utf-8")
        self._send_bytes(201, payload, "application/json", extra=[("Location", location)])

    def do_POST(self) -> None:
        route, _ = self._split()
        if route not in ("/__login", "/__logout", "/__rename"):
            self._text(405, "Method not allowed", extra=[("Allow", "GET, HEAD, PUT, POST, DELETE")], close=True)
            return
        if not self._same_origin():
            self._text(403, "Cross-origin request refused", close=True)
            return
        if route == "/__rename":
            if not self._authenticated():
                self._deny("/", close=True)
                return
            if not self.ctx.allow_modify:
                self._text(403, "Delete and rename are disabled on this server", close=True)
                return
        form = self._read_form()
        if form is None:
            return
        if route == "/__rename":
            self._rename(form)
            return

        if route == "/__logout":
            self.ctx.auth.end_session(self._session_token())
            self._redirect("/__login", extra=[("Set-Cookie", self._cookie_header("", 0))])
            return

        auth = self.ctx.auth
        ip = self.client_address[0]
        wait = auth.retry_after(ip)
        if wait:
            self._text(429, f"Too many failed attempts. Try again in {wait} seconds.",
                       extra=[("Retry-After", str(wait))])
            return
        nxt = auth_mod.safe_next((form.get("next") or [""])[0])
        if auth.check_passcode((form.get("passcode") or [""])[0].strip()):
            auth.clear_failures(ip)
            token = auth.create_session()
            self._redirect(nxt, extra=[("Set-Cookie", self._cookie_header(token, auth_mod.SESSION_TTL))])
        else:
            auth.record_failure(ip)
            self._html(401, lambda n: pages.login_page(n, error="Incorrect passcode", next_path=nxt))

    def do_DELETE(self) -> None:
        ctx = self.ctx
        # We never read a DELETE body, so a connection that carries one must not be reused.
        close = self.headers.get("Content-Length", "0").strip() not in ("", "0") or bool(
            self.headers.get("Transfer-Encoding"))
        if not self._authenticated():
            self._deny("/", close=True)
            return
        if not self._same_origin():
            self._text(403, "Cross-origin request refused", close=True)
            return
        if not ctx.allow_modify:
            self._text(403, "Delete and rename are disabled on this server", close=True)
            return
        try:
            parts = safepath.split_url_path(urllib.parse.urlsplit(self.path).path)
            name = fileops.delete_entry(ctx.root, parts)
        except PathError:
            self._text(400, "Invalid path", close=close)
            return
        except fileops.FileOpError as exc:
            self._text(exc.status, exc.message, close=close)
            return
        self._send_bytes(200, json.dumps({"deleted": name}).encode("utf-8"), "application/json", close=close)

    def _rename(self, form: dict) -> None:
        raw_path = (form.get("path") or [""])[0]
        new_name = (form.get("name") or [""])[0]
        try:
            parts = safepath.split_url_path(raw_path)
            final = fileops.rename_entry(self.ctx.root, parts, new_name)
        except PathError:
            self._text(400, "Invalid path")
            return
        except fileops.FileOpError as exc:
            self._text(exc.status, exc.message)
            return
        self._send_bytes(200, json.dumps({"name": final}).encode("utf-8"), "application/json")

    def _read_form(self) -> Optional[dict]:
        """Read a small urlencoded body. Replies with an error and returns None on any problem."""
        ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            length = -1
        if length < 0:
            self._text(411, "Content-Length required", close=True)
            return None
        if length > MAX_FORM_BYTES:
            self._text(413, "Request too large", close=True)
            return None
        try:
            body = self.rfile.read(length)
        except OSError:
            self.close_connection = True
            return None
        if ctype != "application/x-www-form-urlencoded":
            self._text(415, "Unsupported content type")
            return None
        try:
            return urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            self._text(400, "Bad form data")
            return None

    def _cookie_header(self, token: str, max_age: int) -> str:
        secure = "; Secure" if self.ctx.https else ""
        return f"{self._cookie_name}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}{secure}"


def _attachment(filename: str) -> str:
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{urllib.parse.quote(filename, safe='')}"
