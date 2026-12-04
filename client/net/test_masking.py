"""서버 주소가 연결 오류 문구와 화면에 보이는 글에 섞이지 않는지 본다. 실행: python -m unittest discover -s client/net -t ."""
import unittest

from client.net.connection import Connection
from client.net.messages import describe
from client.net.settings import ServerSettings


def make(host="203.0.113.5", port=7979):
    return Connection(ServerSettings(host=host, port=port))


class ConnectionMaskTests(unittest.TestCase):
    def events(self, conn):
        out = []
        while not conn.events.empty():
            out.append(conn.events.get_nowait())
        return out

    def test_실패_이벤트의_글에서_주소를_가린다(self):
        conn = make()
        conn._emit("failed", code="connect_failed", message="203.0.113.5:7979 에 연결할 수 없다", data={"detail": "timed out (203.0.113.5:7979)"}, phase="login")
        (ev,) = self.events(conn)
        self.assertNotIn("203.0.113.5", repr(ev.data))
        self.assertEqual((ev.data["code"], ev.data["phase"]), ("connect_failed", "login"))

    def test_도메인_주소도_가린다(self):
        conn = make("game.example.com", 7000)
        conn._emit("failed", code="connect_failed", message="", data={"detail": "getaddrinfo failed for game.example.com:7000"}, phase="login")
        (ev,) = self.events(conn)
        self.assertNotIn("game.example.com", repr(ev.data))

    def test_끊김_이벤트도_가린다(self):
        conn = make()
        conn._emit("lost", code="connection_closed", message="", data={"detail": "reset by 203.0.113.5"}, retry_in=5.0)
        (ev,) = self.events(conn)
        self.assertNotIn("203.0.113.5", repr(ev.data))
        self.assertEqual(ev.data["retry_in"], 5.0)

    def test_다른_이벤트는_그대로(self):
        conn = make()
        conn._emit("pong", latency=0.03)
        conn._emit("message", msg={"type": "x", "note": "203.0.113.5"})
        a, b = self.events(conn)
        self.assertEqual(a.data, {"latency": 0.03})
        self.assertEqual(b.data["msg"]["note"], "203.0.113.5", "서버가 보낸 메시지는 건드리지 않는다")

    def test_글이_아닌_값과_빈_글(self):
        conn = make()
        conn._emit("failed", code="x", message="", data={"retry_after": 5, "detail": ""}, phase="login")
        (ev,) = self.events(conn)
        self.assertEqual((ev.data["data"]["retry_after"], ev.data["data"]["detail"]), (5, ""))

    def test_같은_PC의_개발용_서버는_가리지_않는다(self):
        conn = make("127.0.0.1", 9)
        conn._emit("failed", code="connect_failed", message="", data={"detail": "refused 127.0.0.1:9"}, phase="login")
        (ev,) = self.events(conn)
        self.assertIn("127.0.0.1:9", ev.data["data"]["detail"])


class DescribeMaskTests(unittest.TestCase):
    def test_화면에_보이는_연결_실패_문구에서_IPv4_를_가린다(self):
        for code in ("connect_failed", "tls_failed"):
            text = describe(code, {"detail": "[Errno 10061] 203.0.113.5:7979 연결 거부"})
            self.assertNotIn("203.0.113.5", text, code)
            self.assertIn("연결 거부", text)

    def test_주소가_없는_이유는_그대로(self):
        self.assertIn("시간이 초과됨", describe("connect_failed", {"detail": "시간이 초과됨"}))


if __name__ == "__main__":
    unittest.main()


class DescribeTlsHintTests(unittest.TestCase):
    def test_서버가_인증서도_없이_닫으면_옛_버전이나_옛_지문일_수_있다고_알린다(self):
        text = describe("tls_failed", {"detail": "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"})
        self.assertIn("연결을 바로 닫았습니다", text)
        self.assertIn("업데이트", text)

    def test_다른_TLS_실패에는_덧붙이지_않는다(self):
        self.assertNotIn("바로 닫았습니다", describe("tls_failed", {"detail": "certificate verify failed"}))
        self.assertNotIn("바로 닫았습니다", describe("tls_failed"))
        self.assertNotIn("바로 닫았습니다", describe("connect_failed", {"detail": "EOF"}))
