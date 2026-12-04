"""DuckDNS 갱신(server/deploy/duckdns-update.sh)의 시험. 진짜 curl 로 **로컬 가짜 DuckDNS 서버**에 요청한다(인터넷에 나가지 않는다).
성공(UPDATED, NOCHANGE), 거절(KO), 서버가 없음, 설정 오류, 이름과 토큰과 IP 가 출력에 없음, 토큰이 명령행 인자로 새지 않음, 서비스와 타이머 파일.
실행: python3 -m unittest discover -s server   (bash 와 curl 이 필요하다)
"""
import http.server
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(ROOT, "server", "deploy")
SCRIPT = os.path.join(DEPLOY, "duckdns-update.sh")
NEEDS_TOOLS = unittest.skipUnless(shutil.which("bash") and shutil.which("curl") and os.name != "nt", "bash 와 curl 이 필요함")

DOMAIN = "testname123"
TOKEN = "11111111-2222-3333-4444-555555555555"


class FakeDuckDNS:
    """요청을 기록하고 정해 둔 본문으로 답하는 로컬 서버."""

    def __init__(self, body="OK\n203.0.113.7\n\nUPDATED", status=200):
        self.body, self.status, self.requests = body, status, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append(self.path)
                data = outer.body.encode()
                self.send_response(outer.status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/update"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@NEEDS_TOOLS
class UpdateScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = os.path.join(self.tmp.name, "duckdns.env")
        self.write_conf(f"DUCKDNS_DOMAIN={DOMAIN}\nDUCKDNS_TOKEN={TOKEN}\n")

    def write_conf(self, text):
        with open(self.conf, "w", encoding="utf-8", newline="") as f:
            f.write(text)

    def run_script(self, url=None, conf=None, env_extra=None):
        env = {"PATH": os.environ["PATH"], "DUCKDNS_ENV_FILE": conf or self.conf}
        if url:
            env["DUCKDNS_URL"] = url
        env.update(env_extra or {})
        return subprocess.run(["bash", SCRIPT], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)

    def server(self, **kw):
        srv = FakeDuckDNS(**kw)
        self.addCleanup(srv.close)
        return srv

    def assertNoSecrets(self, r):
        for text in (r.stdout, r.stderr):
            for secret in (DOMAIN, TOKEN, "203.0.113.7"):
                self.assertNotIn(secret, text, "이름, 토큰, IP 는 출력하지 않는다")

    def test_갱신하면_이름과_토큰을_보내고_ip_는_비워_DuckDNS_가_정하게_한다(self):
        srv = self.server()
        r = self.run_script(srv.url)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("갱신함", r.stdout)
        self.assertEqual(len(srv.requests), 1)
        parsed = urlparse(srv.requests[0])
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(parsed.path, "/update")
        self.assertEqual((query["domains"], query["token"], query["ip"], query["verbose"]), ([DOMAIN], [TOKEN], [""], ["true"]))
        self.assertNoSecrets(r)

    def test_변경이_없으면_그렇게_알린다(self):
        r = self.run_script(self.server(body="OK\n203.0.113.7\n\nNOCHANGE").url)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("변경 없음", r.stdout)
        self.assertNoSecrets(r)

    def test_상세_응답이_아닌_OK_도_성공이다(self):
        r = self.run_script(self.server(body="OK").url)
        self.assertEqual((r.returncode, "갱신 OK" in r.stdout), (0, True))

    def test_KO_는_실패이고_이름과_토큰을_적지_않는다(self):
        r = self.run_script(self.server(body="KO").url)
        self.assertEqual(r.returncode, 1)
        self.assertIn("KO", r.stderr)
        self.assertNoSecrets(r)

    def test_서버_오류와_연결_실패는_실패이고_다음_주기에_다시_한다(self):
        self.assertEqual(self.run_script(self.server(body="x", status=503).url).returncode, 1)
        srv = FakeDuckDNS()
        url = srv.url
        srv.close()                                           # 아무도 듣지 않는 포트
        r = self.run_script(url)
        self.assertEqual(r.returncode, 1)
        self.assertNoSecrets(r)

    def test_설정_오류는_종료_코드_2_이고_값을_출력하지_않는다(self):
        bad_confs = {
            "파일 없음": None,
            "이름 없음": f"DUCKDNS_TOKEN={TOKEN}\n",
            "토큰 없음": f"DUCKDNS_DOMAIN={DOMAIN}\n",
            "이름에 대문자와 기호": f"DUCKDNS_DOMAIN=Bad_Name!\nDUCKDNS_TOKEN={TOKEN}\n",
            "토큰이 짧음": f"DUCKDNS_DOMAIN={DOMAIN}\nDUCKDNS_TOKEN=abc\n",
            "토큰에 따옴표나 줄바꿈 속임수": f"DUCKDNS_DOMAIN={DOMAIN}\nDUCKDNS_TOKEN={TOKEN}%0Aevil&x=1\n",
        }
        srv = self.server()
        for label, text in bad_confs.items():
            with self.subTest(label):
                if text is None:
                    r = self.run_script(srv.url, conf=os.path.join(self.tmp.name, "없음.env"))
                else:
                    self.write_conf(text)
                    r = self.run_script(srv.url)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertNoSecrets(r)
        self.assertEqual(srv.requests, [], "설정이 잘못됐으면 요청을 보내지 않는다")

    def test_전체_주소_따옴표_CRLF_도_받는다(self):
        self.write_conf(f'DUCKDNS_DOMAIN="{DOMAIN}.duckdns.org"\r\nDUCKDNS_TOKEN=\'{TOKEN}\'\r\n')
        srv = self.server()
        r = self.run_script(srv.url)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(parse_qs(urlparse(srv.requests[0]).query)["domains"], [DOMAIN])

    def test_systemd_자격_증명_폴더에서도_설정을_읽는다(self):
        cred_dir = os.path.join(self.tmp.name, "cred")
        os.mkdir(cred_dir)
        os.replace(self.conf, os.path.join(cred_dir, "duckdns"))
        srv = self.server()
        env = {"PATH": os.environ["PATH"], "CREDENTIALS_DIRECTORY": cred_dir, "DUCKDNS_URL": srv.url}
        r = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_토큰은_curl_의_명령행_인자로_넘기지_않는다(self):
        """ps 로 다른 사용자에게 보이면 안 된다. 가짜 curl 이 받은 인자와 표준입력을 기록해서 확인한다."""
        stub_dir = os.path.join(self.tmp.name, "bin")
        os.mkdir(stub_dir)
        log = os.path.join(self.tmp.name, "curl.log")
        stub = os.path.join(stub_dir, "curl")
        with open(stub, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/bash\nprintf "%s\\n" "$@" > {log}.args\ncat > {log}.stdin\nprintf "OK\\n\\n\\nNOCHANGE"\n')
        os.chmod(stub, os.stat(stub).st_mode | stat.S_IXUSR)
        r = self.run_script("http://127.0.0.1:9/update", env_extra={"PATH": stub_dir + os.pathsep + os.environ["PATH"]})
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(log + ".args", encoding="utf-8") as f:
            args = f.read()
        with open(log + ".stdin", encoding="utf-8") as f:
            stdin = f.read()
        self.assertNotIn(TOKEN, args)
        self.assertNotIn(DOMAIN, args)
        self.assertIn(TOKEN, stdin)                                   # 표준입력(curl 설정)으로만 간다
        self.assertIn("-4", args.split())                             # 공인 IPv4 를 등록하려고 IPv4 로 접속한다


class UnitFileTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(DEPLOY, name), encoding="utf-8") as f:
            return f.read()

    def test_서비스는_설정_파일이_있을_때만_돌고_자격_증명으로_읽는다(self):
        unit = self.read("machinemusume-duckdns.service")
        self.assertIn("\nConditionPathExists=/etc/machinemusume/duckdns.env\n", unit)
        self.assertIn("\nLoadCredential=duckdns:/etc/machinemusume/duckdns.env\n", unit)
        self.assertIn("\nDynamicUser=yes\n", unit)
        self.assertIn("\nType=oneshot\n", unit)
        self.assertIn("/server/deploy/duckdns-update.sh", unit)
        self.assertNotIn("TOKEN", unit)                               # 이름과 토큰은 유닛에 없다

    def test_타이머는_5분마다이다(self):
        timer = self.read("machinemusume-duckdns.timer")
        self.assertIn("\nOnCalendar=*:0/5\n", timer)
        self.assertIn("\nWantedBy=timers.target\n", timer)

    def test_배포_스크립트는_설정_파일이_있을_때만_타이머를_켜고_실패해도_배포를_실패로_치지_않는다(self):
        deploy = self.read("deploy.sh")
        self.assertIn("/etc/machinemusume/duckdns.env", deploy)
        self.assertIn('systemctl enable --now "$DDNS.timer"', deploy)
        block = deploy[deploy.index("DDNS=machinemusume-duckdns"):]
        self.assertTrue(block.rstrip().endswith("exit $status"))      # 상태는 서비스(로비, 워커)만 정한다
        self.assertNotIn("status=1", block)

    @unittest.skipUnless(os.access(SCRIPT, os.X_OK), "실행 권한")
    def test_스크립트는_실행_가능하다(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
