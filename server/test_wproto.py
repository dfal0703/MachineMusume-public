"""wproto.py 단위 테스트: 로비 <-> 워커 통신 틀 (JSON 헤더 + 이진 blob). 실행: cd server && python3 -m unittest"""
import asyncio
import io
import json
import struct
import unittest

import wproto
from wproto import ProtocolError


def rd(data, eof=True, **kw):
    """바이트를 먹인 StreamReader 에서 메시지 하나를 읽는다. (리더는 실행 중인 이벤트 루프 안에서 만들어야 한다)"""
    async def go():
        r = asyncio.StreamReader()
        r.feed_data(data)
        if eof:
            r.feed_eof()
        return await wproto.read_message(r, **kw)
    return asyncio.run(go())


def frame(obj):
    body = json.dumps(obj).encode()
    return struct.pack(">I", len(body)) + body


class RoundTripTests(unittest.TestCase):
    def test_헤더와_blob_왕복(self):
        data = wproto.encode({"type": "run_match", "id": "j1", "한글": "값"}, [b"abc", b"", b"\x00\xff" * 3])
        header, blobs = rd(data)
        self.assertEqual(header["type"], "run_match")
        self.assertEqual(header["한글"], "값")
        self.assertEqual(header["blobs"], [3, 0, 6])
        self.assertEqual(blobs, [b"abc", b"", b"\x00\xff" * 3])

    def test_blob_이_없어도_된다(self):
        header, blobs = rd(wproto.encode({"type": "ping"}))
        self.assertEqual((header["type"], blobs), ("ping", []))

    def test_연속된_메시지를_차례로_읽는다(self):
        async def both():
            r = asyncio.StreamReader()
            r.feed_data(wproto.encode({"n": 1}, [b"a"]) + wproto.encode({"n": 2}, [b"bb"]))
            r.feed_eof()
            return await wproto.read_message(r), await wproto.read_message(r), await wproto.read_message(r)

        first, second, third = asyncio.run(both())
        self.assertEqual((first[0]["n"], first[1]), (1, [b"a"]))
        self.assertEqual((second[0]["n"], second[1]), (2, [b"bb"]))
        self.assertIsNone(third)  # 경계에서 깨끗이 닫힘

    def test_보내는_쪽이_blobs_를_직접_넣어도_실제_길이로_덮어쓴다(self):
        data = wproto.encode({"type": "x", "blobs": [999999]}, [b"hi"])
        header, blobs = rd(data)
        self.assertEqual((header["blobs"], blobs), ([2], [b"hi"]))

    def test_blob_개수_상한(self):
        with self.assertRaises(ValueError):
            wproto.encode({}, [b""] * (wproto.MAX_BLOBS + 1))
        wproto.encode({}, [b""] * wproto.MAX_BLOBS)


class RejectTests(unittest.TestCase):
    def read(self, data, **kw):
        return rd(data, **kw)

    def test_선언한_길이의_합이_한도를_넘으면_본문을_읽기_전에_거부(self):
        with self.assertRaises(ProtocolError) as cm:
            # 1GiB 를 선언하지만 본문은 보내지 않고 연결도 닫지 않는다. 본문을 기다리며 멈추면 이 시험이 끝나지 않는다.
            rd(frame({"type": "x", "blobs": [1 << 30]}), eof=False, max_total=1024)
        self.assertEqual(cm.exception.code, "too_large")

    def test_한도_안이면_통과(self):
        data = wproto.encode({"type": "x"}, [b"a" * 1000])
        self.assertEqual(len(self.read(data, max_total=1000)[1][0]), 1000)
        with self.assertRaises(ProtocolError):
            self.read(data, max_total=999)

    def test_blobs_가_잘못된_모양이면_거부(self):
        for bad in ("abc", [1, "2"], [-1], [True], [1.5], {"a": 1}, [0] * (wproto.MAX_BLOBS + 1)):
            with self.subTest(bad=bad):
                with self.assertRaises(ProtocolError) as cm:
                    self.read(frame({"type": "x", "blobs": bad}))
                self.assertEqual(cm.exception.code, "bad_blobs")

    def test_헤더_프레임_규칙(self):
        for raw, code in ((struct.pack(">I", 0), "bad_frame"),
                          (struct.pack(">I", wproto.MAX_HEADER + 1), "bad_frame"),
                          (struct.pack(">I", 7) + b"not json", "bad_json"),
                          (struct.pack(">I", 5) + b"[1,2]", "bad_json")):
            with self.subTest(code=code, raw=raw[:12]):
                with self.assertRaises(ProtocolError) as cm:
                    self.read(raw)
                self.assertEqual(cm.exception.code, code)

    def test_읽는_도중_끊기면_closed(self):
        full = wproto.encode({"type": "x"}, [b"abcdef"])
        for cut in (2, 6, len(full) - 3):  # 길이 중간 / 헤더 본문 중간 / blob 중간
            with self.subTest(cut=cut):
                with self.assertRaises(ProtocolError) as cm:
                    self.read(full[:cut])
                self.assertEqual(cm.exception.code, "closed")

    def test_빈_입력은_None(self):
        self.assertIsNone(self.read(b""))


class SyncTests(unittest.TestCase):
    def test_동기_버전도_같은_규칙(self):
        buf = io.BytesIO()
        wproto.write_message_file(buf, {"type": "a"}, [b"xyz", b"1"])
        wproto.write_message_file(buf, {"type": "b"})
        buf.seek(0)
        h1, b1 = wproto.read_message_file(buf)
        h2, b2 = wproto.read_message_file(buf)
        self.assertEqual((h1["type"], b1, h2["type"], b2), ("a", [b"xyz", b"1"], "b", []))
        self.assertIsNone(wproto.read_message_file(buf))

    def test_동기_버전의_거부(self):
        with self.assertRaises(ProtocolError) as cm:
            wproto.read_message_file(io.BytesIO(frame({"type": "x", "blobs": [10 ** 12]})), max_total=100)
        self.assertEqual(cm.exception.code, "too_large")
        with self.assertRaises(ProtocolError) as cm:
            wproto.read_message_file(io.BytesIO(wproto.encode({"type": "x"}, [b"abcdef"])[:-2]))
        self.assertEqual(cm.exception.code, "closed")
        with self.assertRaises(ProtocolError) as cm:
            wproto.read_message_file(io.BytesIO(b"\x00\x00"))  # 길이가 4바이트가 안 된다
        self.assertEqual(cm.exception.code, "closed")

    def test_파이프처럼_조금씩_들어오는_입력(self):
        class Dribble:
            def __init__(self, data):
                self.data, self.pos = data, 0

            def read(self, n):
                chunk = self.data[self.pos:self.pos + min(n, 3)]  # 한 번에 3바이트까지만 준다
                self.pos += len(chunk)
                return chunk

        data = wproto.encode({"type": "x", "v": "값" * 20}, [b"q" * 50])
        header, blobs = wproto.read_message_file(Dribble(data))
        self.assertEqual((header["type"], blobs), ("x", [b"q" * 50]))


if __name__ == "__main__":
    unittest.main()
