"""keys.py 시험: 저장소에 들어 있는 업데이트 서명 공개키가 올바른 파일인지. 실행: python3 -m unittest discover -s launcher"""
import os
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import json

from launcher import ed25519, keys, manifest, runtime  # noqa: E402

SECRET_A, SECRET_B, SECRET_C = bytes(range(32)), bytes(range(1, 33)), bytes(range(2, 34))
KEY_A, KEY_B, KEY_C = (ed25519.public_key(x) for x in (SECRET_A, SECRET_B, SECRET_C))


class KeysTests(unittest.TestCase):
    def test_저장소의_공개키가_읽히고_올바른_길이다(self):
        key = keys.load_public_key()
        self.assertEqual(len(key), 32)
        self.assertEqual(os.path.basename(keys.key_file()), "update_public_key.txt")
        self.assertFalse(ed25519.verify(key, b"x", bytes(64)))  # 형식만 맞는 키인지(점 복원이 되는 키인지) 확인한다: 예외 없이 거절

    def test_공개키_파일이_깨졌으면_끝낸다(self):
        with tempfile.TemporaryDirectory() as tmp:
            for content in ("", "zz", "ab" * 31, "ab" * 33):
                path = os.path.join(tmp, "k.txt")
                with open(path, "w") as f:
                    f.write(content)
                with self.assertRaises(SystemExit):
                    keys.load_public_key(path)
            with self.assertRaises(SystemExit):
                keys.load_public_key(os.path.join(tmp, "none.txt"))

    def test_개인키는_저장소에_없다(self):
        """공개키 파일 옆에 개인키로 보이는 것이 들어가 있지 않은지(실수로 개인키를 커밋하는 것을 막는다)."""
        launcher_dir = os.path.dirname(keys.key_file())
        for name in os.listdir(launcher_dir):
            if name.endswith((".key", ".pem")) or name == "update-signing.key":
                self.fail(f"개인키로 보이는 파일이 있다: {name}")


def key_file(tmp, *keys_):
    path = os.path.join(tmp, "k.txt")
    with open(path, "w") as f:
        f.write("\n".join(k.hex() for k in keys_) + "\n")
    return path


class SpareKeyTests(unittest.TestCase):
    """예비 서명 공개키(C-49 D②): 파일 한 줄 = 키 하나(옛 파일 그대로), 두 줄 = (지금 키, 예비 키), 서명은 하나라도 맞으면 통과."""

    def test_한_줄짜리_옛_파일은_지금과_같다(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(keys.load_public_key(key_file(tmp, KEY_A)), KEY_A)             # 튜플이 아니라 bytes 그대로
            with open(os.path.join(tmp, "k.txt"), "w") as f:
                f.write(KEY_A.hex())                                                         # 줄바꿈 없이도
            self.assertEqual(keys.load_public_key(os.path.join(tmp, "k.txt")), KEY_A)

    def test_두_줄이면_지금_키와_예비_키를_순서대로_돌려준다(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(keys.load_public_key(key_file(tmp, KEY_A, KEY_B)), (KEY_A, KEY_B))
            with open(os.path.join(tmp, "k.txt"), "w") as f:
                f.write(f"\n{KEY_A.hex()}\r\n\n  {KEY_B.hex()}  \n\n")                      # 빈 줄, 공백, CRLF 는 무시
            self.assertEqual(keys.load_public_key(os.path.join(tmp, "k.txt")), (KEY_A, KEY_B))

    def test_세_줄_이상_같은_키_두_번_깨진_줄은_끝낸다(self):
        with tempfile.TemporaryDirectory() as tmp:
            for lines in ((KEY_A, KEY_B, KEY_C), (KEY_A, KEY_A)):
                with self.assertRaises(SystemExit):
                    keys.load_public_key(key_file(tmp, *lines))
            path = os.path.join(tmp, "k.txt")
            for content in (f"{KEY_A.hex()}\nzz\n", f"{KEY_A.hex()}\n{'ab' * 31}\n", "\n\n"):
                with open(path, "w") as f:
                    f.write(content)
                with self.assertRaises(SystemExit):
                    keys.load_public_key(path)

    def test_verify_any_는_키_하나나_여럿에서_하나라도_맞으면_참(self):
        msg = b"manifest bytes"
        sig_a, sig_b = ed25519.sign(SECRET_A, msg), ed25519.sign(SECRET_B, msg)
        self.assertTrue(ed25519.verify_any(KEY_A, msg, sig_a))
        self.assertFalse(ed25519.verify_any(KEY_A, msg, sig_b))
        self.assertTrue(ed25519.verify_any((KEY_A, KEY_B), msg, sig_a))
        self.assertTrue(ed25519.verify_any((KEY_A, KEY_B), msg, sig_b))                       # 예비 키로 서명한 것도 통과
        self.assertFalse(ed25519.verify_any((KEY_A, KEY_B), msg, ed25519.sign(SECRET_C, msg)))   # 둘 다 아닌 키는 거절
        self.assertFalse(ed25519.verify_any((KEY_A, KEY_B), b"other", sig_a))                 # 내용이 다르면 거절

    def test_파일_목록의_서명은_지금_키나_예비_키_어느_쪽이든_통과하고_모르는_키는_거절한다(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "client"))
            with open(os.path.join(tmp, "client", "a.py"), "wb") as f:
                f.write(b"x")
            m = manifest.build(tmp, "v1.0.0", "abc")
            for secret, ok in ((SECRET_A, True), (SECRET_B, True), (SECRET_C, False)):
                data, sig = manifest.sign(m, secret)
                if ok:
                    self.assertEqual(manifest.parse_verified(data, sig, (KEY_A, KEY_B))["version"], "v1.0.0")
                    self.assertEqual(manifest.parse_verified(data, sig, (KEY_B, KEY_A))["version"], "v1.0.0")     # 순서는 상관없다
                else:
                    with self.assertRaises(manifest.ManifestError):
                        manifest.parse_verified(data, sig, (KEY_A, KEY_B))
            data, sig = manifest.sign(m, SECRET_B)
            with self.assertRaises(manifest.ManifestError):
                manifest.parse_verified(data, sig, KEY_A)                                      # 한 줄짜리 옛 파일은 예비 키로 서명한 것을 받지 않는다

    def test_runtime_목록의_서명도_같다(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "python.exe"), "wb") as f:
                f.write(b"MZ")
            m = runtime.build(tmp, "py312-test")
            for secret, ok in ((SECRET_A, True), (SECRET_B, True), (SECRET_C, False)):
                data, sig = runtime.sign(m, secret)
                if ok:
                    self.assertEqual(runtime.parse_verified(data, sig, (KEY_A, KEY_B))["runtime_id"], "py312-test")
                else:
                    with self.assertRaises(runtime.RuntimeManifestError):
                        runtime.parse_verified(data, sig, (KEY_A, KEY_B))


if __name__ == "__main__":
    unittest.main()
