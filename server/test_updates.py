"""updates.py 와 Hub 의 업데이트 파일 제공(update_info, update_get) 시험. 소켓 없이 시간을 건너뛰며 본다. 실행: cd server && python3 -m unittest"""
import base64
import hashlib
import json
import os
import tempfile
import unittest

import updates
from hub import Config, Hub, LoginJob, Send  # hub 가 저장소 루트를 import 경로에 넣어 준다
from launcher import ed25519, manifest
from test_hub import FakeAccounts

SECRET = bytes(range(32))
FILES = {"client/__main__.py": b"print('hi')\n", "client/app/Main.qml": "한글\n".encode() * 100, "sim/race.py": os.urandom(5000),
         "sdk/empty.py": b"", "common/wire.py": b"w" * 70000}


def write_tree(root, files=FILES):
    for rel, data in files.items():
        full = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)


def make_signed(root, version="v9.9.9"):
    """root 에 프로그램 파일을 쓰고 서명된 매니페스트를 만든다. (매니페스트 바이트, 서명)."""
    write_tree(root)
    return manifest.sign(manifest.build(root, version, "c0ffee"), SECRET)


def get_all(hub, conn_id, name, now=0.0, length=32768):
    """update_get 을 eof 까지 되풀이해서 이어 붙인 바이트와, 받은 메시지들."""
    data, offset, msgs = b"", 0, []
    while True:
        out = hub.on_message(conn_id, {"type": "update_get", "name": name, "offset": offset, "length": length}, now)
        m = out[0].msg
        msgs.append(m)
        if m["type"] != "update_chunk":
            return None, msgs
        chunk = base64.b64decode(m["data"], validate=True)
        data += chunk
        offset += len(chunk)
        if m["eof"]:
            return data, msgs


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.data, self.sig = make_signed(self.root)
        self.store = updates.UpdateStore(self.data, self.sig, FILES)

    def test_정보(self):
        info = self.store.info()
        self.assertEqual((info["available"], info["version"], info["commit"], info["files"]), (True, "v9.9.9", "c0ffee", len(FILES)))
        self.assertEqual((info["manifest_size"], info["manifest_sha256"], info["signature"]), (len(self.data), hashlib.sha256(self.data).hexdigest(), self.sig))
        self.assertEqual(info["total_size"], sum(len(v) for v in FILES.values()))
        info["version"] = "망가뜨림"
        self.assertEqual(self.store.info()["version"], "v9.9.9")  # 복사본이다

    def test_매니페스트는_서명한_바이트_그대로_내준다(self):
        data, total = self.store.read("manifest", 0, 10 ** 6)
        self.assertEqual((data, total), (self.data, len(self.data)))

    def test_구간으로_읽는다(self):
        data, total = self.store.read("common/wire.py", 69990, 100)
        self.assertEqual((data, total), (b"w" * 10, 70000))
        self.assertEqual(self.store.read("sim/race.py", 0, 7)[0], FILES["sim/race.py"][:7])

    def test_빈_파일은_offset_0_에서_빈_바이트(self):
        self.assertEqual(self.store.read("sdk/empty.py", 0, 100), (b"", 0))

    def test_범위가_틀리면(self):
        for offset, length in ((-1, 10), (5000, 10), (5001, 10), (0, 0), (0, -5)):
            with self.subTest(offset=offset, length=length):
                with self.assertRaises(updates.UpdateReadError) as cm:
                    self.store.read("sim/race.py", offset, length)
                self.assertEqual((cm.exception.code, cm.exception.total), ("bad_range", 5000))

    def test_목록에_없는_이름은_내주지_않는다(self):
        for name in ("server/hub.py", "client/../server/hub.py", "../etc/passwd", "/etc/passwd", "client\\__main__.py", "CLIENT/__MAIN__.PY", "", None, 5, ["manifest"],
                     "manifest.json", "client/", "client"):
            with self.subTest(name=name):
                with self.assertRaises(updates.UpdateReadError) as cm:
                    self.store.read(name, 0, 10)
                self.assertEqual(cm.exception.code, "no_such_file")

    def test_올바르지_않은_묶음은_거절(self):
        unset = object()

        def broken(files=unset, data=unset, sig=unset):
            with self.assertRaises(updates.UpdateError):
                updates.UpdateStore(self.data if data is unset else data, self.sig if sig is unset else sig, FILES if files is unset else files)
        broken(files={**FILES, "client/__main__.py": b"print('evil')\n"})            # 해시가 다르다
        broken(files={**FILES, "client/__main__.py": b"print('hi')"})                 # 크기가 다르다
        broken(files={k: v for k, v in FILES.items() if k != "sim/race.py"})          # 파일이 모자라다
        broken(files={**FILES, "client/extra.py": b"x"})                              # 목록에 없는 파일이 더 있다
        broken(data=b"{}")
        broken(data=b"not json")
        broken(data=json.dumps(json.loads(self.data), indent=2).encode())             # 서명한 표준 형식이 아니다
        broken(sig="")
        broken(sig=None)

    def test_디렉터리에서_읽는다(self):
        update_dir = os.path.join(self.root, "update")
        os.makedirs(update_dir)
        with open(os.path.join(update_dir, "manifest.json"), "wb") as f:
            f.write(self.data)
        with open(os.path.join(update_dir, "manifest.sig"), "w") as f:
            f.write(self.sig + "\n")
        store = updates.UpdateStore.load(update_dir, self.root)
        self.assertEqual(store.read("sim/race.py", 0, 10 ** 6)[0], FILES["sim/race.py"])
        self.assertEqual(store.version, "v9.9.9")

    def test_묶음이_없으면_None_이고_깨졌으면_오류(self):
        self.assertIsNone(updates.UpdateStore.load(os.path.join(self.root, "nothing"), self.root))
        update_dir = os.path.join(self.root, "update")
        os.makedirs(update_dir)
        with open(os.path.join(update_dir, "manifest.json"), "wb") as f:
            f.write(self.data)
        with self.assertRaises(updates.UpdateError):  # 서명 파일이 없다
            updates.UpdateStore.load(update_dir, self.root)
        with open(os.path.join(update_dir, "manifest.sig"), "w") as f:
            f.write(self.sig)
        os.remove(os.path.join(self.root, "sim", "race.py"))
        with self.assertRaises(updates.UpdateError):  # 파일이 없다
            updates.UpdateStore.load(update_dir, self.root)
        write_tree(self.root)
        with open(os.path.join(self.root, "sim", "race.py"), "ab") as f:
            f.write(b"!")
        with self.assertRaises(updates.UpdateError):  # 배포된 파일이 목록과 다르다
            updates.UpdateStore.load(update_dir, self.root)

    def test_너무_크면_메모리에_올리지_않는다(self):
        with tempfile.TemporaryDirectory() as tmp:
            update_dir = os.path.join(tmp, "update")
            os.makedirs(update_dir)
            m = {"format": 1, "product": "machinemusume", "version": "v1", "commit": "c", "total_size": updates.MAX_TOTAL + 1,
                 "files": [{"path": "client/big.bin", "size": updates.MAX_TOTAL + 1, "sha256": "0" * 64}]}
            with open(os.path.join(update_dir, "manifest.json"), "wb") as f:
                f.write(manifest.canonical(m))
            with open(os.path.join(update_dir, "manifest.sig"), "w") as f:
                f.write("x")
            with self.assertRaisesRegex(updates.UpdateError, "한도"):
                updates.UpdateStore.load(update_dir, tmp)


class HubUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data, sig = make_signed(self.tmp.name)
        self.store = updates.UpdateStore(data, sig, FILES)
        self.data = data
        self.cfg = Config(max_conns_per_addr=99, max_conns=999, max_errors=10 ** 6)
        self.hub = Hub(FakeAccounts(), self.cfg, updates=self.store)
        self.hub.connect(1, "1.2.3.4", 0.0)

    def test_로그인_전에도_정보와_파일을_받는다(self):
        info = self.hub.on_message(1, {"type": "update_info", "rid": 7}, 0.5)[0].msg
        self.assertEqual((info["type"], info["available"], info["version"], info["rid"], info["chunk_size"]), ("update_info", True, "v9.9.9", 7, 32768))
        data, msgs = get_all(self.hub, 1, "manifest", 0.6)
        self.assertEqual(data, self.data)
        self.assertEqual(manifest.parse_verified(data, info["signature"], ed25519.public_key(SECRET))["version"], "v9.9.9")  # 받은 것을 서명으로 검증한다
        wire_data, msgs = get_all(self.hub, 1, "common/wire.py", 0.7)
        self.assertEqual((wire_data, [m["offset"] for m in msgs]), (FILES["common/wire.py"], [0, 32768, 65536]))
        self.assertTrue(all("rid" not in m for m in msgs))
        self.assertEqual(self.hub.on_message(1, {"type": "update_get", "name": "sdk/empty.py", "rid": 3}, 0.8)[0].msg,
                         {"type": "update_chunk", "name": "sdk/empty.py", "offset": 0, "total": 0, "eof": True, "data": "", "rid": 3})

    def test_로그인한_뒤에도_받을_수_있다(self):
        for a in self.hub.on_message(1, {"type": "login", "v": 1, "id": "alice", "password": "password-1"}, 0.1):
            if isinstance(a, LoginJob):
                self.hub.finish_login(a, FakeAccounts().login_or_register(a.user_id, a.password, 0.0), 0.2)
        self.assertEqual(self.hub.on_message(1, {"type": "update_info"}, 0.3)[0].msg["available"], True)
        self.assertEqual(get_all(self.hub, 1, "sim/race.py", 0.4)[0], FILES["sim/race.py"])
        self.hub.check_invariants()

    def test_업데이트가_없는_서버(self):
        hub = Hub(FakeAccounts(), self.cfg)
        hub.connect(1, "1.2.3.4", 0.0)
        self.assertEqual(hub.on_message(1, {"type": "update_info", "rid": 1}, 0.1)[0].msg, {"type": "update_info", "available": False, "rid": 1, "chunk_size": 32768})
        out = hub.on_message(1, {"type": "update_get", "name": "manifest"}, 0.2)
        self.assertEqual(out[0].msg["code"], "no_update")

    def test_요청이_틀리면(self):
        def err(msg):
            m = self.hub.on_message(1, {"type": "update_get", **msg}, 0.1)[0].msg
            return (m["code"], m.get("total"))
        self.assertEqual(err({"name": "server/hub.py"}), ("no_such_file", None))
        self.assertEqual(err({"name": "client/../server/hub.py"}), ("no_such_file", None))
        self.assertEqual(err({"name": "sim/race.py", "offset": 5000}), ("bad_range", 5000))
        for bad in ({}, {"name": 5}, {"name": "manifest", "offset": -1}, {"name": "manifest", "offset": "0"}, {"name": "manifest", "offset": True},
                    {"name": "manifest", "length": 0}, {"name": "manifest", "length": 32769}, {"name": "manifest", "length": 1.5}, {"name": ["manifest"]}):
            with self.subTest(bad=bad):
                self.assertEqual(err(bad)[0], "bad_message")

    def test_받는_동안은_로그인_제한_시간이_늘지만_연결한_지_120초가_지나면_끝(self):
        now = 0.0
        for _ in range(11):  # 10 초 제한을 넘겨서도 계속 받는다 (매번 8초 간격으로 요청)
            now += 8.0
            self.assertEqual(self.hub.tick(now), [])
            self.assertEqual(self.hub.on_message(1, {"type": "update_info"}, now)[0].msg["type"], "update_info")
        self.assertLess(now, 120.0)
        self.assertEqual(self.hub.conn_count(), 1)
        for _ in range(5):  # 120초가 지난 뒤로는 더 늘려 주지 않는다
            now += 8.0
            self.hub.on_message(1, {"type": "update_info"}, now)
        out = self.hub.tick(now + 11.0)
        self.assertEqual([a.msg["code"] for a in out if isinstance(a, Send)], ["login_timeout"])
        self.assertEqual(self.hub.conn_count(), 0)

    def test_받지_않으면_평소대로_10초에_닫힌다(self):
        self.assertEqual([a.msg["code"] for a in self.hub.tick(10.5) if isinstance(a, Send)], ["login_timeout"])

    def test_ping_만으로는_제한_시간이_늘지_않는다(self):
        self.hub.on_message(1, {"type": "ping"}, 9.0)
        self.assertEqual([a.msg["code"] for a in self.hub.tick(10.5) if isinstance(a, Send)], ["login_timeout"])

    def test_상한을_넘으면_update_limit_이고_다시_접속하면_된다(self):
        cfg = Config(max_conns_per_addr=99, max_conns=999, max_errors=10 ** 6, update_bytes_per_conn=40_000)
        hub = Hub(FakeAccounts(), cfg, updates=self.store)
        hub.connect(1, "1.2.3.4", 0.0)
        ok = hub.on_message(1, {"type": "update_get", "name": "common/wire.py", "length": 32768}, 0.1)[0].msg
        self.assertEqual(ok["type"], "update_chunk")
        over = hub.on_message(1, {"type": "update_get", "name": "common/wire.py", "offset": 32768, "length": 32768}, 0.2)[0].msg
        self.assertEqual((over["type"], over["code"]), ("error", "update_limit"))
        small = hub.on_message(1, {"type": "update_get", "name": "sdk/empty.py"}, 0.3)[0].msg  # 크기 0 은 총량을 늘리지 않는다
        self.assertEqual(small["type"], "update_chunk")
        hub.connect(2, "1.2.3.4", 0.4)  # 새 연결은 처음부터
        self.assertEqual(hub.on_message(2, {"type": "update_get", "name": "common/wire.py", "offset": 32768, "length": 32768}, 0.5)[0].msg["type"], "update_chunk")

    def test_에러가_쌓이면_연결을_닫는_규칙은_그대로(self):
        hub = Hub(FakeAccounts(), Config(max_conns_per_addr=99, max_conns=999, max_errors=3), updates=self.store)
        hub.connect(1, "1.2.3.4", 0.0)
        out = []
        for _ in range(3):
            out = hub.on_message(1, {"type": "update_get", "name": "nope"}, 0.1)
        self.assertEqual([a.msg.get("code") for a in out if isinstance(a, Send)], ["no_such_file", "too_many_errors"])
        self.assertEqual(hub.conn_count(), 0)


CODE_FILES = {"launcher/__init__.py": b"", "launcher/updater.py": b"u" * 40000, "launcher_gui/app.py": "창 코드\n".encode()}


def make_code_signed(root, version="v7.7.7", min_exe=0):
    write_tree(root, CODE_FILES)
    return manifest.sign(manifest.build(root, version, "feed", product=manifest.CODE_PRODUCT, min_exe=min_exe), SECRET, manifest.CODE_PRODUCT)


class CodeChannelTests(unittest.TestCase):
    """런처 코드 채널(`channel: "code"`, launcher/SELF_UPDATE.md): 클라이언트 채널은 그대로, 코드 채널은 따로."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data, sig = make_signed(os.path.join(self.tmp.name, "c"))
        self.client = updates.UpdateStore(data, sig, FILES)
        cdata, csig = make_code_signed(os.path.join(self.tmp.name, "k"), min_exe=3)
        self.code_data = cdata
        self.code = updates.UpdateStore(cdata, csig, CODE_FILES, product=manifest.CODE_PRODUCT)
        self.cfg = Config(max_conns_per_addr=99, max_conns=999, max_errors=10 ** 6)
        self.hub = Hub(FakeAccounts(), self.cfg, updates=self.client, code_updates=self.code)
        self.hub.connect(1, "1.2.3.4", 0.0)

    def msg(self, m, now=0.1):
        return self.hub.on_message(1, m, now)[0].msg

    def test_코드_채널의_정보에는_channel_이_되돌아온다(self):
        info = self.msg({"type": "update_info", "channel": "code", "rid": 4})
        self.assertEqual((info["type"], info["channel"], info["available"], info["version"], info["files"], info["rid"]), ("update_info", "code", True, "v7.7.7", 3, 4))
        self.assertEqual(info["manifest_size"], len(self.code_data))

    def test_코드_채널의_파일을_받는다(self):
        data, msgs = get_all_channel(self.hub, 1, "code", "manifest")
        self.assertEqual(data, self.code_data)
        self.assertTrue(all(m["channel"] == "code" for m in msgs))
        parsed = manifest.parse_verified(data, self.msg({"type": "update_info", "channel": "code"})["signature"], ed25519.public_key(SECRET), manifest.CODE_PRODUCT)
        self.assertEqual((parsed["version"], parsed["min_exe"]), ("v7.7.7", 3))
        body, msgs = get_all_channel(self.hub, 1, "code", "launcher/updater.py")
        self.assertEqual((body, [m["offset"] for m in msgs]), (CODE_FILES["launcher/updater.py"], [0, 32768]))

    def test_채널의_파일은_채널마다_따로(self):
        self.assertEqual(self.msg({"type": "update_get", "channel": "code", "name": "client/__main__.py"})["code"], "no_such_file")
        self.assertEqual(self.msg({"type": "update_get", "name": "launcher/updater.py"})["code"], "no_such_file")       # 기본(클라이언트) 채널에는 없다
        self.assertEqual(self.msg({"type": "update_get", "channel": "client", "name": "launcher/updater.py"})["code"], "no_such_file")
        self.assertEqual(self.msg({"type": "update_get", "channel": "client", "name": "sim/race.py", "length": 10})["type"], "update_chunk")

    def test_클라이언트_채널의_응답은_예전과_같다(self):
        """channel 을 안 보내거나 "client" 면 응답에 channel 이 없다: 이미 나간 런처가 보는 것과 한 글자도 다르지 않다."""
        for req in ({"type": "update_info", "rid": 1}, {"type": "update_info", "rid": 1, "channel": "client"}):
            info = self.msg(req)
            self.assertNotIn("channel", info)
            self.assertEqual((info["version"], info["files"]), ("v9.9.9", len(FILES)))
        chunk = self.msg({"type": "update_get", "name": "sdk/empty.py", "rid": 3})
        self.assertEqual(chunk, {"type": "update_chunk", "name": "sdk/empty.py", "offset": 0, "total": 0, "eof": True, "data": "", "rid": 3})

    def test_모르는_채널은_bad_message(self):
        for bad in ("other", "", "Code", None, 5, ["code"], {"a": 1}, True):
            with self.subTest(channel=bad):
                for mtype in ("update_info", "update_get"):
                    m = self.msg({"type": mtype, "channel": bad, "name": "manifest"})
                    self.assertEqual((m["type"], m["code"]), ("error", "bad_message"))

    def test_코드_채널이_없는_서버(self):
        hub = Hub(FakeAccounts(), self.cfg, updates=self.client)
        hub.connect(1, "1.2.3.4", 0.0)
        self.assertEqual(hub.on_message(1, {"type": "update_info", "channel": "code", "rid": 2}, 0.1)[0].msg,
                         {"type": "update_info", "available": False, "channel": "code", "rid": 2, "chunk_size": 32768})
        self.assertEqual(hub.on_message(1, {"type": "update_get", "channel": "code", "name": "manifest"}, 0.2)[0].msg["code"], "no_update")
        self.assertTrue(hub.on_message(1, {"type": "update_info"}, 0.3)[0].msg["available"])                       # 클라이언트 채널은 그대로

    def test_클라이언트_채널만_없는_서버도_코드_채널은_준다(self):
        hub = Hub(FakeAccounts(), self.cfg, code_updates=self.code)
        hub.connect(1, "1.2.3.4", 0.0)
        self.assertFalse(hub.on_message(1, {"type": "update_info"}, 0.1)[0].msg["available"])
        self.assertTrue(hub.on_message(1, {"type": "update_info", "channel": "code"}, 0.1)[0].msg["available"])

    def test_연결당_받는_총량은_채널을_합친다(self):
        cfg = Config(max_conns_per_addr=99, max_conns=999, max_errors=10 ** 6, update_bytes_per_conn=40000 + 20000)
        hub = Hub(FakeAccounts(), cfg, updates=self.client, code_updates=self.code)
        hub.connect(1, "1.2.3.4", 0.0)
        ok = hub.on_message(1, {"type": "update_get", "channel": "code", "name": "launcher/updater.py", "length": 32768}, 0.1)[0].msg
        self.assertEqual(ok["type"], "update_chunk")
        over = hub.on_message(1, {"type": "update_get", "name": "common/wire.py", "length": 32768}, 0.2)[0].msg
        self.assertEqual(over["code"], "update_limit")

    def test_저장소는_자기_product_의_목록만_받는다(self):
        data, sig = make_code_signed(os.path.join(self.tmp.name, "k2"))
        with self.assertRaises(updates.UpdateError):
            updates.UpdateStore(data, sig, CODE_FILES)                                   # 코드 목록을 클라이언트 저장소에
        cdata, csig = make_signed(os.path.join(self.tmp.name, "c2"))
        with self.assertRaises(updates.UpdateError):
            updates.UpdateStore(cdata, csig, FILES, product=manifest.CODE_PRODUCT)       # 반대로

    def test_load_는_코드_폴더에서_읽는다(self):
        out = os.path.join(self.tmp.name, "release", "update-code")
        os.makedirs(os.path.join(out, "files"))
        write_tree(os.path.join(out, "files"), CODE_FILES)
        with open(os.path.join(out, "manifest.json"), "wb") as f:
            f.write(self.code_data)
        with open(os.path.join(out, "manifest.sig"), "w") as f:
            f.write(self.code.info()["signature"] + "\n")
        store = updates.UpdateStore.load(out, os.path.join(out, "files"), product=manifest.CODE_PRODUCT)
        self.assertEqual(store.info()["version"], "v7.7.7")
        os.remove(os.path.join(out, "files", "launcher", "updater.py"))
        with self.assertRaises(updates.UpdateError):
            updates.UpdateStore.load(out, os.path.join(out, "files"), product=manifest.CODE_PRODUCT)
        self.assertIsNone(updates.UpdateStore.load(os.path.join(self.tmp.name, "nothing"), self.tmp.name, product=manifest.CODE_PRODUCT))


def get_all_channel(hub, conn_id, channel, name, now=0.0):
    data, offset, msgs = b"", 0, []
    while True:
        m = hub.on_message(conn_id, {"type": "update_get", "channel": channel, "name": name, "offset": offset, "length": 32768}, now)[0].msg
        msgs.append(m)
        chunk = base64.b64decode(m["data"], validate=True)
        data += chunk
        offset += len(chunk)
        if m["eof"]:
            return data, msgs


if __name__ == "__main__":
    unittest.main()
