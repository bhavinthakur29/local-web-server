import json
import os
import tempfile
import unittest
from unittest import mock

from tekserve_local import auth, config, safepath
from tekserve_local.handler import _Unsatisfiable, parse_range
from tekserve_local.requestlog import RequestLog


class SplitUrlPathTests(unittest.TestCase):
    def test_normal_and_encoded(self):
        self.assertEqual(safepath.split_url_path("/a/b%20c/d.txt"), ["a", "b c", "d.txt"])
        self.assertEqual(safepath.split_url_path("/"), [])
        self.assertEqual(safepath.split_url_path("//a//./b/"), ["a", "b"])

    def test_rejects_traversal_and_oddities(self):
        for bad in ("/../x", "/a/../../x", "/a/..%2f..%2fx", "/%2e%2e/x", "/a\\b", "/a%5Cb", "/a%00b",
                    "/...", "/.. ", "/%ff"):
            with self.assertRaises(safepath.PathError, msg=bad):
                safepath.split_url_path(bad)


class WindowsRulesTests(unittest.TestCase):
    """Windows path rules, simulated so they are exercised on every OS."""

    def setUp(self):
        patcher = mock.patch.object(safepath, "IS_WINDOWS", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_browsing_paths_reject_colons_and_device_names(self):
        for bad in ("/C:/Windows", "/file.txt:stream", "/CON", "/dir/nul.txt", "/com1"):
            with self.assertRaises(safepath.PathError, msg=bad):
                safepath.split_url_path(bad)

    def test_upload_filename_is_lenient_but_directories_are_not(self):
        parts = safepath.split_url_path("/inbox/a:b*c.txt", lenient_last=True)
        self.assertEqual(parts, ["inbox", "a:b*c.txt"])
        self.assertEqual(safepath.sanitize_filename(parts[-1]), "a_b_c.txt")
        self.assertEqual(safepath.split_url_path("/CON.txt", lenient_last=True), ["CON.txt"])
        self.assertEqual(safepath.sanitize_filename("CON.txt"), "_CON.txt")
        for bad in ("/C:/x.txt", "/con/x.txt", "/a/../x.txt", "/a/b\\c.txt", "/dir/..", "/dir/..."):
            with self.assertRaises(safepath.PathError, msg=bad):
                safepath.split_url_path(bad, lenient_last=True)


class SanitizeTests(unittest.TestCase):
    def test_cases(self):
        s = safepath.sanitize_filename
        self.assertEqual(s("report.pdf"), "report.pdf")
        self.assertEqual(s('a<b>:c"d|e?f*.txt'), "a_b__c_d_e_f_.txt")
        self.assertEqual(s("  spaced.txt  "), "spaced.txt")
        self.assertEqual(s("trailing.dots..."), "trailing.dots")
        self.assertEqual(s("con.txt"), "_con.txt")
        self.assertEqual(s("NUL"), "_NUL")
        self.assertEqual(s("tab\tname\x00.txt"), "tabname.txt")
        self.assertEqual(s(".hidden"), ".hidden")
        self.assertEqual(s("résumé ü.txt"), "résumé ü.txt")
        self.assertTrue(safepath.sanitize_filename(".tekserve-abc.part").startswith("_"))

    def test_rejects_empty(self):
        for bad in ("", " ", ".", "..", "...", "\x00\x01"):
            with self.assertRaises(safepath.PathError, msg=repr(bad)):
                safepath.sanitize_filename(bad)

    def test_long_names_are_truncated_but_keep_extension(self):
        out = safepath.sanitize_filename("é" * 300 + ".jpeg")
        self.assertLessEqual(len(out.encode("utf-8")), safepath.MAX_NAME_BYTES)
        self.assertTrue(out.endswith(".jpeg"))


class FilesystemTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_claim_unique_file(self):
        self.assertEqual(safepath.claim_unique_file(self.root, "a.txt")[0], "a.txt")
        self.assertEqual(safepath.claim_unique_file(self.root, "a.txt")[0], "a (1).txt")
        self.assertEqual(safepath.claim_unique_file(self.root, "a.txt")[0], "a (2).txt")
        self.assertEqual(safepath.claim_unique_file(self.root, ".rc")[0], ".rc")
        self.assertEqual(safepath.claim_unique_file(self.root, ".rc")[0], ".rc (1)")

    def test_resolve_stays_inside(self):
        os.mkdir(os.path.join(self.root, "sub"))
        self.assertEqual(safepath.resolve(self.root, "/sub"), os.path.join(self.root, "sub"))
        self.assertEqual(safepath.resolve(self.root, "/"), self.root)

    def test_symlink_escape_is_blocked(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        try:
            os.symlink(outside.name, os.path.join(self.root, "link"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available")
        with self.assertRaises(safepath.PathError):
            safepath.resolve(self.root, "/link/secret.txt")


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.auth = auth.AuthManager("correct horse", clock=lambda: self.now[0])

    def test_passcode(self):
        self.assertTrue(self.auth.check_passcode("correct horse"))
        self.assertFalse(self.auth.check_passcode("correct hors"))
        self.assertFalse(self.auth.check_passcode(""))

    def test_sessions_expire_and_end(self):
        token = self.auth.create_session()
        self.assertTrue(self.auth.validate_session(token))
        self.assertFalse(self.auth.validate_session("nope"))
        self.assertFalse(self.auth.validate_session(None))
        self.auth.end_session(token)
        self.assertFalse(self.auth.validate_session(token))
        token = self.auth.create_session()
        self.now[0] += auth.SESSION_TTL + 1
        self.assertFalse(self.auth.validate_session(token))

    def test_session_cap(self):
        tokens = [self.auth.create_session() for _ in range(auth.MAX_SESSIONS + 5)]
        self.assertTrue(self.auth.validate_session(tokens[-1]))
        self.assertLessEqual(len(self.auth._sessions), auth.MAX_SESSIONS)

    def test_throttle(self):
        for _ in range(auth.LOGIN_MAX_FAILURES):
            self.assertEqual(self.auth.retry_after("1.2.3.4"), 0)
            self.auth.record_failure("1.2.3.4")
        self.assertGreater(self.auth.retry_after("1.2.3.4"), 0)
        self.assertEqual(self.auth.retry_after("5.6.7.8"), 0)  # other clients unaffected
        self.now[0] += auth.LOGIN_WINDOW + 1
        self.assertEqual(self.auth.retry_after("1.2.3.4"), 0)

    def test_safe_next(self):
        self.assertEqual(auth.safe_next("/docs/a.txt"), "/docs/a.txt")
        for bad in (None, "", "//evil.com", "http://evil.com", "/\\evil", "evil", "/a\r\nSet-Cookie: x=1"):
            self.assertEqual(auth.safe_next(bad), "/", msg=repr(bad))

    def test_passcode_policy(self):
        self.assertIsNotNone(auth.validate_passcode("abc"))
        self.assertIsNone(auth.validate_passcode("abcdef"))
        generated = auth.generate_passcode()
        self.assertEqual(len(generated), 8)
        self.assertIsNone(auth.validate_passcode(generated))


class RangeTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(parse_range("bytes=10-", 100), (10, 99))
        self.assertEqual(parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(parse_range("bytes=90-500", 100), (90, 99))
        self.assertEqual(parse_range("bytes=-500", 100), (0, 99))

    def test_ignored(self):
        for h in ("", "items=0-1", "bytes=0-1,5-6", "bytes=abc", "bytes=5-2", "bytes=x-y"):
            self.assertIsNone(parse_range(h, 100), msg=h)
        self.assertIsNone(parse_range("bytes=0-1", 0))

    def test_unsatisfiable(self):
        for h in ("bytes=100-", "bytes=500-600", "bytes=-0"):
            with self.assertRaises(_Unsatisfiable, msg=h):
                parse_range(h, 100)


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_resilience(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "config_dir", return_value=tmp):
            self.assertEqual(config.load(), config.DEFAULTS)
            config.save({"folder": "/x", "port": 5000, "allow_uploads": False, "max_upload_mb": 10, "passcode": "leak"})
            loaded = config.load()
            self.assertEqual((loaded["folder"], loaded["port"], loaded["allow_uploads"]), ("/x", 5000, False))
            with open(config.config_path(), encoding="utf-8") as fh:
                self.assertNotIn("passcode", json.load(fh))
            with open(config.config_path(), "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertEqual(config.load(), config.DEFAULTS)
            with open(config.config_path(), "w", encoding="utf-8") as fh:
                json.dump({"port": True, "folder": 5}, fh)
            self.assertEqual(config.load(), config.DEFAULTS)  # wrong types are ignored


class RequestLogTests(unittest.TestCase):
    def test_since(self):
        log = RequestLog(maxlen=3)
        for i in range(5):
            log.add("1.1.1.1", "GET", f"/{i}", 200)
        seq, entries = log.since(0)
        self.assertEqual(seq, 5)
        self.assertEqual([e.path for e in entries], ["/2", "/3", "/4"])
        self.assertEqual(log.since(5)[1], [])


if __name__ == "__main__":
    unittest.main()
