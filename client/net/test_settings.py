"""client/net/settings.py 단위 테스트. 실행: python3 -m unittest discover -s client/net -t ."""
import json
import os
import tempfile
import unittest

from client.net import settings
from client.net.settings import (ClientConfig, ServerSettings, SettingsError, load_config, normalize_fingerprint, parse_address, save_config)

FP = "ab" * 32


class ParseAddressTests(unittest.TestCase):
    def test_올바른_형식(self):
        cases = {
            "203.0.113.5": ("203.0.113.5", 7979),
            "203.0.113.5:7000": ("203.0.113.5", 7000),
            "  example.com  ": ("example.com", 7979),
            "my-server.example.com:65535": ("my-server.example.com", 65535),
            "localhost:1": ("localhost", 1),
            "[::1]": ("::1", 7979),
            "[2001:db8::5]:8080": ("2001:db8::5", 8080),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_address(text), expected)

    def test_기본_포트를_바꿀_수_있다(self):
        self.assertEqual(parse_address("host", default_port=1234), ("host", 1234))

    def test_틀린_형식은_이유를_알려_준다(self):
        for text in ("", "   ", None, 5, "host:", "host:abc", "host:0", "host:65536", "host:-1", "host:+80", "a b", "한글.com",
                     "::1", "1:2:3", "[::1", "[::1]x", "[abc]", "host:80:90", "http://host", "host/path", "user@host"):
            with self.subTest(text=text), self.assertRaises(SettingsError) as cm:
                parse_address(text)
            self.assertTrue(str(cm.exception))

    def test_숫자가_아닌_유니코드_숫자는_거부(self):
        with self.assertRaises(SettingsError):
            parse_address("host:١٢٣")       # 아랍-인도 숫자: str.isdigit 는 참이지만 ASCII 가 아니다


class FingerprintTests(unittest.TestCase):
    def test_정규화(self):
        self.assertEqual(normalize_fingerprint(FP.upper()), FP)
        self.assertEqual(normalize_fingerprint(":".join(FP[i:i + 2] for i in range(0, 64, 2))), FP)
        self.assertEqual(normalize_fingerprint(f"  {FP[:32]} \n {FP[32:]}  "), FP)

    def test_틀린_지문(self):
        for bad in ("", "abc", "g" * 64, FP[:-1], FP + "a", None, 123):
            with self.subTest(bad=bad), self.assertRaises(SettingsError):
                normalize_fingerprint(bad)

    def test_기본_지문은_올바른_형식이다(self):
        self.assertEqual(normalize_fingerprint(settings.DEFAULT_FINGERPRINT), settings.DEFAULT_FINGERPRINT)
        self.assertEqual(settings.DEFAULT_FINGERPRINT, "0" * 64)  # 공개 저장소는 자리표시자


FP2 = "cd" * 32
FP3 = "ef" * 32


class PinsTests(unittest.TestCase):
    """주 지문 + 예비 지문. 서버가 인증서를 예비 것으로 갈아도 exe 를 다시 나눠 주지 않으려고 미리 넣어 두는 것이다."""

    def test_하나면_지문과_같다(self):
        self.assertEqual(settings.parse_pins(FP), (FP,))
        self.assertEqual(settings.normalize_pins(FP.upper()), FP)

    def test_여러_개는_쉼표로_잇고_첫_번째가_주_지문이다(self):
        self.assertEqual(settings.parse_pins(f"{FP}, {FP2.upper()} ,"), (FP, FP2))     # 공백과 끝의 쉼표는 무시한다
        self.assertEqual(settings.normalize_pins(f"{FP},{FP2}"), f"{FP},{FP2}")

    def test_콜론이_든_지문도_받는다(self):
        colon = ":".join(FP2[i:i + 2] for i in range(0, 64, 2))
        self.assertEqual(settings.parse_pins(f"{FP},{colon}"), (FP, FP2))

    def test_중복은_합친다(self):
        self.assertEqual(settings.parse_pins(f"{FP},{FP.upper()},{FP2},{FP}"), (FP, FP2))

    def test_최대_개수(self):
        four = ",".join(c * 64 for c in "abcd")
        self.assertEqual(len(settings.parse_pins(four)), settings.MAX_PINS)
        with self.assertRaises(SettingsError):
            settings.parse_pins(four + "," + "e" * 64)

    def test_틀린_것이_하나라도_있으면_거절한다(self):
        for bad in ("", " , ", f"{FP},zz", f"{FP},{FP[:-1]}", None, 123):
            with self.subTest(bad=bad), self.assertRaises(SettingsError):
                settings.parse_pins(bad)

    def test_ServerSettings_는_지문_목록을_정규화해서_들고_있다(self):
        s = ServerSettings(host="h", fingerprint=f"{FP.upper()} , {FP2}")
        self.assertEqual(s.fingerprint, f"{FP},{FP2}")
        self.assertEqual(s.pins, (FP, FP2))
        self.assertEqual(s.short_fingerprint, FP[:12])                  # 주 지문의 앞부분

    def test_지문을_하나로_바꾸면_예비가_남지_않는다(self):
        from dataclasses import replace
        s = ServerSettings(host="h", fingerprint=f"{FP},{FP2}")
        self.assertEqual(replace(s, fingerprint=FP3).pins, (FP3,))

    def test_저장하고_읽어도_같고_파일에_평문_지문이_없다(self):
        config = ClientConfig(server=ServerSettings(host="example.com", fingerprint=f"{FP},{FP2}"), last_id="alice")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "client.json")
            save_config(config, path)
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn(FP, text)
            self.assertNotIn(FP2, text)
            self.assertIn("fingerprint_enc", text)
            self.assertEqual(load_config(path).server.pins, (FP, FP2))

    def test_환경변수로도_넘길_수_있다(self):
        config = ClientConfig(server=ServerSettings(host="example.com", fingerprint=FP3))
        out = settings.config_with_env(config, {"MM_FINGERPRINT": f"{FP},{FP2}"})
        self.assertEqual(out.server.pins, (FP, FP2))
        self.assertEqual(out.problems, ())

    def test_환경변수의_지문_하나가_틀리면_통째로_무시하고_알린다(self):
        config = ClientConfig(server=ServerSettings(host="example.com", fingerprint=FP3))
        out = settings.config_with_env(config, {"MM_FINGERPRINT": f"{FP},zz"})
        self.assertEqual(out.server.pins, (FP3,))
        self.assertEqual(len(out.problems), 1)
        self.assertNotIn(FP, out.problems[0])                           # 값은 문구에 넣지 않는다


class ServerSettingsTests(unittest.TestCase):
    def test_기본값(self):
        s = ServerSettings()
        self.assertEqual((s.host, s.port, s.tls, s.fingerprint), ("", 7979, True, settings.DEFAULT_FINGERPRINT))
        self.assertEqual(s.address, "")

    def test_주소_문자열(self):
        self.assertEqual(ServerSettings(host="1.2.3.4").address, "1.2.3.4:7979")
        self.assertEqual(ServerSettings(host="::1", port=8000).address, "[::1]:8000")

    def test_지문은_정규화된다(self):
        self.assertEqual(ServerSettings(host="h", fingerprint=FP.upper()).fingerprint, FP)
        self.assertEqual(ServerSettings(host="h", fingerprint=FP).short_fingerprint, FP[:12])

    def test_잘못된_값(self):
        for kw in ({"host": "a b"}, {"host": "x" * 300}, {"port": 0}, {"port": 70000}, {"port": "7979"}, {"port": True},
                   {"tls": "yes"}, {"tls": 1}, {"fingerprint": "zz"}, {"host": 5}):
            with self.subTest(kw=kw), self.assertRaises(SettingsError):
                ServerSettings(**kw)

    def test_TLS_끄기는_같은_PC에서만(self):
        for host in ("127.0.0.1", "::1", "localhost"):
            self.assertFalse(ServerSettings(host=host, tls=False).tls)
        for host in ("203.0.113.5", "example.com", ""):
            with self.subTest(host=host), self.assertRaises(SettingsError) as cm:
                ServerSettings(host=host, tls=False)
            self.assertIn("TLS", str(cm.exception))

    def test_with_address(self):
        s = ServerSettings(host="old", port=1, fingerprint=FP).with_address("new.example.com:9000")
        self.assertEqual((s.host, s.port, s.fingerprint), ("new.example.com", 9000, FP))

    def test_바꿀_수_없다(self):
        with self.assertRaises(Exception):
            ServerSettings().host = "x"


class MigrateTests(unittest.TestCase):
    """옛 버전이 평문으로 남긴 서버 주소를 시작하자마자 가려서 다시 쓴다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "client.json")

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def text(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def test_평문_주소를_가려서_다시_쓴다(self):
        self.write({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"})
        self.assertTrue(settings.migrate_config(self.path))
        text = self.text()
        self.assertNotIn("203.0.113.5", text)
        self.assertNotIn('"host"', text)
        back = load_config(self.path)
        self.assertEqual((back.server.host, back.server.port, back.last_id, back.problems), ("203.0.113.5", 7000, "bob_2", ()))

    def test_평문_지문도_가려서_다시_쓴다(self):
        self.write({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"})
        self.assertTrue(settings.migrate_config(self.path))
        text = self.text()
        self.assertNotIn(FP, text)
        self.assertNotIn('"fingerprint"', text)
        back = load_config(self.path)
        self.assertEqual((back.server.fingerprint, back.server.host, back.last_id, back.problems), (FP, "203.0.113.5", "bob_2", ()))

    def test_평문_포트도_가려서_다시_쓴다(self):
        self.write({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"})
        self.assertTrue(settings.migrate_config(self.path))
        text = self.text()
        self.assertNotIn('"port"', text)
        back = load_config(self.path)
        self.assertEqual((back.server.port, back.server.host, back.last_id, back.problems), (7000, "203.0.113.5", "bob_2", ()))

    def test_주소와_지문은_이미_가렸고_포트만_평문이어도_다시_쓴다(self):
        from common import addrcode
        self.write({"server": {"host_enc": addrcode.encode_local("203.0.113.5"), "port": 7000, "fingerprint_enc": addrcode.encode_local(FP), "tls": True}})
        self.assertTrue(settings.migrate_config(self.path))
        self.assertNotIn('"port"', self.text())
        self.assertEqual(load_config(self.path).server.port, 7000)
        self.assertFalse(settings.migrate_config(self.path), "한 번만 한다")

    def test_루프백_개발_서버의_평문_포트는_그대로_둔다(self):
        self.write({"server": {"host": "127.0.0.1", "port": 7979, "fingerprint": FP, "tls": False}})
        self.assertFalse(settings.migrate_config(self.path))
        self.assertIn('"port"', self.text())

    def test_주소는_이미_가렸고_지문만_평문이어도_다시_쓴다(self):
        """이 PC 의 실제 상황: 옛 버전이 `host_enc` 는 가렸지만 `fingerprint` 는 평문으로 남겼다."""
        from common import addrcode
        self.write({"server": {"host_enc": addrcode.encode_local("203.0.113.5"), "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"})
        self.assertTrue(settings.migrate_config(self.path))
        self.assertNotIn(FP, self.text())
        self.assertEqual(load_config(self.path).server.fingerprint, FP)

    def test_루프백_개발_서버의_평문_지문은_그대로_둔다(self):
        self.write({"server": {"host": "127.0.0.1", "port": 7979, "fingerprint": FP, "tls": False}})
        self.assertFalse(settings.migrate_config(self.path))
        self.assertIn(FP, self.text())

    def test_한_번만_한다(self):
        self.write({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}})
        self.assertTrue(settings.migrate_config(self.path))
        first = self.text()
        self.assertFalse(settings.migrate_config(self.path))
        self.assertEqual(self.text(), first, "이미 가렸으면 파일을 다시 쓰지 않는다")

    def test_계정에_묶이지_않은_mm1_토큰은_계정에_묶는다(self):
        if os.name != "nt":
            self.skipTest("DPAPI 는 윈도우에만 있다")
        from common import addrcode
        self.write({"server": {"host_enc": addrcode.encode("203.0.113.5"), "port": 7000, "fingerprint": FP, "tls": True}})
        self.assertTrue(settings.migrate_config(self.path))
        self.assertIn(addrcode.PREFIX_LOCAL, self.text())
        self.assertEqual(load_config(self.path).server.host, "203.0.113.5")

    def test_루프백과_주소가_없는_설정은_그대로(self):
        for server in ({"host": "127.0.0.1", "port": 7979, "fingerprint": FP, "tls": False}, {"port": 7979, "fingerprint": FP}, {"host": "", "port": 7979}):
            with self.subTest(server=server):
                self.write({"server": server})
                before = self.text()
                self.assertFalse(settings.migrate_config(self.path))
                self.assertEqual(self.text(), before)

    def test_파일이_없거나_깨졌어도_예외가_없다(self):
        self.assertFalse(settings.migrate_config(os.path.join(self.tmp.name, "none.json")))
        for junk in ("{ not json", "[1, 2]", "", '{"server": 5}', '{"server": {"host": 5}}'):
            with self.subTest(junk=junk):
                self.write(junk)
                self.assertFalse(settings.migrate_config(self.path))
                self.assertEqual(self.text(), junk, "이상한 파일은 건드리지 않는다")

    def test_틀린_값이_섞인_설정은_고치지_않고_둔다(self):
        self.write({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": "nope"}})
        self.assertFalse(settings.migrate_config(self.path), "지문이 틀린 설정을 이전하면서 지문을 기본값으로 바꿔 버리지 않는다")
        self.assertIn("203.0.113.5", self.text())

    def test_다른_계정에서_복사한_파일은_이유를_알린다(self):
        from unittest import mock
        from common import addrcode
        self.write({"server": {"host_enc": addrcode.PREFIX_LOCAL + "QUJDREVGRw", "port": 7000, "fingerprint": FP}, "last_id": "bob_2"})
        with mock.patch.object(addrcode, "_dpapi", side_effect=OSError("다른 계정")):
            c = load_config(self.path)
        self.assertEqual((c.server.host, c.last_id), ("", "bob_2"))
        self.assertEqual(len(c.problems), 1)
        self.assertIn("다른 PC", c.problems[0])


class EnvOverrideTests(unittest.TestCase):
    """런처가 환경변수(MM_SERVER, MM_FINGERPRINT)로 넘기는 서버 정보."""

    def test_주소와_지문을_덮어쓴다(self):
        base = ClientConfig(server=ServerSettings(host="old.example.com", port=1234), last_id="bob_2")
        out = settings.config_with_env(base, {"MM_SERVER": "203.0.113.5:7000", "MM_FINGERPRINT": FP.upper()})
        self.assertEqual((out.server.host, out.server.port, out.server.fingerprint), ("203.0.113.5", 7000, FP))
        self.assertEqual((out.last_id, out.problems), ("bob_2", ()))

    def test_포트를_생략하면_기본_포트다(self):
        out = settings.config_with_env(ClientConfig(), {"MM_SERVER": "example.com"})
        self.assertEqual((out.server.host, out.server.port), ("example.com", 7979))

    def test_환경변수가_없거나_비어_있으면_그대로다(self):
        base = ClientConfig(server=ServerSettings(host="h", port=5, fingerprint=FP))
        for env in ({}, {"MM_SERVER": "", "MM_FINGERPRINT": "  "}, {"OTHER": "x"}):
            with self.subTest(env=env):
                self.assertEqual(settings.config_with_env(base, env), base)

    def test_런처가_넘긴_가린_주소를_쓴다(self):
        from common import addrcode
        out = settings.config_with_env(ClientConfig(), {"MM_SERVER_ENC": addrcode.encode("203.0.113.5:7000")})
        self.assertEqual((out.server.host, out.server.port, out.problems), ("203.0.113.5", 7000, ()))

    def test_가린_주소가_가리지_않은_주소보다_먼저다(self):
        from common import addrcode
        out = settings.config_with_env(ClientConfig(), {"MM_SERVER": "plain.example.com", "MM_SERVER_ENC": addrcode.encode("hidden.example.com")})
        self.assertEqual(out.server.host, "hidden.example.com")

    def test_깨진_가린_주소는_무시하고_값을_문구에_넣지_않는다(self):
        base = ClientConfig(server=ServerSettings(host="keep.example.com"))
        out = settings.config_with_env(base, {"MM_SERVER_ENC": "mm1.%%%", "MM_SERVER": "plain.example.com"})
        self.assertEqual(len(out.problems), 1)
        self.assertIn("MM_SERVER_ENC", out.problems[0])
        self.assertNotIn("%%%", out.problems[0])
        self.assertEqual(out.server.host, "plain.example.com", "가린 쪽이 깨졌으면 가리지 않은 값을 쓴다")

    def test_가린_지문을_먼저_쓴다(self):
        from common import addrcode
        other = "cd" * 32
        out = settings.config_with_env(ClientConfig(), {"MM_FINGERPRINT": other, "MM_FINGERPRINT_ENC": addrcode.encode(FP)})
        self.assertEqual((out.server.fingerprint, out.problems), (FP, ()))
        out = settings.config_with_env(ClientConfig(), {"MM_FINGERPRINT": FP})
        self.assertEqual(out.server.fingerprint, FP, "옛 런처와 개발용의 평문 지문도 읽는다")

    def test_깨진_가린_지문은_무시하고_값을_문구에_넣지_않는다(self):
        base = ClientConfig(server=ServerSettings(host="keep.example.com", fingerprint=FP))
        out = settings.config_with_env(base, {"MM_FINGERPRINT_ENC": "mm1.%%%"})
        self.assertEqual(out.server.fingerprint, FP)
        self.assertEqual(len(out.problems), 1)
        self.assertIn("MM_FINGERPRINT_ENC", out.problems[0])
        self.assertNotIn("%%%", out.problems[0])
        out = settings.config_with_env(base, {"MM_FINGERPRINT_ENC": "mm1.%%%", "MM_FINGERPRINT": "ef" * 32})
        self.assertEqual(out.server.fingerprint, "ef" * 32, "가린 쪽이 깨졌으면 가리지 않은 값을 쓴다")

    def test_틀린_값은_무시하고_이유를_남긴다(self):
        base = ClientConfig(server=ServerSettings(host="keep.example.com", fingerprint=FP))
        out = settings.config_with_env(base, {"MM_SERVER": "a b:99999", "MM_FINGERPRINT": "not a fingerprint"})
        self.assertEqual((out.server.host, out.server.fingerprint), ("keep.example.com", FP))
        self.assertEqual(len(out.problems), 2)
        self.assertIn("MM_SERVER", out.problems[0])
        self.assertIn("MM_FINGERPRINT", out.problems[1])

    def test_기존_문제_목록에_덧붙인다(self):
        out = settings.config_with_env(ClientConfig(problems=("전에 있던 문제",)), {"MM_SERVER": "!!"})
        self.assertEqual(out.problems[0], "전에 있던 문제")
        self.assertEqual(len(out.problems), 2)

    def test_TLS_없는_설정이_외부_주소로_덮이지_않는다(self):
        base = ClientConfig(server=ServerSettings(host="127.0.0.1", tls=False))
        out = settings.config_with_env(base, {"MM_SERVER": "203.0.113.5"})
        self.assertEqual(out.server.host, "127.0.0.1")
        self.assertEqual(len(out.problems), 1)

    def test_저장하지_않는다(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "client.json")
            settings.config_with_env(ClientConfig(), {"MM_SERVER": "example.com"})
            self.assertFalse(os.path.exists(path))

    def test_환경변수를_넘기지_않으면_진짜_환경을_읽는다(self):
        old = {k: os.environ.get(k) for k in ("MM_SERVER", "MM_FINGERPRINT")}
        os.environ["MM_SERVER"] = "env.example.com:8000"
        try:
            self.assertEqual(settings.config_with_env(ClientConfig()).server.address, "env.example.com:8000")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "sub", "client.json")

    def write(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_파일이_없으면_기본값(self):
        c = load_config(self.path)
        self.assertEqual((c.server, c.last_id, c.problems), (ServerSettings(), "", ()))

    def test_저장하고_읽는다(self):
        c = ClientConfig(server=ServerSettings(host="203.0.113.5", port=7000, fingerprint=FP), last_id="alice_1")
        save_config(c, self.path)
        back = load_config(self.path)
        self.assertEqual((back.server, back.last_id, back.problems), (c.server, "alice_1", ()))

    def test_저장한_파일에는_비밀번호가_없다(self):
        save_config(ClientConfig(server=ServerSettings(host="h"), last_id="alice_1"), self.path)
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(set(raw), {"server", "last_id"})
        self.assertEqual(set(raw["server"]), {"host_enc", "port_enc", "fingerprint_enc", "tls"}, "서버 주소와 포트와 지문은 가려서 쓴다")
        self.assertNotIn("password", json.dumps(raw).lower())

    def test_저장한_파일에_서버_주소가_그대로_보이지_않는다(self):
        for host in ("203.0.113.5", "game.example.com", "2001:db8::1"):
            with self.subTest(host=host):
                save_config(ClientConfig(server=ServerSettings(host=host, port=7000, fingerprint=FP), last_id="alice_1"), self.path)
                with open(self.path, encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn(host, text)
                self.assertNotIn("\"host\"", text)
                back = load_config(self.path)
                self.assertEqual((back.server.host, back.server.port, back.problems), (host, 7000, ()))

    def test_저장한_파일에_인증서_지문이_그대로_보이지_않는다(self):
        for host in ("203.0.113.5", "game.example.com"):
            with self.subTest(host=host):
                save_config(ClientConfig(server=ServerSettings(host=host, port=7000, fingerprint=FP), last_id="alice_1"), self.path)
                with open(self.path, encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn(FP, text)
                self.assertNotIn(FP[:12], text)
                self.assertNotIn("\"fingerprint\"", text)
                back = load_config(self.path)
                self.assertEqual((back.server.fingerprint, back.problems), (FP, ()), "읽으면 원래 지문이 나온다")

    def test_저장한_파일에_서버_포트가_그대로_보이지_않는다(self):
        for port in (7979, 7000, 443):
            with self.subTest(port=port):
                save_config(ClientConfig(server=ServerSettings(host="game.example.com", port=port, fingerprint=FP), last_id="alice_1"), self.path)
                with open(self.path, encoding="utf-8") as f:
                    text = f.read()
                self.assertNotIn('"port"', text, "평문 포트 항목이 없다")
                self.assertIn('"port_enc"', text)
                back = load_config(self.path)
                self.assertEqual((back.server.port, back.problems), (port, ()), "읽으면 원래 포트가 나온다")

    def test_같은_PC의_개발용_서버_주소는_가리지_않는다(self):
        save_config(ClientConfig(server=ServerSettings(host="127.0.0.1", tls=False)), self.path)
        with open(self.path, encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["server"]["host"], "127.0.0.1")
        self.assertNotIn("host_enc", raw["server"])
        self.assertEqual(raw["server"]["port"], 7979, "루프백 개발 서버는 포트도 숨길 것이 없다")
        self.assertNotIn("port_enc", raw["server"])

    def test_옛_설정의_평문_포트도_읽고_다시_저장하면_가려진다(self):
        self.write(json.dumps({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server.port, c.problems), (7000, ()))
        save_config(c, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn('"port"', f.read())

    def test_가린_포트와_평문_포트가_함께_있으면_가린_쪽을_따른다(self):
        from common import addrcode
        self.write(json.dumps({"server": {"host": "h", "port": 1111, "port_enc": addrcode.encode("2222")}}))
        self.assertEqual(load_config(self.path).server.port, 2222)

    def test_가린_포트가_깨졌으면_기본_포트로_두고_이유를_알린다(self):
        from common import addrcode
        for bad in ("mm1.%%%", addrcode.encode("포트가 아니다")):
            with self.subTest(bad=bad[:8]):
                self.write(json.dumps({"server": {"host": "h", "port_enc": bad}, "last_id": "bob_2"}))
                c = load_config(self.path)
                self.assertEqual((c.server.host, c.server.port, c.last_id), ("h", settings.DEFAULT_PORT, "bob_2"), "주소는 살리고 포트만 기본값")
                self.assertEqual(len(c.problems), 1)
                self.assertIn("포트", c.problems[0])
                self.assertNotIn("%%%", c.problems[0], "깨진 값을 문구에 넣지 않는다")

    def test_범위를_벗어난_가린_포트는_서버_설정을_무시하고_이유를_알린다(self):
        from common import addrcode
        self.write(json.dumps({"server": {"host": "h", "port_enc": addrcode.encode("99999999")}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server, c.last_id), (ServerSettings(), "bob_2"))
        self.assertEqual(len(c.problems), 1)
        self.assertIn("포트", c.problems[0])

    def test_옛_설정의_평문_지문도_읽고_다시_저장하면_가려진다(self):
        self.write(json.dumps({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server.fingerprint, c.problems), (FP, ()))
        save_config(c, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn(FP, f.read())

    def test_가린_지문과_평문_지문이_함께_있으면_가린_쪽을_따른다(self):
        from common import addrcode
        other = "ab" * 32
        self.write(json.dumps({"server": {"host": "h", "fingerprint": other, "fingerprint_enc": addrcode.encode(FP), "port": 7000}}))
        self.assertEqual(load_config(self.path).server.fingerprint, FP)

    def test_가린_지문이_깨졌으면_기본_지문으로_두고_이유를_알린다(self):
        self.write(json.dumps({"server": {"host": "h", "fingerprint_enc": "mm1.%%%", "port": 7000}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server.host, c.server.fingerprint, c.last_id), ("h", settings.DEFAULT_FINGERPRINT, "bob_2"))
        self.assertEqual(len(c.problems), 1)
        self.assertIn("지문", c.problems[0])
        self.assertNotIn("%%%", c.problems[0], "깨진 값을 문구에 넣지 않는다")

    def test_지문도_가려야_하는지는_서버_주소와_같은_기준이다(self):
        self.assertFalse(ServerSettings().hidden)
        self.assertFalse(ServerSettings(host="127.0.0.1", tls=False).hidden)
        self.assertTrue(ServerSettings(host="game.example.com").hidden)

    def test_옛_설정의_평문_주소도_읽고_다시_저장하면_가려진다(self):
        self.write(json.dumps({"server": {"host": "203.0.113.5", "port": 7000, "fingerprint": FP, "tls": True}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server.host, c.problems), ("203.0.113.5", ()))
        save_config(c, self.path)
        with open(self.path, encoding="utf-8") as f:
            self.assertNotIn("203.0.113.5", f.read())

    def test_가린_주소와_평문_주소가_함께_있으면_가린_쪽을_따른다(self):
        from common import addrcode
        self.write(json.dumps({"server": {"host": "old.example.com", "host_enc": addrcode.encode("new.example.com"), "port": 7000}}))
        self.assertEqual(load_config(self.path).server.host, "new.example.com")

    def test_가린_주소가_깨졌으면_주소만_무시하고_이유를_알린다(self):
        self.write(json.dumps({"server": {"host_enc": "mm1.%%%", "port": 7000, "fingerprint": FP}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server.host, c.last_id), ("", "bob_2"))
        self.assertEqual(len(c.problems), 1)
        self.assertNotIn("%%%", c.problems[0], "깨진 값을 문구에 넣지 않는다")

    def test_서버_주소는_가려야_하는지_알려_준다(self):
        self.assertFalse(ServerSettings().hidden, "아직 정하지 않았으면 숨길 것이 없다")
        self.assertFalse(ServerSettings(host="127.0.0.1", tls=False).hidden)
        self.assertFalse(ServerSettings(host="localhost").hidden)
        self.assertTrue(ServerSettings(host="203.0.113.5").hidden)
        self.assertTrue(ServerSettings(host="game.example.com").hidden)

    def test_저장은_임시_파일을_남기지_않는다(self):
        save_config(ClientConfig(), self.path)
        save_config(ClientConfig(last_id="x"), self.path)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["client.json"])

    def test_깨진_JSON은_기본값과_이유(self):
        self.write("{ not json")
        c = load_config(self.path)
        self.assertEqual((c.server, c.last_id), (ServerSettings(), ""))
        self.assertEqual(len(c.problems), 1)

    def test_최상위가_객체가_아니면_기본값과_이유(self):
        self.write("[1, 2]")
        self.assertEqual(len(load_config(self.path).problems), 1)

    def test_틀린_서버_설정은_무시하고_아이디는_살린다(self):
        self.write(json.dumps({"server": {"host": "h", "fingerprint": "nope"}, "last_id": "bob_2"}))
        c = load_config(self.path)
        self.assertEqual((c.server, c.last_id), (ServerSettings(), "bob_2"))
        self.assertEqual(len(c.problems), 1)
        self.assertIn("지문", c.problems[0])

    def test_TLS_없이_외부_주소는_무시된다(self):
        self.write(json.dumps({"server": {"host": "203.0.113.5", "tls": False}}))
        c = load_config(self.path)
        self.assertTrue(c.server.tls)
        self.assertEqual(len(c.problems), 1)

    def test_일부만_있으면_나머지는_기본값(self):
        self.write(json.dumps({"server": {"host": "h"}}))
        c = load_config(self.path)
        self.assertEqual((c.server.host, c.server.port, c.server.fingerprint, c.server.tls),
                         ("h", 7979, settings.DEFAULT_FINGERPRINT, True))

    def test_이상한_아이디_값은_지운다(self):
        for v in (5, None, ["a"], "x" * 100):
            with self.subTest(v=v):
                self.write(json.dumps({"last_id": v}))
                self.assertEqual(load_config(self.path).last_id, "")

    def test_서버_설정_형식이_틀리면_이유를_알린다(self):
        self.write(json.dumps({"server": "h"}))
        self.assertEqual(len(load_config(self.path).problems), 1)

    def test_설정_폴더(self):
        old = os.environ.get("MACHINEMUSUME_CONFIG_DIR")
        os.environ["MACHINEMUSUME_CONFIG_DIR"] = self.tmp.name
        try:
            self.assertEqual(settings.config_path(), os.path.join(self.tmp.name, "client.json"))
        finally:
            if old is None:
                del os.environ["MACHINEMUSUME_CONFIG_DIR"]
            else:
                os.environ["MACHINEMUSUME_CONFIG_DIR"] = old
        self.assertTrue(settings.config_path().endswith("client.json"))


if __name__ == "__main__":
    unittest.main()
