"""client/viewer/livefeed.py 단위 테스트 (Qt 없음). 실행: python -m unittest discover -s client/viewer"""
import json
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from client.viewer import livefeed  # noqa: E402


class LiveFeedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "live")

    def test_비어_있으면_없다(self):
        livefeed.LiveFeed(self.dir)
        self.assertIsNone(livefeed.latest(self.dir))
        self.assertIsNone(livefeed.latest(os.path.join(self.tmp.name, "nope")))

    def test_내놓은_판을_읽는다(self):
        feed = livefeed.LiveFeed(self.dir)
        n = feed.publish(b"MMRP-data", {"seed": 3, "config": {"weather": "clear"}, "units": []}, label="m1 · 세대 4")
        self.assertEqual(n, 1)
        got = livefeed.latest(self.dir)
        self.assertEqual(got, (1, b"MMRP-data", {"seed": 3, "config": {"weather": "clear"}, "units": []}, "m1 · 세대 4"))

    def test_가장_최근_판만_준다(self):
        feed = livefeed.LiveFeed(self.dir)
        for i in range(1, 4):
            feed.publish(f"r{i}".encode(), {"i": i})
        self.assertEqual(livefeed.latest(self.dir)[:3], (3, b"r3", {"i": 3}))
        self.assertEqual(livefeed.latest(self.dir, after=3), None)
        self.assertEqual(livefeed.latest(self.dir, after=1)[0], 3, "지나간 판(2)은 건너뛴다")

    def test_번호는_이어진다(self):
        livefeed.LiveFeed(self.dir).publish(b"a", {})
        again = livefeed.LiveFeed(self.dir)
        self.assertEqual(again.publish(b"b", {}), 2)

    def test_오래된_판은_지운다(self):
        feed = livefeed.LiveFeed(self.dir)
        for i in range(livefeed.KEEP + 4):
            feed.publish(b"x", {"i": i})
        names = sorted(n for n in os.listdir(self.dir) if not n.startswith("."))
        self.assertEqual(len(names), 2 * livefeed.KEEP)
        self.assertNotIn("ep000001.json", names)
        self.assertIn(f"ep{livefeed.KEEP + 4:06d}.mmrp", names)

    def test_json_이_없는_판은_보이지_않는다(self):
        """쓰는 도중(리플레이만 있고 json 이 아직 없음)에는 읽지 않는다."""
        feed = livefeed.LiveFeed(self.dir)
        feed.publish(b"one", {"i": 1})
        with open(os.path.join(self.dir, "ep000002.mmrp"), "wb") as f:
            f.write(b"half written")
        self.assertEqual(livefeed.latest(self.dir)[0], 1)

    def test_깨진_판은_건너뛰고_그_앞의_온전한_판을_준다(self):
        feed = livefeed.LiveFeed(self.dir)
        feed.publish(b"good", {"i": 1})
        feed.publish(b"bad", {"i": 2})
        with open(os.path.join(self.dir, "ep000002.json"), "w") as f:
            f.write("{ not json")
        self.assertEqual(livefeed.latest(self.dir)[:2], (1, b"good"))
        with open(os.path.join(self.dir, "ep000002.json"), "w") as f:
            json.dump({"n": 2, "meta": "not a dict"}, f)
        self.assertEqual(livefeed.latest(self.dir)[0], 1)
        os.unlink(os.path.join(self.dir, "ep000001.mmrp"))                   # 짝이 없는 json
        self.assertIsNone(livefeed.latest(self.dir))

    def test_임시_폴더를_만들고_지운다(self):
        feed = livefeed.LiveFeed()
        self.assertTrue(os.path.isdir(feed.folder))
        self.assertTrue(os.path.basename(feed.folder).startswith("mm-live-"))
        feed.publish(b"x", {})
        feed.cleanup()
        self.assertFalse(os.path.exists(feed.folder))

    def test_직접_준_폴더는_지우지_않는다(self):
        feed = livefeed.LiveFeed(self.dir)
        feed.publish(b"x", {})
        feed.cleanup()
        self.assertTrue(os.path.isdir(self.dir))

    def test_임시_파일이_남지_않는다(self):
        feed = livefeed.LiveFeed(self.dir)
        for i in range(5):
            feed.publish(b"x" * 1000, {"i": i})
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
