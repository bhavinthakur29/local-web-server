"""End-to-end tests against a real server on an ephemeral port."""

import hashlib
import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.parse

from tekserve_local.server import ConfigError, ServerConfig, TekServer

PASS = "s3cret-pass"


class Client:
    """Tiny browser stand-in: one keep-alive connection plus a cookie."""

    def __init__(self, port):
        self.port = port
        self.cookie = None
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)

    def request(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        if self.cookie:
            headers["Cookie"] = self.cookie
        self.conn.request(method, path, body=body, headers=headers)
        resp = self.conn.getresponse()
        data = resp.read()
        return resp, data

    def login(self, passcode=PASS, next_path="/"):
        form = urllib.parse.urlencode({"passcode": passcode, "next": next_path})
        resp, data = self.request("POST", "/__login", form, {"Content-Type": "application/x-www-form-urlencoded"})
        set_cookie = resp.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";", 1)[0]
        return resp, data

    def put(self, path, data, headers=None):
        return self.request("PUT", path, data, headers)

    def close(self):
        self.conn.close()


class ServerTestCase(unittest.TestCase):
    server_kwargs = {}

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = os.path.realpath(cls._tmp.name)
        cls.server = TekServer(ServerConfig(cls.root, 0, PASS, host="127.0.0.1", **cls.server_kwargs))
        cls.server.start()
        cls.port = cls.server.port

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls._tmp.cleanup()

    def client(self, login=True):
        c = Client(self.port)
        self.addCleanup(c.close)
        if login:
            resp, _ = c.login()
            self.assertEqual(resp.status, 303)
        return c

    def write(self, rel, content=b"hello"):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content)
        return path

    def listing(self):
        return sorted(n for n in os.listdir(self.root))


class AuthFlowTests(ServerTestCase):
    def test_unauthenticated_is_refused(self):
        self.write("private.txt", b"top secret")
        c = self.client(login=False)
        resp, data = c.request("GET", "/private.txt")
        self.assertEqual(resp.status, 401)
        self.assertNotIn(b"top secret", data)
        resp, data = c.request("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(resp.status, 401)
        self.assertIn(b'name="passcode"', data)
        self.assertNotIn(b"private.txt", data)

    def test_login_logout_cycle(self):
        c = self.client(login=False)
        resp, data = c.login("wrong-pass")
        self.assertEqual(resp.status, 401)
        self.assertIn(b"Incorrect passcode", data)
        resp, _ = c.login()
        self.assertEqual(resp.status, 303)
        self.assertEqual(resp.getheader("Location"), "/")
        cookie = resp.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn(f"tekserve_{self.port}=", cookie)
        self.assertEqual(c.request("GET", "/")[0].status, 200)

        old_cookie = c.cookie
        resp, _ = c.request("POST", "/__logout", "", {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(resp.status, 303)
        stale = Client(self.port)
        self.addCleanup(stale.close)
        stale.cookie = old_cookie
        self.assertEqual(stale.request("GET", "/")[0].status, 401)

    def test_forged_cookie_rejected(self):
        c = self.client(login=False)
        c.cookie = f"tekserve_{self.port}=not-a-real-token"
        self.assertEqual(c.request("GET", "/")[0].status, 401)

    def test_login_redirect_is_same_site_only(self):
        for target, expected in (("/docs/", "/docs/"), ("//evil.example", "/"), ("http://evil.example", "/")):
            c = self.client(login=False)
            resp, _ = c.login(next_path=target)
            self.assertEqual(resp.getheader("Location"), expected, msg=target)

    def test_cross_origin_post_refused(self):
        c = self.client(login=False)
        form = urllib.parse.urlencode({"passcode": PASS})
        resp, _ = c.request("POST", "/__login", form, {
            "Content-Type": "application/x-www-form-urlencoded", "Origin": "http://evil.example"})
        self.assertEqual(resp.status, 403)

    def test_browser_style_same_origin_requests_accepted(self):
        """Browsers add an Origin header; same-origin must pass, 'null' and foreign must not."""
        origin = f"http://127.0.0.1:{self.port}"
        form = urllib.parse.urlencode({"passcode": PASS})
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        c = self.client(login=False)
        resp, _ = c.request("POST", "/__login", form, {**headers, "Origin": origin})
        self.assertEqual(resp.status, 303)
        c.cookie = resp.getheader("Set-Cookie").split(";", 1)[0]
        self.assertEqual(c.put("/same-origin.txt", b"x", {"Origin": origin})[0].status, 201)
        c = self.client(login=False)
        self.assertEqual(c.request("POST", "/__login", form, {**headers, "Origin": "null"})[0].status, 403)

    def test_pages_do_not_suppress_origin_header(self):
        # 'no-referrer' makes browsers send "Origin: null" on form POSTs and would break login.
        c = self.client()
        self.assertEqual(c.request("GET", "/")[0].getheader("Referrer-Policy"), "same-origin")

    def test_bearer_passcode_for_scripts(self):
        c = self.client(login=False)
        resp, _ = c.put("/via-bearer.txt", b"x", {"Authorization": f"Bearer {PASS}"})
        self.assertEqual(resp.status, 201)
        resp, _ = c.put("/nope.txt", b"x", {"Authorization": "Bearer wrong"})
        self.assertEqual(resp.status, 401)
        self.assertNotIn("nope.txt", self.listing())

    def test_unknown_post_and_methods(self):
        c = self.client()
        self.assertEqual(c.request("POST", "/anything", "", {"Content-Type": "application/x-www-form-urlencoded"})[0].status, 405)
        c = self.client()
        self.assertEqual(c.request("DELETE", "/x")[0].status, 405)


class BruteForceTests(ServerTestCase):
    def test_lockout_after_repeated_failures(self):
        c = self.client(login=False)
        for _ in range(5):
            self.assertEqual(c.login("wrong-guess")[0].status, 401)
        resp, _ = c.login(PASS)  # even the right passcode is refused while locked out
        self.assertEqual(resp.status, 429)
        self.assertIsNotNone(resp.getheader("Retry-After"))


class BrowseAndDownloadTests(ServerTestCase):
    def test_listing_and_navigation(self):
        self.write("alpha.txt", b"a")
        self.write("Docs/inner.txt", b"i")
        self.write("spaced name & more.txt", b"s")
        self.write(".tekserve-abcdef.part", b"half")
        c = self.client()
        resp, data = c.request("GET", "/", headers={"Accept-Encoding": "identity"})
        page = data.decode()
        self.assertEqual(resp.status, 200)
        self.assertIn("alpha.txt", page)
        self.assertIn("Docs/", page)
        self.assertIn("spaced%20name%20%26%20more.txt", page)
        self.assertNotIn(".tekserve-abcdef.part", page)
        self.assertIn('id="drop"', page)  # upload UI present
        self.assertIn("nonce-", resp.getheader("Content-Security-Policy"))
        self.assertEqual(c.request("GET", "/.tekserve-abcdef.part")[0].status, 404)

        resp, _ = c.request("GET", "/Docs")
        self.assertEqual((resp.status, resp.getheader("Location")), (301, "/Docs/"))
        resp, data = c.request("GET", "/Docs/", headers={"Accept-Encoding": "identity"})
        self.assertIn("inner.txt", data.decode())
        self.assertIn('href="../"', data.decode())

    def test_gzip_listing(self):
        for i in range(60):
            self.write(f"many/file-number-{i:03d}.txt", b"x")
        c = self.client()
        resp, data = c.request("GET", "/many/", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(resp.getheader("Content-Encoding"), "gzip")
        import gzip
        self.assertIn("file-number-059.txt", gzip.decompress(data).decode())

    def test_download_ranges_head_and_conditional(self):
        body = bytes(range(256)) * 4
        self.write("blob.bin", body)
        c = self.client()
        resp, data = c.request("GET", "/blob.bin")
        self.assertEqual((resp.status, data), (200, body))
        self.assertEqual(resp.getheader("Accept-Ranges"), "bytes")

        resp, data = c.request("GET", "/blob.bin", headers={"Range": "bytes=10-19"})
        self.assertEqual((resp.status, data), (206, body[10:20]))
        self.assertEqual(resp.getheader("Content-Range"), f"bytes 10-19/{len(body)}")
        resp, data = c.request("GET", "/blob.bin", headers={"Range": "bytes=-5"})
        self.assertEqual((resp.status, data), (206, body[-5:]))
        resp, _ = c.request("GET", "/blob.bin", headers={"Range": "bytes=99999-"})
        self.assertEqual(resp.status, 416)

        resp, data = c.request("HEAD", "/blob.bin")
        self.assertEqual((resp.status, data), (200, b""))
        self.assertEqual(resp.getheader("Content-Length"), str(len(body)))

        resp, _ = c.request("GET", "/blob.bin")
        resp, _ = c.request("GET", "/blob.bin", headers={"If-Modified-Since": resp.getheader("Last-Modified")})
        self.assertEqual(resp.status, 304)

    def test_download_disposition_and_unicode(self):
        self.write("résumé ü.txt", "héllo".encode("utf-8"))
        c = self.client()
        quoted = urllib.parse.quote("résumé ü.txt")
        resp, data = c.request("GET", f"/{quoted}?download=1")
        self.assertEqual(data.decode("utf-8"), "héllo")
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        self.assertIn("filename*=UTF-8''", resp.getheader("Content-Disposition"))

    def test_empty_file_and_missing(self):
        self.write("empty.txt", b"")
        c = self.client()
        resp, data = c.request("GET", "/empty.txt")
        self.assertEqual((resp.status, data), (200, b""))
        self.assertEqual(c.request("GET", "/does-not-exist")[0].status, 404)

    def test_traversal_attempts_never_leak(self):
        secret_dir = tempfile.TemporaryDirectory()
        self.addCleanup(secret_dir.cleanup)
        with open(os.path.join(secret_dir.name, "secret.txt"), "w") as fh:
            fh.write("OUTSIDE")
        c = self.client()
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/a/../../secret.txt",
                     "/%2e%2e%5csecret.txt", "/....//secret.txt"):
            resp, data = c.request("GET", path)
            self.assertNotEqual(resp.status, 200, msg=path)
            self.assertNotIn(b"OUTSIDE", data, msg=path)

    def test_symlink_escape_hidden_and_blocked(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        with open(os.path.join(outside.name, "secret.txt"), "w") as fh:
            fh.write("OUTSIDE")
        try:
            os.symlink(outside.name, os.path.join(self.root, "escape"))
            os.symlink(os.path.join(outside.name, "secret.txt"), os.path.join(self.root, "escape-file"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        self.addCleanup(lambda: [os.unlink(os.path.join(self.root, n)) for n in ("escape", "escape-file")])
        c = self.client()
        resp, data = c.request("GET", "/", headers={"Accept-Encoding": "identity"})
        self.assertNotIn("escape", data.decode())
        for path in ("/escape/secret.txt", "/escape-file", "/escape/"):
            resp, data = c.request("GET", path)
            self.assertNotEqual(resp.status, 200, msg=path)
            self.assertNotIn(b"OUTSIDE", data)

    def test_request_log_records(self):
        c = self.client()
        c.request("GET", "/log-probe-404")
        _, entries = self.server.ctx.log.since(0)
        self.assertTrue(any(e.path == "/log-probe-404" and e.status == "404" for e in entries))


class UploadTests(ServerTestCase):
    def test_upload_roundtrip_large_and_integrity(self):
        payload = os.urandom(5 * 1024 * 1024 + 123)
        c = self.client()
        resp, data = c.put("/big.bin", payload, {"Content-Type": "application/octet-stream"})
        self.assertEqual(resp.status, 201)
        info = json.loads(data)
        self.assertEqual((info["name"], info["size"]), ("big.bin", len(payload)))
        self.assertEqual(resp.getheader("Location"), "/big.bin")
        with open(os.path.join(self.root, "big.bin"), "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).digest(), hashlib.sha256(payload).digest())
        # the same keep-alive connection still works afterwards
        resp, data = c.request("GET", "/big.bin")
        self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256(payload).digest())
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".tekserve-")], [])

    def test_name_collisions_never_overwrite(self):
        c = self.client()
        names = []
        for i in range(3):
            resp, data = c.put("/dup.txt", f"v{i}".encode())
            self.assertEqual(resp.status, 201)
            names.append(json.loads(data)["name"])
        self.assertEqual(names, ["dup.txt", "dup (1).txt", "dup (2).txt"])
        for i, n in enumerate(names):
            with open(os.path.join(self.root, n)) as fh:
                self.assertEqual(fh.read(), f"v{i}")

    def test_concurrent_same_name_uploads(self):
        results, errors = [], []

        def worker(i):
            try:
                c = Client(self.port)
                c.login()
                resp, data = c.put("/race.txt", f"payload-{i}".encode() * 1000)
                results.append((i, resp.status, json.loads(data)["name"]))
                c.close()
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertTrue(all(status == 201 for _, status, _ in results))
        self.assertEqual(len({name for _, _, name in results}), 8)
        for i, _, name in results:
            with open(os.path.join(self.root, name), "rb") as fh:
                self.assertEqual(fh.read(), f"payload-{i}".encode() * 1000)

    def test_subfolder_empty_and_unicode_uploads(self):
        os.makedirs(os.path.join(self.root, "inbox"), exist_ok=True)
        c = self.client()
        self.assertEqual(c.put("/inbox/new.txt", b"in subfolder")[0].status, 201)
        self.assertTrue(os.path.exists(os.path.join(self.root, "inbox", "new.txt")))
        resp, data = c.put("/zero.bin", b"")
        self.assertEqual((resp.status, json.loads(data)["size"]), (201, 0))
        name = "naïve – ファイル.txt"
        resp, data = c.put("/" + urllib.parse.quote(name), b"u")
        self.assertEqual((resp.status, json.loads(data)["name"]), (201, name))
        self.assertTrue(os.path.exists(os.path.join(self.root, name)))

    def test_filenames_are_sanitised(self):
        c = self.client()
        resp, data = c.put("/" + urllib.parse.quote('a:b*c?.txt'), b"x")
        self.assertEqual(json.loads(data)["name"], "a_b_c_.txt")
        resp, data = c.put("/CON.txt", b"x")
        self.assertEqual(json.loads(data)["name"], "_CON.txt")
        resp, data = c.put("/" + urllib.parse.quote(".tekserve-evil.part"), b"x")
        self.assertTrue(json.loads(data)["name"].startswith("_"))

    def test_bad_targets_rejected_and_nothing_escapes(self):
        parent = os.path.dirname(self.root)
        c = self.client()
        before = set(os.listdir(parent))
        for path in ("/../evil.txt", "/..%2fevil.txt", "/a/../../evil.txt", "/%2e%2e/evil.txt",
                     "/sub%5Cevil.txt", "/%2e%2e%5cevil.txt"):
            resp, _ = c.put(path, b"pwn")
            self.assertEqual(resp.status, 400, msg=path)
            c = self.client()  # rejected requests close the connection
        self.assertEqual(c.put("/nofolder/x.txt", b"x")[0].status, 404)
        c = self.client()
        self.assertEqual(c.put("/dir-without-filename/", b"x")[0].status, 400)
        self.assertEqual(set(os.listdir(parent)), before)
        self.assertNotIn("evil.txt", self.listing())

    def test_unauthenticated_upload_refused(self):
        c = self.client(login=False)
        resp, _ = c.put("/anon.txt", b"x")
        self.assertEqual(resp.status, 401)
        self.assertNotIn("anon.txt", self.listing())

    def test_cross_origin_upload_refused(self):
        c = self.client()
        resp, _ = c.put("/xsite.txt", b"x", {"Origin": "http://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertNotIn("xsite.txt", self.listing())

    def test_length_required(self):
        c = self.client()
        c.conn.putrequest("PUT", "/nolength.txt")
        c.conn.putheader("Cookie", c.cookie)
        c.conn.endheaders()
        resp = c.conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 411)
        self.assertNotIn("nolength.txt", self.listing())

    def test_interrupted_upload_leaves_no_debris(self):
        c = self.client()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        sock.sendall((f"PUT /half.bin HTTP/1.1\r\nHost: x\r\nCookie: {c.cookie}\r\n"
                      "Content-Length: 100000\r\n\r\n").encode() + b"x" * 1000)
        time.sleep(0.2)
        sock.close()
        deadline = time.time() + 5
        while time.time() < deadline and any(n.startswith(".tekserve-") for n in os.listdir(self.root)):
            time.sleep(0.1)
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".tekserve-")], [])
        self.assertNotIn("half.bin", self.listing())

    def test_uploads_show_in_listing_and_log(self):
        c = self.client()
        c.put("/visible-after-upload.txt", b"x")
        resp, data = c.request("GET", "/", headers={"Accept-Encoding": "identity"})
        self.assertIn("visible-after-upload.txt", data.decode())
        _, entries = self.server.ctx.log.since(0)
        self.assertTrue(any(e.method == "PUT" and e.status == "201" for e in entries))


class ReadOnlyTests(ServerTestCase):
    server_kwargs = {"allow_uploads": False}

    def test_uploads_disabled(self):
        c = self.client()
        resp, _ = c.put("/ro.txt", b"x")
        self.assertEqual(resp.status, 403)
        self.assertNotIn("ro.txt", self.listing())
        c = self.client()
        resp, data = c.request("GET", "/", headers={"Accept-Encoding": "identity"})
        self.assertIn("Read-only", data.decode())
        self.assertNotIn('id="drop"', data.decode())
        self.assertNotIn("script-src", resp.getheader("Content-Security-Policy"))


class SizeLimitTests(ServerTestCase):
    server_kwargs = {"max_upload_mb": 1}

    def test_limit_enforced_before_body_is_read(self):
        c = self.client()
        c.conn.putrequest("PUT", "/huge.bin")
        c.conn.putheader("Cookie", c.cookie)
        c.conn.putheader("Content-Length", str(50 * 1024 * 1024))
        c.conn.endheaders()  # no body is ever sent
        resp = c.conn.getresponse()
        resp.read()
        self.assertEqual(resp.status, 413)
        self.assertNotIn("huge.bin", self.listing())
        c = self.client()
        self.assertEqual(c.put("/under.bin", b"x" * 1000)[0].status, 201)


class ConfigValidationTests(unittest.TestCase):
    def test_bad_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kwargs in ({"directory": os.path.join(tmp, "missing")}, {"passcode": "123"}, {"port": 70000},
                           {"max_upload_mb": -1}, {"directory": ""}):
                args = {"directory": tmp, "port": 0, "passcode": PASS, "host": "127.0.0.1"}
                args.update(kwargs)
                with self.assertRaises(ConfigError, msg=str(kwargs)):
                    TekServer(ServerConfig(**args))

    def test_port_in_use_raises_oserror(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = TekServer(ServerConfig(tmp, 0, PASS, host="127.0.0.1"))
            self.addCleanup(first.server_close)
            with self.assertRaises(OSError):
                TekServer(ServerConfig(tmp, first.port, PASS, host="127.0.0.1"))

    def test_stop_is_idempotent_and_cuts_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            srv = TekServer(ServerConfig(tmp, 0, PASS, host="127.0.0.1"))
            srv.start()
            c = Client(srv.port)
            c.login()
            self.assertEqual(c.request("GET", "/")[0].status, 200)
            srv.stop()
            srv.stop()
            with self.assertRaises((OSError, http.client.HTTPException)):
                c.request("GET", "/")
            c.close()


if __name__ == "__main__":
    unittest.main()
