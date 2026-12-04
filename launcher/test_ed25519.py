"""ed25519.py 시험: RFC 8032 의 시험 벡터와, OpenSSL 과의 교차 확인(서로 서명하고 서로 검증한다).
실행: python3 -m unittest discover -s launcher"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from launcher import ed25519  # noqa: E402

# RFC 8032 section 7.1: (비밀키, 공개키, 메시지, 서명)
VECTORS = [
    ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
     "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
     "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
     "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
     "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
]


class Rfc8032Tests(unittest.TestCase):
    def test_공개키와_서명이_표준의_시험_벡터와_같다(self):
        for secret, public, message, signature in VECTORS:
            with self.subTest(message=message or "(빈 메시지)"):
                secret, public, message, signature = (bytes.fromhex(x) for x in (secret, public, message, signature))
                self.assertEqual(ed25519.public_key(secret), public)
                self.assertEqual(ed25519.sign(secret, message), signature)
                self.assertTrue(ed25519.verify(public, message, signature))

    def test_메시지나_서명이나_공개키가_한_비트라도_다르면_거절(self):
        secret, public, message, signature = (bytes.fromhex(x) for x in VECTORS[1])
        self.assertFalse(ed25519.verify(public, message + b"x", signature))
        self.assertFalse(ed25519.verify(public, b"", signature))
        for i in (0, 31, 32, 63):
            bad = bytearray(signature)
            bad[i] ^= 1
            self.assertFalse(ed25519.verify(public, message, bytes(bad)), f"서명 {i}번째 바이트")
        other = ed25519.public_key(bytes(31) + b"\x01")
        self.assertFalse(ed25519.verify(other, message, signature))

    def test_형식이_이상하면_예외_없이_거절(self):
        _, public, message, signature = (bytes.fromhex(x) for x in VECTORS[0])
        for pub, sig in ((public[:31], signature), (public, signature[:63]), (public, signature + b"x"), (b"", b""), (bytes(32), bytes(64)),
                         (b"\xff" * 32, signature), (public, signature[:32] + b"\xff" * 32)):
            self.assertFalse(ed25519.verify(pub, message, sig))
        self.assertFalse(ed25519.verify(None, message, signature))
        self.assertFalse(ed25519.verify(public, message, "문자열"))
        with self.assertRaises(ValueError):
            ed25519.sign(b"short", b"x")

    def test_같은_입력은_같은_서명(self):
        secret = bytes(range(32))
        self.assertEqual(ed25519.sign(secret, b"abc"), ed25519.sign(secret, b"abc"))
        self.assertNotEqual(ed25519.sign(secret, b"abc"), ed25519.sign(secret, b"abd"))


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL 이 필요하다")
class OpenSslCrossCheckTests(unittest.TestCase):
    """우리 구현과 OpenSSL 이 서로의 서명을 검증하는지 본다 (RFC 벡터와는 별개의, 독립된 구현과의 대조)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = cls.tmp.name
        r = subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", os.path.join(cls.dir, "k.pem")], capture_output=True)
        if r.returncode != 0:
            cls.tmp.cleanup()
            raise unittest.SkipTest("이 OpenSSL 은 Ed25519 를 지원하지 않는다")
        run = lambda *a: subprocess.run(["openssl", *a], capture_output=True, check=True).stdout  # noqa: E731
        cls.seed = run("pkey", "-in", os.path.join(cls.dir, "k.pem"), "-outform", "DER")[-32:]   # PKCS#8 의 끝 32바이트가 시드
        cls.public = run("pkey", "-in", os.path.join(cls.dir, "k.pem"), "-pubout", "-outform", "DER")[-32:]  # SPKI 의 끝 32바이트
        run("pkey", "-in", os.path.join(cls.dir, "k.pem"), "-pubout", "-out", os.path.join(cls.dir, "pub.pem"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def openssl(self, *args):
        return subprocess.run(["openssl", *args], capture_output=True)

    def test_공개키가_같다(self):
        self.assertEqual(ed25519.public_key(self.seed), self.public)

    def test_OpenSSL_이_한_서명을_우리가_검증한다(self):
        for message in (b"a", os.urandom(1000), "한글 메시지".encode()):  # 빈 메시지는 openssl pkeyutl 이 처리하지 못해서 RFC 벡터로만 본다
            path, sigpath = os.path.join(self.dir, "m.bin"), os.path.join(self.dir, "m.sig")
            with open(path, "wb") as f:
                f.write(message)
            r = self.openssl("pkeyutl", "-sign", "-inkey", os.path.join(self.dir, "k.pem"), "-rawin", "-in", path, "-out", sigpath)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(sigpath, "rb") as f:
                sig = f.read()
            self.assertTrue(ed25519.verify(self.public, message, sig))
            self.assertEqual(ed25519.sign(self.seed, message), sig)  # Ed25519 는 결정적이라 서명 바이트도 같다

    def test_우리가_한_서명을_OpenSSL_이_검증한다(self):
        message = os.urandom(5000)
        path, sigpath = os.path.join(self.dir, "m2.bin"), os.path.join(self.dir, "m2.sig")
        with open(path, "wb") as f:
            f.write(message)
        with open(sigpath, "wb") as f:
            f.write(ed25519.sign(self.seed, message))
        args = ["pkeyutl", "-verify", "-pubin", "-inkey", os.path.join(self.dir, "pub.pem"), "-rawin", "-in", path, "-sigfile", sigpath]
        self.assertEqual(self.openssl(*args).returncode, 0)
        with open(path, "wb") as f:
            f.write(message + b"!")  # 메시지를 바꾸면 OpenSSL 도 거절한다
        self.assertNotEqual(self.openssl(*args).returncode, 0)


if __name__ == "__main__":
    unittest.main()
