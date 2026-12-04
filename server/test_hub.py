"""hub.py 단위 테스트: 연결/로그인 규칙, 시간 초과, IP 제한, 중복 로그인, 장부 누수.
시간은 직접 앞으로 돌린다(진짜로 기다리지 않는다). 실행: cd server && python3 -m unittest
"""
import dataclasses
import random
import unittest

import accounts
from hub import Close, Config, Hub, LoginJob, Send, ERRORS  # hub 가 저장소 루트를 import 경로에 넣어 준다
from common import wire


class FakeAccounts:
    """accounts.AccountStore 와 같은 인터페이스의 가짜. scrypt 없이 빠르게 규칙만 시험한다."""

    def __init__(self):
        self.users = {}

    def count(self):
        return len(self.users)

    def login_or_register(self, user_id, password, now, allow_create=True):
        if user_id not in self.users:
            if not allow_create:
                return accounts.AuthResult(False, False, None, "register_limited")
            self.users[user_id] = password
            return accounts.AuthResult(True, True, user_id, None)
        if self.users[user_id] == password:
            return accounts.AuthResult(True, False, user_id, None)
        return accounts.AuthResult(False, False, None, "wrong_password")


class Harness:
    """Hub 를 소켓 없이 굴리는 도구. LoginJob 은 그 자리에서 바로 처리한다(manual=True 면 보류)."""

    def __init__(self, cfg=None, store=None):
        self.store = store or FakeAccounts()
        self.hub = Hub(self.store, cfg)
        self.now = 0.0
        self.wall = 1_000_000_000.0
        self.held = []  # 보류한 LoginJob

    def advance(self, seconds):
        self.now += seconds

    def connect(self, cid, addr="10.0.0.1"):
        return self.hub.connect(cid, addr, self.now)

    def send(self, cid, msg, manual=False):
        return self._settle(self.hub.on_message(cid, msg, self.now), manual)

    def login(self, cid, user="alice", password="password1", manual=False, **extra):
        msg = {"type": "login", "v": wire.PROTOCOL_VERSION, "id": user, "password": password}
        msg.update(extra)
        return self.send(cid, msg, manual)

    def tick(self):
        return self._settle(self.hub.tick(self.now), False)

    def _settle(self, actions, manual):
        out = []
        queue = list(actions)
        while queue:
            a = queue.pop(0)
            if isinstance(a, LoginJob):
                if manual:
                    self.held.append(a)
                    continue
                queue.extend(self.finish(a))
            else:
                out.append(a)
        return out

    def finish(self, job):
        result = self.store.login_or_register(job.user_id, job.password, self.wall, job.allow_create)
        return self.hub.finish_login(job, result, self.now)


def msgs(actions, cid):
    return [a.msg for a in actions if isinstance(a, Send) and a.conn_id == cid]


def last(actions, cid):
    m = msgs(actions, cid)
    assert m, f"연결 {cid} 에게 보낸 메시지가 없음: {actions}"
    return m[-1]


def closed(actions):
    return {a.conn_id for a in actions if isinstance(a, Close)}


class ConnectTests(unittest.TestCase):
    def test_접속하면_hello를_받는다(self):
        h = Harness()
        a = h.connect(1)
        hello = last(a, 1)
        self.assertEqual(hello["type"], "hello")
        self.assertEqual(hello["v"], wire.PROTOCOL_VERSION)
        for key in ("max_frame", "login_timeout", "idle_timeout", "ping_interval"):
            self.assertIn(key, hello)
        self.assertEqual(closed(a), set())

    def test_동시_접속_수_상한(self):
        h = Harness(Config(max_conns=3, max_conns_per_addr=99))
        for i in range(3):
            h.connect(i, addr="10.0.0.1")
        a = h.connect(99, addr="10.0.0.1")
        self.assertEqual(last(a, 99)["code"], "server_busy")
        self.assertEqual(closed(a), {99})
        self.assertEqual(h.hub.conn_count(), 3)  # 거절된 연결은 장부에 없다

    def test_가득_차면_로그인_전_연결을_가장_많이_쥔_주소의_오래된_것을_내보낸다(self):
        h = Harness(Config(max_conns=4, max_conns_per_addr=99))
        h.connect(1, addr="2.2.2.2")
        for i in (2, 3, 4):
            h.connect(i, addr="1.1.1.1")
        a = h.connect(5, addr="3.3.3.3")
        self.assertEqual((last(a, 2)["code"], closed(a), last(a, 5)["type"]), ("server_busy", {2}, "hello"))
        a = h.connect(6, addr="1.1.1.1")  # 가장 많이 쥔 주소는 남을 밀어내지 못한다
        self.assertEqual((last(a, 6)["code"], closed(a)), ("server_busy", {6}))
        self.assertEqual(h.hub.conn_count(), 4)
        h.hub.check_invariants()

    def test_로그인한_연결은_내보내지_않는다(self):
        h = Harness(Config(max_conns=2, max_conns_per_addr=99))
        for i in (1, 2):
            h.connect(i, addr=f"1.1.1.{i}")
            h.login(i, f"user{i}")
        a = h.connect(3, addr="3.3.3.3")
        self.assertEqual((last(a, 3)["code"], closed(a)), ("server_busy", {3}))

    def test_가입을_닫으면_새_아이디는_거절하고_있는_계정은_로그인한다(self):
        h = Harness(Config(allow_register=False, max_conns_per_addr=99))
        h.connect(1)
        self.assertEqual(last(h.login(1, "newcomer"), 1)["code"], "register_limited")
        h.hub.cfg = dataclasses.replace(h.hub.cfg, allow_register=True)
        h.connect(2)
        self.assertEqual(last(h.login(2, "member"), 2)["type"], "login_ok")
        h.hub.disconnect(2)
        h.hub.cfg = dataclasses.replace(h.hub.cfg, allow_register=False)
        h.connect(3)
        self.assertEqual(last(h.login(3, "member"), 3)["type"], "login_ok")

    def test_같은_IP_동시_접속_상한(self):
        h = Harness(Config(max_conns_per_addr=2))
        h.connect(1, "1.1.1.1")
        h.connect(2, "1.1.1.1")
        a = h.connect(3, "1.1.1.1")
        self.assertEqual(last(a, 3)["code"], "server_busy")
        self.assertEqual(last(h.connect(4, "2.2.2.2"), 4)["type"], "hello")  # 다른 IP 는 영향 없음

    def test_거절된_연결의_disconnect는_무해하다(self):
        h = Harness(Config(max_conns=1))
        h.connect(1)
        h.connect(2)
        h.hub.disconnect(2)
        h.hub.check_invariants()
        self.assertEqual(h.hub.conn_count(), 1)


class MessageBasicsTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.h.connect(1)

    def test_로그인_전에도_ping은_된다_rid가_따라온다(self):
        a = self.h.send(1, {"type": "ping", "rid": 7})
        self.assertEqual(last(a, 1), {"type": "pong", "rid": 7})
        self.assertEqual(last(self.h.send(1, {"type": "ping"}), 1), {"type": "pong"})

    def test_로그인_전의_다른_메시지는_not_logged_in(self):
        a = self.h.send(1, {"type": "whatever"})
        self.assertEqual(last(a, 1)["code"], "not_logged_in")
        self.assertEqual(closed(a), set())

    def test_로그인_후의_모르는_메시지는_unknown_type(self):
        self.h.login(1)
        a = self.h.send(1, {"type": "whatever", "rid": "x"})
        self.assertEqual(last(a, 1)["code"], "unknown_type")
        self.assertEqual(last(a, 1)["rid"], "x")

    def test_type이_문자열이_아니면_bad_message(self):
        for bad in ({}, {"type": 5}, {"type": None}, {"type": ["login"]}):
            self.assertEqual(last(self.h.send(1, bad), 1)["code"], "bad_message", bad)

    def test_rid가_이상하면_bad_message(self):
        for rid in (None, 1.5, True, [1], {"a": 1}, "x" * 65, 2 ** 60):
            a = self.h.send(1, {"type": "ping", "rid": rid})
            self.assertEqual(last(a, 1)["code"], "bad_message", repr(rid))
            self.assertNotIn("rid", last(a, 1))
        self.assertEqual(last(self.h.send(1, {"type": "ping", "rid": "x" * 64}), 1)["type"], "pong")
        self.assertEqual(last(self.h.send(1, {"type": "ping", "rid": 0}), 1)["type"], "pong")

    def test_에러가_너무_쌓이면_끊는다(self):
        h = Harness(Config(max_errors=3))
        h.connect(1)
        h.send(1, {"type": "x"})
        h.send(1, {"type": "x"})
        a = h.send(1, {"type": "x"})
        self.assertEqual([m["code"] for m in msgs(a, 1)], ["not_logged_in", "too_many_errors"])
        self.assertEqual(closed(a), {1})
        self.assertEqual(h.hub.conn_count(), 0)

    def test_이미_닫은_연결의_메시지는_무시한다(self):
        h = Harness()
        h.connect(1)
        h.hub.disconnect(1)
        self.assertEqual(h.send(1, {"type": "ping"}), [])
        self.assertEqual(h.hub.protocol_error(1, "bad_json"), [])

    def test_프레임_규칙_위반은_에러_후_닫는다(self):
        for code in ("bad_frame", "bad_json"):
            h = Harness()
            h.connect(1)
            a = h.hub.protocol_error(1, code)
            self.assertEqual(last(a, 1)["code"], code)
            self.assertEqual(closed(a), {1})
            self.assertEqual(h.hub.conn_count(), 0)


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.h.connect(1)

    def test_새_아이디는_만들어지고_created_true(self):
        a = self.h.login(1, "Alice")  # 대문자로 쳐도 소문자로
        ok = last(a, 1)
        self.assertEqual(ok, {"type": "login_ok", "v": 1, "id": "alice", "created": True})
        self.assertEqual(self.h.hub.online_users(), ["alice"])

    def test_다시_로그인하면_created_false(self):
        self.h.login(1)
        self.h.hub.disconnect(1)
        self.h.connect(2)
        ok = last(self.h.login(2), 2)
        self.assertEqual((ok["type"], ok["created"]), ("login_ok", False))

    def test_틀린_비밀번호는_wrong_password_이고_연결은_유지(self):
        self.h.login(1)
        self.h.hub.disconnect(1)
        self.h.connect(2)
        a = self.h.login(2, password="WRONG-pass1", rid=5)
        e = last(a, 2)
        self.assertEqual((e["code"], e["rid"]), ("wrong_password", 5))
        self.assertEqual(closed(a), set())
        self.assertEqual(last(self.h.login(2), 2)["type"], "login_ok")  # 같은 연결에서 다시 시도

    def test_형식이_틀린_아이디와_비밀번호(self):
        self.assertEqual(last(self.h.login(1, user="ab"), 1)["code"], "invalid_id")
        self.assertEqual(last(self.h.login(1, user="가나다"), 1)["code"], "invalid_id")
        self.assertEqual(last(self.h.login(1, user=123), 1)["code"], "invalid_id")
        self.assertEqual(last(self.h.login(1, password="short"), 1)["code"], "invalid_password")
        self.assertEqual(last(self.h.login(1, password=None), 1)["code"], "invalid_password")
        self.assertEqual(self.h.store.count(), 0)  # 형식 오류로는 계정이 생기지 않는다

    def test_형식_오류는_해시_작업을_만들지_않는다(self):
        a = self.h.hub.on_message(1, {"type": "login", "v": 1, "id": "ab", "password": "password1"}, 0.0)
        self.assertFalse(any(isinstance(x, LoginJob) for x in a))

    def test_버전_규칙(self):
        a = self.h.send(1, {"type": "login", "id": "alice", "password": "password1"})
        self.assertEqual(last(a, 1)["code"], "bad_message")  # v 없음
        a = self.h.send(1, {"type": "login", "v": "1", "id": "alice", "password": "password1"})
        self.assertEqual(last(a, 1)["code"], "bad_message")  # v 가 문자열
        a = self.h.send(1, {"type": "login", "v": True, "id": "alice", "password": "password1"})
        self.assertEqual(last(a, 1)["code"], "bad_message")  # bool 은 정수가 아니다
        a = self.h.login(1, v=2)
        e = last(a, 1)
        self.assertEqual((e["code"], e["supported"]), ("unsupported_version", [1]))
        self.assertEqual(closed(a), {1})

    def test_두번_로그인하면_already_logged_in(self):
        self.h.login(1)
        a = self.h.login(1, user="bob")
        self.assertEqual(last(a, 1)["code"], "already_logged_in")
        self.assertEqual(self.h.hub.online_users(), ["alice"])

    def test_처리_중에_또_로그인하면_busy(self):
        self.h.login(1, manual=True)
        a = self.h.login(1, user="bob", manual=True)
        self.assertEqual(last(a, 1)["code"], "busy")
        self.assertEqual(len(self.h.held), 1)

    def test_처리_중에_끊기면_결과는_버려지고_장부는_깨끗하다(self):
        self.h.login(1, manual=True)
        job = self.h.held.pop()
        self.h.hub.disconnect(1)
        self.assertEqual(self.h.finish(job), [])
        self.assertEqual(self.h.hub.online_users(), [])
        self.h.hub.check_invariants()

    def test_rid는_login_ok에도_따라온다(self):
        self.assertEqual(last(self.h.login(1, rid="abc"), 1)["rid"], "abc")

    def test_진짜_AccountStore_와도_맞물린다(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            store = accounts.AccountStore(os.path.join(d, "a.sqlite3"))
            try:
                h = Harness(store=store)
                h.connect(1)
                self.assertTrue(last(h.login(1, "Real_User", "진짜-비밀번호-123"), 1)["created"])
                h.hub.disconnect(1)
                h.connect(2)
                self.assertEqual(last(h.login(2, "real_user", "진짜-비밀번호-123"), 2)["created"], False)
                h.connect(3, "10.0.0.2")
                self.assertEqual(last(h.login(3, "real_user", "틀린-비밀번호-123"), 3)["code"], "wrong_password")
            finally:
                store.close()


class DuplicateLoginTests(unittest.TestCase):
    def test_새_연결이_이기고_옛_연결은_kicked_후_닫힌다(self):
        h = Harness()
        h.connect(1)
        h.connect(2, "10.0.0.2")
        h.login(1)
        a = h.login(2)
        self.assertEqual(last(a, 1), {"type": "kicked", "reason": "login_elsewhere"})
        self.assertEqual(closed(a), {1})
        self.assertEqual(last(a, 2)["type"], "login_ok")
        self.assertEqual(h.hub.online_users(), ["alice"])
        h.hub.check_invariants()

    def test_쫓겨난_연결의_나중_disconnect가_새_연결을_지우지_않는다(self):
        h = Harness()
        h.connect(1)
        h.connect(2, "10.0.0.2")
        h.login(1)
        h.login(2)
        h.hub.disconnect(1)  # 껍데기가 뒤늦게 옛 연결의 끊김을 알린다
        self.assertEqual(h.hub.online_users(), ["alice"])
        self.assertEqual(last(h.send(2, {"type": "ping"}), 2)["type"], "pong")
        h.hub.check_invariants()

    def test_쫓겨난_연결의_뒤늦은_메시지는_무시된다(self):
        h = Harness()
        h.connect(1)
        h.connect(2, "10.0.0.2")
        h.login(1)
        h.login(2)
        self.assertEqual(h.send(1, {"type": "ping"}), [])

    def test_다른_아이디는_서로_영향이_없다(self):
        h = Harness()
        h.connect(1)
        h.connect(2)
        h.login(1, "alice")
        a = h.login(2, "bobby")
        self.assertEqual(closed(a), set())
        self.assertEqual(h.hub.online_users(), ["alice", "bobby"])


class FailureLimitTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness(Config(fail_limit=3, fail_window=100.0, block_time=50.0, max_conns_per_addr=99))
        self.h.connect(1, "9.9.9.9")
        self.h.login(1, "alice")  # 계정 만들어 둠
        self.h.hub.disconnect(1)
        self.cid = 10

    def new_conn(self, addr="6.6.6.6"):
        self.cid += 1
        self.h.connect(self.cid, addr)
        return self.cid

    def wrong(self, cid):
        return self.h.login(cid, "alice", "WRONG-pass1")

    def test_정해진_횟수_틀리면_막히고_연결이_닫힌다(self):
        c = self.new_conn()
        self.assertEqual(last(self.wrong(c), c)["code"], "wrong_password")
        self.assertEqual(last(self.wrong(c), c)["code"], "wrong_password")
        a = self.wrong(c)
        e = last(a, c)
        self.assertEqual((e["code"], e["retry_after"]), ("too_many_failures", 50))
        self.assertEqual(closed(a), {c})

    def test_막힌_IP는_맞는_비밀번호도_거절하고_해시_작업도_만들지_않는다(self):
        c = self.new_conn()
        for _ in range(3):
            self.wrong(c)
        c2 = self.new_conn()
        a = self.h.hub.on_message(c2, {"type": "login", "v": 1, "id": "alice", "password": "password1"}, self.h.now)
        self.assertFalse(any(isinstance(x, LoginJob) for x in a))
        self.assertEqual(last(a, c2)["code"], "too_many_failures")

    def test_다른_IP는_영향이_없다(self):
        c = self.new_conn("6.6.6.6")
        for _ in range(3):
            self.wrong(c)
        c2 = self.new_conn("7.7.7.7")
        self.assertEqual(last(self.h.login(c2, "alice"), c2)["type"], "login_ok")

    def test_막힘은_시간이_지나면_풀린다(self):
        c = self.new_conn()
        for _ in range(3):
            self.wrong(c)
        self.h.advance(49.0)
        c2 = self.new_conn()
        e = last(self.h.login(c2, "alice"), c2)
        self.assertEqual((e["code"], e["retry_after"]), ("too_many_failures", 1))  # 49초 지났으니 1초 남음
        self.h.advance(1.5)
        c3 = self.new_conn()
        self.assertEqual(last(self.h.login(c3, "alice"), c3)["type"], "login_ok")

    def test_풀린_뒤에는_처음부터_다시_센다(self):
        c = self.new_conn()
        for _ in range(3):
            self.wrong(c)
        self.h.advance(51.0)
        c2 = self.new_conn()
        self.assertEqual(last(self.wrong(c2), c2)["code"], "wrong_password")
        self.assertEqual(last(self.wrong(c2), c2)["code"], "wrong_password")

    def test_성공해도_실패_횟수는_지워지지_않는다(self):
        # 자기 계정으로 성공 로그인을 끼워 넣어 횟수를 되돌리는 우회를 막는다.
        addr = "5.5.5.5"
        self.h.login(self.new_conn(addr), "mine1234", "password1")  # 자기 계정 만들기(성공)
        self.wrong(self.new_conn(addr))                              # 실패 1
        self.wrong(self.new_conn(addr))                              # 실패 2
        self.h.login(self.new_conn(addr), "mine1234", "password1")  # 성공 로그인을 끼워 넣어도
        c = self.new_conn(addr)
        self.assertEqual(last(self.wrong(c), c)["code"], "too_many_failures")  # 실패 3 -> 막힘

    def test_창이_지나면_옛_실패는_잊는다(self):
        c = self.new_conn()
        self.wrong(c)
        self.wrong(c)
        self.h.advance(101.0)
        c2 = self.new_conn()
        self.assertEqual(last(self.wrong(c2), c2)["code"], "wrong_password")  # 3번째지만 앞의 둘은 창 밖

    def test_해시_계산_중에_끊어도_실패는_기록된다(self):
        for _ in range(3):
            c = self.new_conn()
            self.h.login(c, "alice", "WRONG-pass1", manual=True)
            job = self.h.held.pop()
            self.h.hub.disconnect(c)        # 결과를 받기 전에 끊어서 응답을 안 보려는 시도
            self.h.finish(job)
        c2 = self.new_conn()
        self.assertEqual(last(self.h.login(c2, "alice"), c2)["code"], "too_many_failures")

    def test_형식_오류는_실패로_세지_않는다(self):
        c = self.new_conn()
        for _ in range(5):
            self.assertEqual(last(self.h.login(c, "x"), c)["code"], "invalid_id")
        self.assertEqual(last(self.h.login(c, "alice"), c)["type"], "login_ok")


class CreateLimitTests(unittest.TestCase):
    def test_같은_IP의_새_계정_수_제한(self):
        h = Harness(Config(create_limit=2, create_window=100.0, max_conns_per_addr=99))
        for i, user in enumerate(["user_a", "user_b"], start=1):
            h.connect(i, "4.4.4.4")
            self.assertTrue(last(h.login(i, user), i)["created"])
        h.connect(3, "4.4.4.4")
        a = h.login(3, "user_c")
        self.assertEqual(last(a, 3)["code"], "register_limited")
        self.assertEqual(closed(a), set())
        self.assertEqual(h.store.count(), 2)
        # 있는 계정으로 로그인은 된다
        self.assertEqual(last(h.login(3, "user_a"), 3)["type"], "login_ok")
        # 다른 IP 는 만들 수 있다
        h.connect(4, "4.4.4.5")
        self.assertTrue(last(h.login(4, "user_c"), 4)["created"])
        # 시간이 지나면 풀린다
        h.advance(101.0)
        h.connect(5, "4.4.4.4")
        self.assertTrue(last(h.login(5, "user_d"), 5)["created"])

    def test_서버_전체_계정_수_상한(self):
        h = Harness(Config(max_accounts=2, create_limit=99, max_conns_per_addr=99))
        for i, user in enumerate(["user_a", "user_b"], start=1):
            h.connect(i, f"3.3.3.{i}")
            h.login(i, user)
        h.connect(3, "3.3.3.3")
        self.assertEqual(last(h.login(3, "user_c"), 3)["code"], "register_limited")
        self.assertEqual(last(h.login(3, "user_a"), 3)["type"], "login_ok")  # 기존 계정은 계속 로그인


class TimeoutTests(unittest.TestCase):
    def test_로그인_시간_초과(self):
        h = Harness(Config(login_timeout=10.0))
        h.connect(1)
        h.advance(9.9)
        self.assertEqual(h.tick(), [])
        h.advance(0.1)
        a = h.tick()
        self.assertEqual(last(a, 1)["code"], "login_timeout")
        self.assertEqual(closed(a), {1})
        self.assertEqual(h.hub.conn_count(), 0)

    def test_로그인_전의_ping은_제한_시간을_늘리지_않는다(self):
        h = Harness(Config(login_timeout=10.0))
        h.connect(1)
        for _ in range(9):
            h.advance(1.0)
            h.send(1, {"type": "ping"})
        h.advance(1.0)
        self.assertEqual(last(h.tick(), 1)["code"], "login_timeout")

    def test_로그인에_실패하면_다시_칠_시간을_새로_준다(self):
        h = Harness(Config(login_timeout=10.0))
        h.connect(1)
        h.login(1)  # 계정 생성 후 같은 연결은 이미 로그인 상태가 되므로 다른 연결에서 틀려 본다
        h.connect(2, "10.0.0.2")
        h.advance(9.0)
        self.assertEqual(last(h.login(2, "alice", "WRONG-pass1"), 2)["code"], "wrong_password")
        h.advance(9.0)  # 연결 후 18초, 실패 후 9초
        self.assertNotIn(2, closed(h.tick()))
        h.advance(1.5)
        self.assertIn(2, closed(h.tick()))

    def test_유휴_시간_초과(self):
        h = Harness(Config(idle_timeout=45.0))
        h.connect(1)
        h.login(1)
        h.advance(45.0)
        self.assertEqual(h.tick(), [])  # 정확히 45초는 아직
        h.advance(0.1)
        a = h.tick()
        self.assertEqual(last(a, 1)["code"], "idle_timeout")
        self.assertEqual(closed(a), {1})
        self.assertEqual(h.hub.online_users(), [])
        h.hub.check_invariants()

    def test_메시지가_오면_유휴_시간이_새로_시작된다(self):
        h = Harness(Config(idle_timeout=45.0))
        h.connect(1)
        h.login(1)
        for _ in range(5):
            h.advance(30.0)
            h.send(1, {"type": "ping"})
            self.assertEqual(h.tick(), [])
        h.advance(46.0)
        self.assertEqual(closed(h.tick()), {1})

    def test_시간_초과로_닫힌_아이디는_바로_다시_로그인할_수_있다(self):
        h = Harness(Config(idle_timeout=10.0))
        h.connect(1)
        h.login(1)
        h.advance(11.0)
        h.tick()
        h.connect(2)
        self.assertEqual(last(h.login(2), 2)["type"], "login_ok")

    def test_로그인_작업이_끝나지_않으면_닫는다(self):
        h = Harness(Config(login_job_timeout=30.0))
        h.connect(1)
        h.login(1, manual=True)
        h.advance(29.0)
        self.assertEqual(h.tick(), [])
        h.advance(2.0)
        self.assertEqual(last(h.tick(), 1)["code"], "internal_error")
        self.assertEqual(h.hub.conn_count(), 0)

    def test_tick은_오래된_IP_기록을_정리한다(self):
        h = Harness(Config(fail_window=10.0, block_time=10.0, create_window=10.0, fail_limit=2))
        h.connect(1, "8.8.8.8")
        h.login(1, "alice")
        h.connect(2, "8.8.4.4")
        h.login(2, "alice", "WRONG-pass1")
        h.login(2, "alice", "WRONG-pass1")
        self.assertGreater(h.hub.limiter.size(), 0)
        h.advance(1000.0)
        h.hub.tick(h.now)
        self.assertEqual(h.hub.limiter.size(), 0)


class InvariantFuzzTests(unittest.TestCase):
    def test_무작위_시나리오에서_장부가_어긋나지_않고_끝나면_비어_있다(self):
        for seed in range(30):
            rng = random.Random(seed)
            cfg = Config(login_timeout=5, idle_timeout=8, max_conns=12, max_conns_per_addr=6, max_errors=6,
                         fail_limit=3, fail_window=30, block_time=20, create_limit=4, create_window=40, max_accounts=6)
            h = Harness(cfg)
            live = set()
            next_id = 1
            users = ["user_a", "user_b", "user_c", "user_d"]
            pws = ["password1", "password2"]
            for _ in range(250):
                op = rng.choice(["connect", "connect", "login", "login", "ping", "junk", "disconnect", "advance", "tick", "manual"])
                addr = f"10.0.0.{rng.randint(1, 4)}"
                if op == "connect":
                    cid = next_id
                    next_id += 1
                    a = h.connect(cid, addr)
                    if cid not in closed(a):
                        live.add(cid)
                elif live and op in ("login", "ping", "junk", "manual"):
                    cid = rng.choice(sorted(live))
                    if op == "login":
                        a = h.login(cid, rng.choice(users), rng.choice(pws))
                    elif op == "manual":
                        a = h.login(cid, rng.choice(users), rng.choice(pws), manual=True)
                        if h.held and rng.random() < 0.7:
                            job = h.held.pop(rng.randrange(len(h.held)))
                            a = a + h.finish(job)
                    elif op == "ping":
                        a = h.send(cid, {"type": "ping"})
                    else:
                        a = h.send(cid, rng.choice([{"type": "zzz"}, {}, {"type": 1}]))
                    live -= closed(a)
                elif live and op == "disconnect":
                    cid = rng.choice(sorted(live))
                    h.hub.disconnect(cid)
                    live.discard(cid)
                elif op == "advance":
                    h.advance(rng.choice([0.5, 3.0, 10.0, 60.0]))
                elif op == "tick":
                    live -= closed(h.tick())
                h.hub.check_invariants()
                # Hub 가 아는 연결은 우리가 산 것으로 본 연결의 부분집합이어야 한다
                self.assertLessEqual(h.hub.conn_count(), len(live), f"seed={seed}")
            # 마무리: 보류한 작업을 끝내고, 모두 끊고, 시간이 한참 지난 뒤 장부가 비어야 한다
            for job in list(h.held):
                h.finish(job)
            h.held.clear()
            for cid in sorted(live):
                h.hub.disconnect(cid)
            h.advance(100000.0)
            h.hub.tick(h.now)
            h.hub.check_invariants()
            self.assertEqual(h.hub.conn_count(), 0, f"seed={seed}")
            self.assertEqual(h.hub.online_users(), [], f"seed={seed}")
            self.assertEqual(h.hub.limiter.size(), 0, f"seed={seed}")


class ErrorTableTests(unittest.TestCase):
    def test_모든_에러_코드에_설명이_있다(self):
        for code, (fatal, text) in ERRORS.items():
            self.assertIsInstance(fatal, bool, code)
            self.assertTrue(text.strip(), code)

    def test_치명적인_에러는_연결을_닫는다(self):
        for code, (fatal, _) in ERRORS.items():
            if code in ("bad_frame", "bad_json"):
                h = Harness()
                h.connect(1)
                a = h.hub.protocol_error(1, code)
                self.assertEqual(bool(closed(a)), fatal, code)


if __name__ == "__main__":
    unittest.main()
