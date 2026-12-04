"""config.py 시험. 실행: python3 -m unittest discover -s launcher"""
import json
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import config  # noqa: E402


class ParseServerTests(unittest.TestCase):
    def test_올바른_주소(self):
        for text, expected in (("example.com", ("example.com", 7979)), ("example.com:80", ("example.com", 80)), (" 1.2.3.4:65535 ", ("1.2.3.4", 65535)),
                               ("[::1]", ("::1", 7979)), ("[::1]:9", ("::1", 9)), ("localhost:1", ("localhost", 1))):
            self.assertEqual(config.parse_server(text), expected, text)

    def test_이상한_주소는_거절(self):
        for text in ("", "   ", None, "a:b", "a:0", "a:65536", "a:-1", "a b", "a/b", "a\\b", ":80", "[::1", "[::1]x", "[::1]:x", "a:1:2"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    config.parse_server(text)


class FormatServerTests(unittest.TestCase):
    def test_parse_server_가_읽는_모양으로_되돌린다(self):
        for host, port, expected in (("example.com", 7979, "example.com:7979"), ("1.2.3.4", 80, "1.2.3.4:80"), ("::1", 9, "[::1]:9")):
            self.assertEqual(config.format_server(host, port), expected)
            self.assertEqual(config.parse_server(expected), (host, port))


class SaveLoadTests(unittest.TestCase):
    def test_저장하고_읽는다_비밀은_저장하지_않는다(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(config.load(tmp), {})
            config.save(tmp, {"server": "h:1", "fingerprint": "ab", "tls": False, "install_dir": "/x", "password": "비밀", "token": "t"})
            self.assertEqual(config.load(tmp), {"server": "h:1", "fingerprint": "ab", "tls": False, "install_dir": "/x"})
            with open(os.path.join(tmp, "launcher.json"), encoding="utf-8") as f:
                self.assertNotIn("비밀", f.read())

    def test_망가진_설정은_비어_있는_것으로(self):
        with tempfile.TemporaryDirectory() as tmp:
            for content in ("not json", "[1,2]", "", '{"server": 5, "evil": 1}'):
                with open(os.path.join(tmp, "launcher.json"), "w", encoding="utf-8") as f:
                    f.write(content)
                loaded = config.load(tmp)
                self.assertNotIn("evil", loaded)
                self.assertIsInstance(loaded, dict)

    def test_기본_지문은_실서버의_것(self):
        self.assertRegex(config.DEFAULT_FINGERPRINT, r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
