"""훈련 랭킹(C-35)을 **진짜 서버**(실제 TCP 소켓, 진짜 기록 저장소)에 원시 프로토콜로 붙여 본다. 워커는 필요 없다(경기를 하지 않는다).
올리기, 순위표, 내 순위, 더 나쁜 기록으로 안 바뀜, 검사 에러, 횟수 제한, 서버를 껐다 켜도 남음, 랭킹을 모르는 서버(unknown_type), 서버 로그.
클라이언트의 실제 코드와 맞추는 시험은 test_client_lobby.py 의 RankingClientTests. 실행: python3 -m unittest discover -s tests
"""
import os
import sqlite3
import tempfile
import unittest

import support
from support import RunningServer
from hub import Config

_counter = iter(range(1, 10 ** 6))


def uid():
    return f"rank_{next(_counter)}"


def roomy(**kw):
    return Config(**{"max_conns_per_addr": 64, "max_conns": 128, "create_limit": 1000, "fail_limit": 1000, "max_errors": 1000, **kw})


def record(**kw):
    base = {"type": "record_submit", "weather": "clear", "track_length": 50.0, "duration": 30.0, "seed": 1234, "finished": True, "time": 21.2,
            "distance": 55.0, "generation": 12, "recorded_at": 1700000000.0, "model_name": "내 모델"}
    base.update(kw)
    return base


def login(case, srv, name=None):
    name = name or uid()
    c = srv.client()
    case.addCleanup(c.close)
    c.recv()  # hello
    case.assertEqual(c.login(name, "Password-1")["type"], "login_ok")
    c.name = name
    return c


class RankingCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = RunningServer(roomy(), tls=False, lobby=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def login(self, name=None):
        return login(self, self.srv, name)


class SubmitAndRankingTests(RankingCase):
    def test_올리고_순위표에서_본다(self):
        a, b = self.login(), self.login()
        weather = "dust"   # 시험마다 날씨를 나눠 쓰지 못해서(날씨가 셋뿐) 이 시험은 사용자 id 로 구분해서 본다
        r = a.request(record(weather=weather, time=25.0, model_name="앨리스의 모델", generation=7))
        self.assertEqual((r["type"], r["weather"], r["improved"]), ("record_stored", weather, True))
        self.assertGreaterEqual(r["total"], 1)
        self.assertEqual(r["best"]["user"], a.name)
        self.assertEqual((r["best"]["model_name"], r["best"]["generation"], r["best"]["time"], r["best"]["finished"]), ("앨리스의 모델", 7, 25.0, True))
        r2 = b.request(record(weather=weather, time=20.0))
        self.assertTrue(r2["improved"])
        board = b.request({"type": "ranking_get", "weather": weather, "limit": 50})
        self.assertEqual((board["type"], board["weather"]), ("ranking", weather))
        users = [e["user"] for e in board["entries"]]
        self.assertLess(users.index(b.name), users.index(a.name))        # 더 빠른 b 가 앞이다
        self.assertEqual([e["rank"] for e in board["entries"]], list(range(1, len(users) + 1)))
        self.assertEqual((board["me"]["user"], board["me"]["rank"]), (b.name, users.index(b.name) + 1))
        self.assertEqual(board["total"], len(users))
        mine = a.request({"type": "ranking_get", "weather": weather})
        self.assertEqual(mine["me"]["user"], a.name)                      # 사람마다 자기 항목을 받는다

    def test_더_나쁜_기록으로는_바뀌지_않고_더_좋으면_바뀐다(self):
        a = self.login()
        first = a.request(record(weather="rain", time=22.0, model_name="옛"))
        self.assertTrue(first["improved"])
        worse = a.request(record(weather="rain", time=23.0, model_name="새"))
        self.assertEqual((worse["improved"], worse["best"]["time"], worse["best"]["model_name"]), (False, 22.0, "옛"))
        same = a.request(record(weather="rain", time=22.0, model_name="같음"))
        self.assertEqual((same["improved"], same["best"]["model_name"]), (False, "옛"))
        better = a.request(record(weather="rain", time=21.0, model_name="더 좋은"))
        self.assertEqual((better["improved"], better["best"]["time"]), (True, 21.0))
        me = a.request({"type": "ranking_get", "weather": "rain"})["me"]
        self.assertEqual((me["time"], me["model_name"]), (21.0, "더 좋은"))

    def test_완주한_기록이_못_넘은_기록보다_앞이다(self):
        far, done = self.login(), self.login()
        far.request(record(weather="clear", finished=False, time=-1, distance=49.5))
        done.request(record(weather="clear", finished=True, time=29.9))
        users = [e["user"] for e in far.request({"type": "ranking_get", "weather": "clear"})["entries"]]
        self.assertLess(users.index(done.name), users.index(far.name))
        me = far.request({"type": "ranking_get", "weather": "clear"})["me"]
        self.assertEqual((me["finished"], me["time"], me["distance"]), (False, -1, 49.5))

    def test_기록이_없는_사람의_me_는_null(self):
        a = self.login()
        board = a.request({"type": "ranking_get", "weather": "clear"})
        self.assertIsNone(board["me"])

    def test_limit_이_순위표_길이를_줄인다(self):
        users = [self.login() for _ in range(3)]
        for i, u in enumerate(users):
            u.request(record(weather="dust", time=11.0 + i * 0.01))
        board = users[2].request({"type": "ranking_get", "weather": "dust", "limit": 1})
        self.assertEqual(len(board["entries"]), 1)
        self.assertGreaterEqual(board["total"], 3)
        self.assertEqual(board["me"]["user"], users[2].name)             # 상위 목록 밖이어도 내 항목이 온다

    def test_서버_로그에_기록이_남는다(self):
        a = self.login()
        a.request(record(weather="rain", time=19.5))
        self.assertTrue(any(line.startswith(f"[RECORD] {a.name} rain 완주 19.5초 -> 새 기록") for line in self.srv.logs), self.srv.logs[-5:])


class ErrorTests(RankingCase):
    def test_검사에_걸리면_에러이고_연결은_유지된다(self):
        a = self.login()
        for code, kw in (("bad_weather", {"weather": "snow"}), ("record_conditions", {"track_length": 100.0}), ("bad_record", {"seed": -1}),
                         ("bad_record", {"finished": False, "time": 12.0}), ("bad_record", {"time": 3.0}), ("bad_record", {"model_name": ""})):
            r = a.request(record(**kw))
            self.assertEqual((r["type"], r["code"]), ("error", code), kw)
            self.assertIn("message", r)
        self.assertEqual(a.request({"type": "ranking_get", "weather": "clear", "limit": 0})["code"], "bad_message")
        self.assertEqual(a.request({"type": "ranking_get", "weather": "snow"})["code"], "bad_weather")
        self.assertEqual(a.request({"type": "ping"})["type"], "pong")     # 연결은 그대로다
        self.assertIsNone(a.request({"type": "ranking_get", "weather": "clear"})["me"])   # 검사에 걸린 기록은 저장되지 않았다

    def test_너무_자주_올리면_record_limited_이고_다른_사람은_영향이_없다(self):
        a, b = self.login(), self.login()
        for _ in range(Config().record_limit):
            self.assertEqual(a.request(record(weather="clear", time=28.0))["type"], "record_stored")
        r = a.request(record(weather="clear", time=28.0))
        self.assertEqual((r["type"], r["code"]), ("error", "record_limited"))
        self.assertEqual(b.request(record(weather="clear", time=28.0))["type"], "record_stored")
        self.assertEqual(a.request({"type": "ranking_get", "weather": "clear"})["type"], "ranking")   # 순위표 읽기는 막히지 않는다

    def test_로그인하기_전에는_쓸_수_없다(self):
        c = self.srv.client()
        self.addCleanup(c.close)
        c.recv()
        for msg in (record(), {"type": "ranking_get", "weather": "clear"}):
            self.assertEqual(c.request(msg)["code"], "not_logged_in")


class PersistenceTests(unittest.TestCase):
    def test_서버를_껐다_켜도_기록과_순위가_남는다(self):
        with tempfile.TemporaryDirectory() as data_dir:
            name, rival = uid(), uid()
            srv = RunningServer(roomy(), tls=False, lobby=True, data_dir=data_dir).start()
            try:
                a, b = login(self, srv, name), login(self, srv, rival)
                a.request(record(weather="clear", time=24.0, model_name="영속"))
                b.request(record(weather="clear", finished=False, time=-1, distance=40.0))
            finally:
                srv.stop()
            self.assertTrue(os.path.exists(os.path.join(data_dir, "records.sqlite3")))
            srv = RunningServer(roomy(), tls=False, lobby=True, data_dir=data_dir).start()
            try:
                c = srv.client()
                self.addCleanup(c.close)
                c.recv()
                self.assertEqual(c.login(name, "Password-1")["type"], "login_ok")
                board = c.request({"type": "ranking_get", "weather": "clear"})
                self.assertEqual([(e["user"], e["rank"], e["model_name"]) for e in board["entries"]], [(name, 1, "영속"), (rival, 2, "내 모델")])
                self.assertEqual((board["total"], board["me"]["rank"], board["me"]["finished"]), (2, 1, True))
                self.assertFalse(c.request(record(weather="clear", time=26.0))["improved"])   # 다시 켠 뒤에도 비교한다
            finally:
                srv.stop()

    def test_기록은_소유자만_읽을_수_있는_파일에_저장된다(self):
        if os.name == "nt":
            self.skipTest("POSIX 권한")
        with tempfile.TemporaryDirectory() as data_dir:
            srv = RunningServer(roomy(), tls=False, lobby=True, data_dir=data_dir).start()
            try:
                login(self, srv).request(record())
            finally:
                srv.stop()
            path = os.path.join(data_dir, "records.sqlite3")
            self.assertEqual(os.stat(path).st_mode & 0o077, 0)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM records").fetchone()[0], 1)


class NoRankingServerTests(unittest.TestCase):
    def test_랭킹을_모르는_서버는_unknown_type_으로_답한다(self):
        """로비 기능이 꺼진 서버(옛 서버와 같은 모습). 클라이언트는 이것을 보고 랭킹이 없는 서버로 여긴다(C-35 §3)."""
        srv = RunningServer(roomy(), tls=False).start()
        try:
            c = login(self, srv)
            for msg in (record(), {"type": "ranking_get", "weather": "clear"}):
                r = c.request(msg)
                self.assertEqual((r["type"], r["code"]), ("error", "unknown_type"), msg["type"])
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
