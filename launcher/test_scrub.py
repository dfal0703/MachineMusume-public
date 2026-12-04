"""scrub.py 시험(옛 서버 IP 청소). 실행: python3 -m unittest discover -s launcher
시험은 임시 폴더만 쓴다(진짜 설정 폴더를 건드리지 않는다)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from common import addrcode  # noqa: E402
from launcher import __main__ as launcher_main, scrub  # noqa: E402

OLD = "8.8.4.4"          # 옛 서버 IP 라고 치는 공인 IP 모양의 값(시험용)
DOMAIN = "mm-example.duckdns.org"


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def read(path):
    with open(path, "r", encoding="utf-8", newline="") as f:           # 줄바꿈(\r\n)을 바꾸지 않고 그대로 읽는다
        return f.read()


class IsPreviousIpTests(unittest.TestCase):
    def test_공인_IP_모양만_옛_IP_로_본다(self):
        for host in ("8.8.4.4", "9.9.9.9", "203.0.113.5", "[8.8.4.4]", "2001:db8::1", "[2606:4700::1111]"):
            self.assertTrue(scrub.is_previous_ip(host), host)
        for host in ("example.com", "mm-x.duckdns.org", "localhost", "127.0.0.1", "0.0.0.0", "10.1.2.3", "172.16.0.1", "172.31.255.1", "192.168.0.111",
                     "169.254.1.1", "100.64.0.1", "224.0.0.1", "255.255.255.255", "999.1.1.1", "1.2.3", "::1", "::", "fe80::1", "fd00::1", "", None, 5):
            self.assertFalse(scrub.is_previous_ip(host), repr(host))
        self.assertTrue(scrub.is_previous_ip("172.15.0.1") and scrub.is_previous_ip("172.32.0.1"))     # 사설망 경계 바깥

    def test_서버_주소_글(self):
        for text in (OLD, OLD + ":7979", "[2001:db8::1]:7979", " " + OLD + " "):
            self.assertTrue(scrub.is_previous_server(text), text)
        for text in (DOMAIN, DOMAIN + ":7979", "127.0.0.1:7979", "192.168.0.5:7979", "", None):
            self.assertFalse(scrub.is_previous_server(text), repr(text))

    def test_글_속의_IP_를_가린다(self):
        self.assertEqual(scrub.mask_ips(f"서버 {OLD}:7979 에 접속, 또 {OLD}, 로컬 127.0.0.1:7979, 사설 192.168.0.1, 버전 v1.2.3"),
                         f"서버 {scrub.MASK} 에 접속, 또 {scrub.MASK}, 로컬 127.0.0.1:7979, 사설 192.168.0.1, 버전 v1.2.3")
        self.assertEqual(scrub.mask_ips("1.2.3.4.5 와 x8.8.4.4"), "1.2.3.4.5 와 x8.8.4.4")       # 더 긴 숫자열, 낱말에 붙은 것은 IP 가 아니다


class CleanFilesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = self._tmp.name

    def p(self, name):
        return os.path.join(self.d, name)

    def test_launcher_json_은_옛_IP_항목만_지운다(self):
        write(self.p("launcher.json"), json.dumps({"server": OLD + ":7979", "fingerprint": "ab" * 32, "tls": True, "install_dir": "/x"}))
        done = scrub.clean([self.d])
        self.assertEqual(done, [("launcher.json", "옛 서버 주소 항목을 지웠습니다")])
        data = json.loads(read(self.p("launcher.json")))
        self.assertEqual(data, {"fingerprint": "ab" * 32, "tls": True, "install_dir": "/x"})
        self.assertNotIn(OLD, read(self.p("launcher.json")))

    def test_도메인과_루프백_서버는_그대로_둔다(self):
        for server in (DOMAIN + ":7979", "127.0.0.1:7979", "192.168.0.5:7979"):
            text = json.dumps({"server": server, "tls": True})
            write(self.p("launcher.json"), text)
            self.assertEqual(scrub.clean([self.d]), [], server)
            self.assertEqual(read(self.p("launcher.json")), text)

    def test_client_json_의_평문_host_와_가린_host_enc(self):
        write(self.p("client.json"), json.dumps({"server": {"host": OLD, "port": 7979, "fingerprint": "cd" * 32, "tls": True}, "last_id": "alice"}))
        self.assertEqual([n for n, _ in scrub.clean([self.d])], ["client.json"])
        self.assertEqual(json.loads(read(self.p("client.json"))), {"server": {"port": 7979, "fingerprint": "cd" * 32, "tls": True}, "last_id": "alice"})

        write(self.p("client.json"), json.dumps({"server": {"host_enc": addrcode.encode(OLD + ":7979"), "port": 7979}, "last_id": "bob"}))
        self.assertEqual([n for n, _ in scrub.clean([self.d])], ["client.json"])
        self.assertEqual(json.loads(read(self.p("client.json"))), {"server": {"port": 7979}, "last_id": "bob"})

        keep = json.dumps({"server": {"host_enc": addrcode.encode(DOMAIN), "port": 7979}, "last_id": "carol"})       # 도메인을 가린 것은 그대로
        write(self.p("client.json"), keep)
        self.assertEqual(scrub.clean([self.d]), [])
        self.assertEqual(read(self.p("client.json")), keep)

    def test_server_mm(self):
        write(self.p("server.mm"), addrcode.encode(OLD + ":7979") + "\n")
        self.assertEqual(scrub.clean([self.d]), [("server.mm", "파일을 지웠습니다")])
        self.assertFalse(os.path.exists(self.p("server.mm")))
        for token in (addrcode.encode(DOMAIN + ":7979") + "\n", "mm1.깨진토큰\n", "아무 글\n"):             # 도메인, 못 푸는 것은 그대로
            write(self.p("server.mm"), token)
            self.assertEqual(scrub.clean([self.d]), [])
            self.assertEqual(read(self.p("server.mm")), token)

    def test_로그와_글_파일은_주소만_가린다(self):
        write(self.p("launcher-gui.log"), f"12:00:01 서버 {OLD}:7979 에서 확인\n12:00:02 최신 버전입니다: v0.7.6\r\n")
        write(self.p("notes.txt"), f"접속: {OLD}\n")
        write(self.p("깨진.json"), f'{{"server": "{OLD}:7979",')                       # JSON 이 깨졌으면 글로 본다
        done = dict(scrub.clean([self.d]))
        self.assertEqual(sorted(done), sorted(["launcher-gui.log", "notes.txt", "깨진.json"]))
        self.assertEqual(read(self.p("launcher-gui.log")), f"12:00:01 서버 {scrub.MASK} 에서 확인\n12:00:02 최신 버전입니다: v0.7.6\r\n")
        self.assertEqual(read(self.p("notes.txt")), f"접속: {scrub.MASK}\n")
        self.assertNotIn(OLD, read(self.p("깨진.json")))

    def test_JSON_의_다른_글_속_IP_도_가린다(self):
        write(self.p("client.json"), json.dumps({"last_error": f"{OLD}:7979 연결 실패", "list": [f"a {OLD}"], "n": 3}))
        scrub.clean([self.d])
        data = json.loads(read(self.p("client.json")))
        self.assertEqual(data, {"last_error": f"{scrub.MASK} 연결 실패", "list": [f"a {scrub.MASK}"], "n": 3})

    def test_건드리지_않는_것(self):
        write(self.p("clean.log"), "주소 없음\n")
        before = os.stat(self.p("clean.log")).st_mtime_ns
        with open(self.p("model.bin"), "wb") as f:
            f.write(b"\x00\x01" + OLD.encode() + b"\x00")                               # 글이 아닌 파일
        with open(self.p("big.log"), "w", encoding="utf-8") as f:
            f.write((OLD + "\n") * (scrub.MAX_FILE // 4))                                # 너무 큰 파일
        with open(self.p("latin.log"), "wb") as f:
            f.write(b"\xff\xfe " + OLD.encode())                                         # UTF-8 이 아닌 글
        os.mkdir(self.p("app"))
        write(os.path.join(self.p("app"), "inner.log"), OLD)                              # 하위 폴더
        outside = os.path.join(self.d, "outside_target.txt")
        write(outside, OLD)
        os.mkdir(self.p("sub"))
        try:
            os.symlink(outside, self.p("link.txt"))                                       # 링크
            linked = True
        except (OSError, NotImplementedError):
            linked = False
        # 링크가 가리키는 파일 자체는 일반 파일이라 가려지지만, 링크 이름으로는 건드리지 않는다
        done = [n for n, _ in scrub.clean([self.d])]
        self.assertEqual(done, ["outside_target.txt"])
        self.assertEqual(os.stat(self.p("clean.log")).st_mtime_ns, before)
        with open(self.p("model.bin"), "rb") as f:
            self.assertIn(OLD.encode(), f.read())
        self.assertIn(OLD, read(self.p("big.log")))
        self.assertIn(OLD, read(os.path.join(self.p("app"), "inner.log")))
        if linked:
            self.assertTrue(os.path.islink(self.p("link.txt")))

    def test_없는_폴더와_오류는_조용히_넘어간다(self):
        self.assertEqual(scrub.clean([os.path.join(self.d, "없음")]), [])
        write(self.p("a.log"), OLD)
        with mock.patch.object(scrub, "_write_text", return_value=False):
            self.assertEqual(scrub.clean([self.d]), [])                                    # 못 고치면 건너뛴다
        self.assertEqual(read(self.p("a.log")), OLD)

    def test_결과에는_주소가_없다(self):
        write(self.p("launcher.json"), json.dumps({"server": OLD + ":7979"}))
        write(self.p("x.log"), OLD)
        write(self.p("server.mm"), addrcode.encode(OLD))
        lines = []
        done = scrub.clean_previous_ip(self.d, config_dir_given=True, out=lines.append)
        self.assertEqual(len(done), 3)
        self.assertEqual(len(lines), 1)
        self.assertNotIn(OLD, lines[0] + repr(done))
        self.assertIn("launcher.json", lines[0])


class RunHookTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.launcher_dir = os.path.join(self._tmp.name, "launcher")
        self.client_dir = os.path.join(self._tmp.name, "client")
        os.makedirs(self.launcher_dir)
        os.makedirs(self.client_dir)
        write(os.path.join(self.launcher_dir, "launcher.json"), json.dumps({"server": OLD + ":7979", "tls": True}))
        write(os.path.join(self.client_dir, "client.json"), json.dumps({"server": {"host": OLD, "port": 7979}, "last_id": "alice"}))

    def run_launcher(self, argv, env):
        lines = []

        def ask(prompt):
            raise EOFError
        with mock.patch.dict(os.environ, env, clear=False):
            rc = launcher_main.run(launcher_main.build_parser().parse_args(argv), out=lines.append, ask=ask)
        return rc, lines

    def test_런처_실행이_옛_IP_를_지운다_옛_주소를_쓰지_않는다(self):
        rc, lines = self.run_launcher(["--config-dir", self.launcher_dir], {"MACHINEMUSUME_CONFIG_DIR": self.client_dir})
        self.assertEqual(rc, launcher_main.EXIT_CONFIG)              # 저장된 옛 주소를 쓰지 않으니 서버 주소가 없다
        self.assertEqual(json.loads(read(os.path.join(self.launcher_dir, "launcher.json"))), {"tls": True})
        self.assertEqual(json.loads(read(os.path.join(self.client_dir, "client.json"))), {"server": {"port": 7979}, "last_id": "alice"})
        text = "\n".join(lines)
        self.assertIn("옛 서버 IP 흔적을 지웠습니다", text)
        self.assertNotIn(OLD, text)

    def test_설정_폴더를_바꾼_실행은_진짜_클라이언트_폴더를_건드리지_않는다(self):
        env = {"XDG_CONFIG_HOME": self.client_dir, "APPDATA": self.client_dir}      # 진짜 기본 위치를 임시 폴더로 돌려 둔다
        real = os.path.join(self.client_dir, "machinemusume")
        os.makedirs(real)
        write(os.path.join(real, "client.json"), json.dumps({"server": {"host": OLD}}))
        with mock.patch.dict(os.environ):
            os.environ.pop("MACHINEMUSUME_CONFIG_DIR", None)
            self.run_launcher(["--config-dir", self.launcher_dir], env)
        self.assertIn(OLD, read(os.path.join(real, "client.json")))                  # --config-dir 만 줬으니 그대로
        self.assertNotIn("server", json.loads(read(os.path.join(self.launcher_dir, "launcher.json"))))


if __name__ == "__main__":
    unittest.main()
