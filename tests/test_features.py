"""Delete/rename, HTTPS and QR codes."""

import datetime
import http.client
import json
import os
import ssl
import stat
import sys
import tempfile
import unittest
import urllib.parse

from tekserve_local import fileops, qr, tls
from tekserve_local.fileops import FileOpError
from tekserve_local.server import ConfigError, ServerConfig, TekServer
from tests.test_server import PASS, Client, ServerTestCase

FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def rename_form(path, name):
    return urllib.parse.urlencode({"path": urllib.parse.quote(path), "name": name})


class FileOpsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.realpath(self._tmp.name)

    def touch(self, rel, data=b"x"):
        path = os.path.join(self.root, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def test_delete_file_and_empty_folder(self):
        f = self.touch("a.txt")
        self.assertEqual(fileops.delete_entry(self.root, ["a.txt"]), "a.txt")
        self.assertFalse(os.path.exists(f))
        os.mkdir(os.path.join(self.root, "empty"))
        fileops.delete_entry(self.root, ["empty"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "empty")))

    def test_non_empty_folder_is_refused_and_kept(self):
        self.touch("d/inner.txt")
        with self.assertRaises(FileOpError) as ctx:
            fileops.delete_entry(self.root, ["d"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertTrue(os.path.exists(os.path.join(self.root, "d", "inner.txt")))

    def test_root_missing_and_temp_names(self):
        for parts in ([], ["nope"], [".tekserve-ab.part"]):
            with self.assertRaises(FileOpError):
                fileops.delete_entry(self.root, parts)

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_symlink_deleted_not_target(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = os.path.join(outside.name, "keep.txt")
        with open(target, "w") as fh:
            fh.write("precious")
        os.symlink(target, os.path.join(self.root, "link"))
        fileops.delete_entry(self.root, ["link"])
        self.assertTrue(os.path.exists(target))
        self.assertFalse(os.path.lexists(os.path.join(self.root, "link")))

    def test_rename_basic_noop_and_conflict(self):
        self.touch("a.txt", b"A")
        self.touch("b.txt", b"B")
        self.assertEqual(fileops.rename_entry(self.root, ["a.txt"], "c.txt"), "c.txt")
        self.assertEqual(fileops.rename_entry(self.root, ["c.txt"], "c.txt"), "c.txt")
        with self.assertRaises(FileOpError) as ctx:
            fileops.rename_entry(self.root, ["c.txt"], "b.txt")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(read_bytes(os.path.join(self.root, "b.txt")), b"B")  # never overwritten
        self.assertEqual(read_bytes(os.path.join(self.root, "c.txt")), b"A")

    def test_rename_rejects_path_tricks(self):
        self.touch("a.txt")
        for bad in ("../x", "..", "a/b", "", "  ", "x\x00y"):
            try:
                result = fileops.rename_entry(self.root, ["a.txt"], bad)
            except FileOpError:
                continue
            # sanitising may legitimately flatten a name, but it must stay inside the folder
            self.assertNotIn("/", result)
            self.assertNotIn(result, ("..", "."))
            self.assertEqual(sorted(os.listdir(self.root)), [result])
            os.rename(os.path.join(self.root, result), os.path.join(self.root, "a.txt"))

    def test_rename_folder(self):
        self.touch("old/f.txt")
        fileops.rename_entry(self.root, ["old"], "new")
        self.assertTrue(os.path.exists(os.path.join(self.root, "new", "f.txt")))


class ModifyDisabledTests(ServerTestCase):
    """The default: delete and rename are off."""

    def test_disabled_by_default(self):
        path = self.write("keep.txt")
        c = self.client()
        resp, _ = c.request("DELETE", "/keep.txt")
        self.assertEqual(resp.status, 403)
        resp, _ = c.request("POST", "/__rename", rename_form("/keep.txt", "x.txt"), FORM)
        self.assertEqual(resp.status, 403)
        self.assertTrue(os.path.exists(path))
        _, data = c.request("GET", "/", headers={"Accept-Encoding": "identity"})
        self.assertNotIn('data-act="delete"', data.decode())


class ModifyTests(ServerTestCase):
    server_kwargs = {"allow_modify": True}

    def test_delete_over_http(self):
        path = self.write("sub/gone.txt")
        c = self.client()
        resp, data = c.request("DELETE", "/sub/gone.txt")
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data), {"deleted": "gone.txt"})
        self.assertFalse(os.path.exists(path))
        self.assertEqual(c.request("DELETE", "/sub/gone.txt")[0].status, 404)

    def test_delete_folder_rules(self):
        self.write("full/x.txt")
        os.makedirs(os.path.join(self.root, "hollow"), exist_ok=True)
        c = self.client()
        self.assertEqual(c.request("DELETE", "/full")[0].status, 409)
        self.assertEqual(c.request("DELETE", "/hollow")[0].status, 200)
        self.assertTrue(os.path.exists(os.path.join(self.root, "full", "x.txt")))

    def test_delete_requires_login_and_same_origin(self):
        path = self.write("protected.txt")
        anon = self.client(login=False)
        self.assertEqual(anon.request("DELETE", "/protected.txt")[0].status, 401)
        c = self.client()
        resp, _ = c.request("DELETE", "/protected.txt", headers={"Origin": "http://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertTrue(os.path.exists(path))

    def test_delete_traversal_never_leaves_root(self):
        outside = tempfile.NamedTemporaryFile(delete=False)
        outside.close()
        self.addCleanup(lambda: os.path.exists(outside.name) and os.unlink(outside.name))
        rel = os.path.relpath(outside.name, self.root).replace(os.sep, "/")
        c = self.client()
        for target in ("/../" + rel, "/%2e%2e/" + rel, "/..%2f" + rel, "/a/../../" + rel):
            resp, _ = c.request("DELETE", target)
            self.assertIn(resp.status, (400, 403, 404), msg=target)
        self.assertTrue(os.path.exists(outside.name))

    def test_delete_root_refused(self):
        self.assertIn(self.client().request("DELETE", "/")[0].status, (400, 403, 404))
        self.assertTrue(os.path.isdir(self.root))

    def test_rename_over_http(self):
        self.write("r/before.txt", b"data")
        c = self.client()
        resp, data = c.request("POST", "/__rename", rename_form("/r/before.txt", "after.txt"), FORM)
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data), {"name": "after.txt"})
        self.assertEqual(read_bytes(os.path.join(self.root, "r", "after.txt")), b"data")
        self.assertFalse(os.path.exists(os.path.join(self.root, "r", "before.txt")))

    def test_rename_unicode_and_spaces(self):
        self.write("my file.txt")
        c = self.client()
        resp, data = c.request("POST", "/__rename", rename_form("/my file.txt", "résumé ✓.txt"), FORM)
        self.assertEqual(resp.status, 200)
        self.assertTrue(os.path.exists(os.path.join(self.root, "résumé ✓.txt")))

    def test_rename_conflict_and_traversal(self):
        self.write("one.txt", b"1")
        self.write("two.txt", b"2")
        c = self.client()
        resp, _ = c.request("POST", "/__rename", rename_form("/one.txt", "two.txt"), FORM)
        self.assertEqual(resp.status, 409)
        self.assertEqual(read_bytes(os.path.join(self.root, "two.txt")), b"2")
        for bad_path in ("/../etc/passwd", "/%2e%2e/x", "/nonexistent.txt"):
            resp, _ = c.request("POST", "/__rename", rename_form(bad_path, "y.txt"), FORM)
            self.assertIn(resp.status, (400, 403, 404), msg=bad_path)
        resp, _ = c.request("POST", "/__rename", rename_form("/one.txt", "../escaped.txt"), FORM)
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.root), "escaped.txt")))

    def test_rename_requires_login_and_same_origin(self):
        self.write("fixed.txt")
        anon = self.client(login=False)
        self.assertIn(anon.request("POST", "/__rename", rename_form("/fixed.txt", "z.txt"), FORM)[0].status, (401, 303))
        c = self.client()
        resp, _ = c.request("POST", "/__rename", rename_form("/fixed.txt", "z.txt"), {**FORM, "Origin": "http://evil.example"})
        self.assertEqual(resp.status, 403)
        self.assertTrue(os.path.exists(os.path.join(self.root, "fixed.txt")))

    def test_listing_shows_buttons_and_stays_csp_strict(self):
        self.write("buttons.txt")
        resp, data = self.client().request("GET", "/", headers={"Accept-Encoding": "identity"})
        page = data.decode()
        self.assertIn('data-act="delete"', page)
        self.assertIn('data-act="rename"', page)
        csp = resp.getheader("Content-Security-Policy")
        self.assertIn("nonce-", csp)
        self.assertNotIn("unsafe-inline", csp.split("script-src")[1].split(";")[0])

    def test_hostile_filename_is_escaped_in_buttons(self):
        name = 'x" onmouseover="alert(1).txt'
        if sys.platform == "win32":
            self.skipTest("quotes are not legal in Windows names")
        self.write(name)
        _, data = self.client().request("GET", "/", headers={"Accept-Encoding": "identity"})
        self.assertNotIn('data-name="x" onmouseover', data.decode())


class TlsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = os.path.join(self._tmp.name, "tls")

    def test_generates_and_reuses(self):
        first = tls.load_or_create(self.dir, ["192.168.1.20"])
        second = tls.load_or_create(self.dir, ["192.168.1.20"])
        self.assertEqual(first.fingerprint, second.fingerprint)
        self.assertRegex(first.fingerprint, r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")

    @unittest.skipIf(sys.platform == "win32", "POSIX permissions")
    def test_private_key_is_owner_only(self):
        cert = tls.load_or_create(self.dir, ["192.168.1.20"])
        self.assertEqual(stat.S_IMODE(os.stat(cert.key_path).st_mode), 0o600)

    def test_regenerates_when_ip_changes_or_expiring(self):
        a = tls.load_or_create(self.dir, ["192.168.1.20"])
        b = tls.load_or_create(self.dir, ["10.0.0.7"])
        self.assertNotEqual(a.fingerprint, b.fingerprint)
        later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=340)
        c = tls.load_or_create(self.dir, ["10.0.0.7"], now=later)
        self.assertNotEqual(b.fingerprint, c.fingerprint)

    def test_regenerates_when_files_mismatch_or_corrupt(self):
        a = tls.load_or_create(self.dir, ["192.168.1.20"])
        other = os.path.join(self._tmp.name, "other")
        b = tls.load_or_create(other, ["192.168.1.20"])
        with open(b.key_path, "rb") as src, open(a.key_path, "wb") as dst:
            dst.write(src.read())
        c = tls.load_or_create(self.dir, ["192.168.1.20"])
        self.assertNotEqual(a.fingerprint, c.fingerprint)
        with open(c.cert_path, "w") as fh:
            fh.write("garbage")
        d = tls.load_or_create(self.dir, ["192.168.1.20"])
        self.assertNotEqual(c.fingerprint, d.fingerprint)


class HttpsServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = os.path.join(cls._tmp.name, "share")
        os.mkdir(cls.root)
        with open(os.path.join(cls.root, "hello.txt"), "w") as fh:
            fh.write("hi")
        cls.server = TekServer(ServerConfig(cls.root, 0, PASS, host="127.0.0.1", https=True,
                                            cert_dir=os.path.join(cls._tmp.name, "tls")))
        cls.server.start()
        cls.port = cls.server.port

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls._tmp.cleanup()

    def conn(self):
        ctx = ssl.create_default_context(cafile=self.server.certificate.cert_path)
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        self.addCleanup(c.close)
        return c

    def test_scheme_and_fingerprint(self):
        self.assertEqual(self.server.scheme, "https")
        self.assertTrue(self.server.certificate.fingerprint)

    def test_login_cookie_is_secure_and_files_served(self):
        c = self.conn()
        body = urllib.parse.urlencode({"passcode": PASS, "next": "/"})
        c.request("POST", "/__login", body, FORM)
        resp = c.getresponse(); resp.read()
        self.assertEqual(resp.status, 303)
        cookie = resp.getheader("Set-Cookie")
        self.assertIn("Secure", cookie)
        self.assertIn("HttpOnly", cookie)
        c.request("GET", "/hello.txt", headers={"Cookie": cookie.split(";", 1)[0]})
        resp = c.getresponse()
        self.assertEqual((resp.status, resp.read()), (200, b"hi"))

    def test_same_origin_check_uses_https_scheme_host(self):
        c = self.conn()
        body = urllib.parse.urlencode({"passcode": PASS})
        c.request("POST", "/__login", body, {**FORM, "Origin": f"https://127.0.0.1:{self.port}"})
        resp = c.getresponse(); resp.read()
        self.assertEqual(resp.status, 303)

    def test_untrusted_client_is_rejected(self):
        ctx = ssl.create_default_context()  # system CAs only: the self-signed cert must not verify
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        with self.assertRaises(ssl.SSLError):
            c.request("GET", "/")
        c.close()

    def test_plain_http_to_tls_port_gets_nothing_useful(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request("GET", "/hello.txt")
            try:
                data = c.getresponse().read()
            except (http.client.HTTPException, OSError):
                data = b""
        except OSError:
            data = b""
        self.assertNotIn(b"hi", data)
        c.close()

    def test_server_survives_garbage_connection(self):
        import socket
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(b"\x00garbage\r\n\r\n")
        s.close()
        c = self.conn()
        c.request("GET", "/")
        self.assertEqual(c.getresponse().status, 401)


class HttpsConfigTests(unittest.TestCase):
    def test_unwritable_cert_dir_is_a_config_error(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "file")
            open(blocker, "w").close()
            with self.assertRaises(ConfigError):
                TekServer(ServerConfig(d, 0, PASS, host="127.0.0.1", https=True,
                                       cert_dir=os.path.join(blocker, "sub")))


class QrTests(unittest.TestCase):
    URL = "https://192.168.1.20:12000/"

    def test_matrix_is_square_with_quiet_zone(self):
        grid = qr.matrix(self.URL)
        self.assertTrue(all(len(row) == len(grid) for row in grid))
        for i in range(qr.QUIET_ZONE):
            self.assertFalse(any(grid[i]))
            self.assertFalse(any(grid[-1 - i]))
            self.assertFalse(any(row[i] or row[-1 - i] for row in grid))
        self.assertTrue(any(any(row) for row in grid))

    def test_terminal_text_shape(self):
        text = qr.terminal_text(self.URL)
        lines = text.split("\n")
        self.assertGreater(len(lines), 10)
        self.assertTrue(all(line.startswith("\x1b[107;30m") and line.endswith("\x1b[0m") for line in lines))

    def test_decodes_back_to_the_url(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("opencv not installed")
        grid = qr.matrix(self.URL)
        img = np.array([[0 if cell else 255 for cell in row] for row in grid], dtype=np.uint8)
        img = np.kron(img, np.ones((8, 8), dtype=np.uint8))
        text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
        self.assertEqual(text, self.URL)


if __name__ == "__main__":
    unittest.main()
