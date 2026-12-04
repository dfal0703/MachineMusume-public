"""포트 매핑 점검(server/deploy/portmap-keeper.py)의 시험. **로컬 가짜 공유기**(UPnP SOAP)에 요청한다(진짜 공유기와 인터넷에 닿지 않는다).
매핑 없음/옛 주소/맞음/꺼짐/다른 내부 포트, 확인만(--check), 공유기 오류와 없음, 외부 IP 를 묻지 않음, 설명 문서 읽기, 게이트웨이 읽기, 서비스와 타이머 파일, deploy.sh 연결.
실행: python3 -m unittest discover -s server
"""
import contextlib
import http.server
import importlib.util
import io
import os
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(ROOT, "server", "deploy")
SPEC = importlib.util.spec_from_file_location("portmap_keeper", os.path.join(DEPLOY, "portmap-keeper.py"))
keeper = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(keeper)

SERVICE = "urn:schemas-upnp-org:service:WANIPConnection:1"
MINE, OLD = "192.168.0.101", "192.168.0.111"


class FakeRouter:
    """UPnP SOAP 몇 가지만 흉내 낸다. 매핑은 {(프로토콜, 외부 포트): {...}}, 받은 동작은 actions 에 기록한다."""

    def __init__(self):
        self.mappings, self.actions, self.fail = {}, [], {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                action = self.headers["SOAPAction"].strip('"').split("#")[1]
                field = lambda n: (__import__("re").search(rf"<{n}>(.*?)</{n}>", body, __import__("re").S) or [None, ""])[1]
                outer.actions.append(action)
                if action in outer.fail:
                    return self.reply(500, fault(outer.fail[action]))
                key = (field("NewProtocol"), field("NewExternalPort"))
                if action == "GetSpecificPortMappingEntry":
                    m = outer.mappings.get(key)
                    if not m:
                        return self.reply(500, fault(714))
                    return self.reply(200, f"<NewInternalPort>{m['port']}</NewInternalPort><NewInternalClient>{m['client']}</NewInternalClient><NewEnabled>{m['enabled']}</NewEnabled>")
                if action == "DeletePortMapping":
                    if key not in outer.mappings:
                        return self.reply(500, fault(714))
                    del outer.mappings[key]
                    return self.reply(200, "")
                if action == "AddPortMapping":
                    if key in outer.mappings:
                        return self.reply(500, fault(718))
                    outer.mappings[key] = {"port": field("NewInternalPort"), "client": field("NewInternalClient"), "enabled": field("NewEnabled"), "desc": field("NewPortMappingDescription"), "lease": field("NewLeaseDuration")}
                    return self.reply(200, "")
                return self.reply(500, fault(401))

            def reply(self, status, inner):
                data = f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>{inner}</s:Body></s:Envelope>'.encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        def fault(code):
            return f"<s:Fault><detail><UPnPError><errorCode>{code}</errorCode></UPnPError></detail></s:Fault>"

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/ctl"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def run_keeper(router, *extra, ip=MINE, port=7979):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = keeper.main(["--control-url", router.url, "--local-ip", ip, "--port", str(port), *extra])
    return rc, out.getvalue()


class KeeperTests(unittest.TestCase):
    def setUp(self):
        self.router = FakeRouter()
        self.addCleanup(self.router.close)

    def mapping(self, port="7979"):
        return self.router.mappings.get(("TCP", port))

    def test_매핑이_없으면_등록한다(self):
        rc, out = run_keeper(self.router)
        self.assertEqual(rc, 0)
        m = self.mapping()
        self.assertEqual((m["client"], m["port"], m["enabled"], m["desc"], m["lease"]), (MINE, "7979", "1", "machinemusume", "0"))
        self.assertIn("다시 등록", out)
        self.assertIn("매핑이 없다", out)

    def test_옛_내부_주소를_가리키면_고친다(self):
        self.router.mappings[("TCP", "7979")] = {"port": "7979", "client": OLD, "enabled": "1", "desc": "machinemusume", "lease": "0"}
        rc, out = run_keeper(self.router)
        self.assertEqual(rc, 0)
        self.assertEqual(self.mapping()["client"], MINE)
        self.assertIn("DeletePortMapping", self.router.actions)
        self.assertIn(OLD, out)                                   # 사설망 주소는 이유로 남긴다

    def test_맞으면_아무것도_하지_않고_조용하다(self):
        self.router.mappings[("TCP", "7979")] = {"port": "7979", "client": MINE, "enabled": "1", "desc": "x", "lease": "0"}
        rc, out = run_keeper(self.router)
        self.assertEqual((rc, out), (0, ""))
        self.assertEqual(self.router.actions, ["GetSpecificPortMappingEntry"])

    def test_꺼져_있거나_내부_포트가_다르면_고친다(self):
        for field, value in (("enabled", "0"), ("port", "8000")):
            with self.subTest(field=field):
                self.router.mappings[("TCP", "7979")] = {"port": "7979", "client": MINE, "enabled": "1", "desc": "x", "lease": "0", field: value}
                rc, _ = run_keeper(self.router)
                self.assertEqual(rc, 0)
                self.assertEqual((self.mapping()["port"], self.mapping()["enabled"], self.mapping()["client"]), ("7979", "1", MINE))

    def test_확인만_하면_고치지_않는다(self):
        self.router.mappings[("TCP", "7979")] = {"port": "7979", "client": OLD, "enabled": "1", "desc": "x", "lease": "0"}
        rc, out = run_keeper(self.router, "--check")
        self.assertEqual(rc, 3)
        self.assertEqual(self.mapping()["client"], OLD)
        self.assertNotIn("AddPortMapping", self.router.actions)
        self.assertEqual(run_keeper(FakeRouter_with(self, {("TCP", "7979"): {"port": "7979", "client": MINE, "enabled": "1", "desc": "x", "lease": "0"}}), "--check")[0], 0)

    def test_다른_포트와_UDP_매핑은_건드리지_않는다(self):
        self.router.mappings[("UDP", "7878")] = {"port": "7878", "client": OLD, "enabled": "1", "desc": "chess", "lease": "0"}
        self.router.mappings[("TCP", "8080")] = {"port": "8080", "client": OLD, "enabled": "1", "desc": "other", "lease": "0"}
        run_keeper(self.router)
        self.assertEqual(self.router.mappings[("UDP", "7878")]["client"], OLD)
        self.assertEqual(self.router.mappings[("TCP", "8080")]["client"], OLD)
        self.assertEqual(self.mapping()["client"], MINE)

    def test_공유기가_등록을_거절하면_실패로_알린다(self):
        self.router.fail["AddPortMapping"] = 501
        rc, out = run_keeper(self.router)
        self.assertEqual(rc, 1)
        self.assertIn("실패", out)
        self.assertIn("AddPortMapping", out)

    def test_공유기에_닿지_않으면_실패로_알린다(self):
        self.router.close()
        rc, out = run_keeper(self.router)
        self.assertEqual(rc, 1)
        self.assertIn("실패", out)

    def test_외부_IP_는_묻지_않는다(self):
        run_keeper(self.router)
        self.assertNotIn("GetExternalIPAddress", self.router.actions)

    def test_잘못된_포트(self):
        rc, _ = run_keeper(self.router, port=0)
        self.assertEqual(rc, 2)


def FakeRouter_with(case, mappings):
    router = FakeRouter()
    case.addCleanup(router.close)
    router.mappings.update(mappings)
    return router


DESCRIPTION_XML = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:1</deviceType>
<deviceList><device><deviceType>urn:schemas-upnp-org:device:WANDevice:1</deviceType><deviceList><device>
<deviceType>urn:schemas-upnp-org:device:WANConnectionDevice:1</deviceType><serviceList>
<service><serviceType>urn:schemas-upnp-org:service:WANPPPConnection:1</serviceType><controlURL>/ppp</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType><controlURL>/upnp/control/WANIPConn1</controlURL></service>
</serviceList></device></deviceList></device></deviceList></device></root>"""


class DiscoveryTests(unittest.TestCase):
    def test_설명_문서에서_제어_주소를_찾는다_상대_주소는_문서_주소_기준(self):
        url, stype = keeper.parse_description(DESCRIPTION_XML, "http://192.168.0.1:1900/rootDesc.xml")
        self.assertEqual((url, stype), ("http://192.168.0.1:1900/upnp/control/WANIPConn1", "urn:schemas-upnp-org:service:WANIPConnection:1"))   # WANIPConnection 이 먼저

    def test_URLBase_가_있으면_그_기준(self):
        xml = DESCRIPTION_XML.replace("<device>", "<URLBase>http://192.168.0.1:5000/</URLBase><device>", 1)
        self.assertEqual(keeper.parse_description(xml, "http://192.168.0.1:1900/x.xml")[0], "http://192.168.0.1:5000/upnp/control/WANIPConn1")

    def test_서비스가_없거나_문서가_깨졌으면_오류(self):
        for xml in ("<root><device/></root>", "<root", ""):
            with self.assertRaises(keeper.KeeperError):
                keeper.parse_description(xml, "http://192.168.0.1/x.xml")

    def test_기본_게이트웨이_읽기(self):
        route = ("Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
                 "enp1s0\t00000000\t0100A8C0\t0003\t0\t0\t1024\t00000000\t0\t0\t0\n"
                 "enp1s0\t0000A8C0\t00000000\t0001\t0\t0\t1024\t00FFFFFF\t0\t0\t0\n")
        self.assertEqual(keeper.default_gateway(route), "192.168.0.1")
        self.assertIsNone(keeper.default_gateway("Iface\tDestination\tGateway\tFlags\n"))


class FilesTests(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(DEPLOY, name), encoding="utf-8") as f:
            return f.read()

    def test_서비스는_격리되고_쓰지_않는다(self):
        text = self.read("machinemusume-portmap.service")
        for needle in ("Type=oneshot", "DynamicUser=yes", "ProtectSystem=strict", "NoNewPrivileges=yes", "CapabilityBoundingSet=", "MemoryDenyWriteExecute=yes",
                       "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX", "portmap-keeper.py"):
            self.assertIn(needle, text)
        self.assertNotIn("ReadWritePaths", text)

    def test_타이머는_2분마다(self):
        text = self.read("machinemusume-portmap.timer")
        self.assertIn("OnUnitInactiveSec=2min", text)
        self.assertIn("WantedBy=timers.target", text)

    def test_deploy_sh_가_타이머를_켠다(self):
        text = self.read("deploy.sh")
        self.assertIn("machinemusume-portmap", text)
        self.assertIn('enable --now "$PMAP.timer"', text)


if __name__ == "__main__":
    unittest.main()
