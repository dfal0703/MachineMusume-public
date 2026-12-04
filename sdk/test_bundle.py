"""sdk/bundle.py 단위 테스트: 번들 읽기/쓰기와 MLP 데이터 검증. 실행: python3 -m unittest discover -s sdk"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import warnings
import zipfile

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 저장소 루트
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from sdk import bundle  # noqa: E402

MANIFEST = {"kind": "wasm", "abi": 1, "interface": 1, "name": "test", "obs_dim": 4, "act_dim": 2}
WASM = b"\x00asm\x01\x00\x00\x00"  # 내용은 읽기 시험에서 해석하지 않는다


def make_zip(entries, compression=zipfile.ZIP_DEFLATED, encrypted_flag=False):
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # 같은 이름 항목을 일부러 만들 때 나는 경고
        with zipfile.ZipFile(buf, "w", compression) as z:
            for name, content in entries:
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = compression
                z.writestr(info, content)
    blob = buf.getvalue()
    if encrypted_flag:
        # zipfile 은 쓸 때 flag_bits 를 스스로 정하므로, 중앙 디렉터리 항목(PK\x01\x02)의 플래그 비트 0 을 직접 켠다.
        data = bytearray(blob)
        pos = data.find(b"PK\x01\x02")
        while pos != -1:
            data[pos + 8] |= 0x01
            pos = data.find(b"PK\x01\x02", pos + 4)
        blob = bytes(data)
    return blob


def good_entries(**override):
    m = dict(MANIFEST)
    m.update(override)
    return [("manifest.json", json.dumps(m).encode()), ("policy.wasm", WASM)]


class ReadBundleTests(unittest.TestCase):
    def test_정상_번들을_읽는다(self):
        b = bundle.read_bundle(make_zip(good_entries() + [("data.bin", b"abc")]))
        self.assertEqual(b.manifest["name"], "test")
        self.assertEqual(b.wasm, WASM)
        self.assertEqual(b.data, b"abc")

    def test_data_bin은_없어도_된다(self):
        self.assertEqual(bundle.read_bundle(make_zip(good_entries())).data, b"")

    def test_쓰고_다시_읽으면_같고_같은_입력은_같은_바이트다(self):
        a = bundle.write_bundle(MANIFEST, WASM, b"xyz")
        b = bundle.write_bundle(MANIFEST, WASM, b"xyz")
        self.assertEqual(a, b)
        r = bundle.read_bundle(a)
        self.assertEqual((r.manifest, r.wasm, r.data), (MANIFEST, WASM, b"xyz"))

    def test_zip이_아니면_거부(self):
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.read_bundle(b"this is not a zip file")
        self.assertEqual(cm.exception.code, "bad_bundle")

    def test_바이트가_아니면_거부(self):
        with self.assertRaises(bundle.BundleError):
            bundle.read_bundle("문자열")

    def test_허용되지_않는_항목이_있으면_거부(self):
        for name in ("evil.txt", "../escape.bin", "sub/policy.wasm", "/etc/passwd", "C:\\x.bin"):
            with self.subTest(name=name), self.assertRaises(bundle.BundleError) as cm:
                bundle.read_bundle(make_zip(good_entries() + [(name, b"x")]))
            self.assertEqual(cm.exception.code, "bad_bundle")

    def test_같은_이름의_항목이_둘이면_거부(self):
        with self.assertRaises(bundle.BundleError):
            bundle.read_bundle(make_zip(good_entries() + [("policy.wasm", b"second")]))

    def test_필수_항목이_없으면_거부(self):
        with self.assertRaises(bundle.BundleError):
            bundle.read_bundle(make_zip([("manifest.json", json.dumps(MANIFEST).encode())]))
        with self.assertRaises(bundle.BundleError):
            bundle.read_bundle(make_zip([("policy.wasm", WASM)]))

    def test_암호화_표시가_있으면_거부(self):
        blob = make_zip(good_entries(), encrypted_flag=True)
        # 표시가 실제로 켜졌는지부터 확인한다 (시험 도구가 제대로 만들었는지)
        self.assertTrue(all(i.flag_bits & 0x1 for i in zipfile.ZipFile(io.BytesIO(blob)).infolist()))
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.read_bundle(blob)
        self.assertEqual(cm.exception.code, "bad_bundle")
        self.assertIn("암호화", cm.exception.message)

    def test_압축_폭탄은_풀기_전에_거부(self):
        # 9 MiB 의 0 은 몇 KB 로 압축된다. 선언된 크기가 한도(8 MiB)를 넘으므로 풀지 않고 거부해야 한다.
        blob = make_zip(good_entries() + [("data.bin", b"\0" * (9 * 1024 * 1024))])
        self.assertLess(len(blob), 100 * 1024)
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.read_bundle(blob)
        self.assertEqual(cm.exception.code, "entry_too_large")

    def test_번들_전체_크기_한도(self):
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.read_bundle(b"\0" * (bundle.MAX_BUNDLE_BYTES + 1))
        self.assertEqual(cm.exception.code, "bundle_too_large")

    def test_manifest가_JSON이_아니면_거부(self):
        for raw in (b"{not json", b"\xff\xfe", b"[1,2]", b'{"kind": NaN}'):
            with self.subTest(raw=raw), self.assertRaises(bundle.BundleError):
                bundle.read_bundle(make_zip([("manifest.json", raw), ("policy.wasm", WASM)]))

    def test_압축하지_않은_zip도_읽는다(self):
        b = bundle.read_bundle(make_zip(good_entries(), compression=zipfile.ZIP_STORED))
        self.assertEqual(b.wasm, WASM)


class ManifestTests(unittest.TestCase):
    def check_bad(self, code=None, **override):
        m = dict(MANIFEST)
        m.update(override)
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.validate_manifest(m)
        if code:
            self.assertEqual(cm.exception.code, code)

    def test_정상(self):
        self.assertEqual(bundle.validate_manifest(dict(MANIFEST)), MANIFEST)

    def test_종류와_버전(self):
        self.check_bad("unsupported_kind", kind="onnx")
        self.check_bad("unsupported_abi", abi=2)
        self.check_bad("unsupported_abi", abi=True)      # True == 1 이지만 정수가 아니다
        self.check_bad("unsupported_abi", abi="1")
        self.check_bad("unsupported_interface", interface=2)

    def test_이름(self):
        for name in ("", "a" * 65, "줄\n바꿈", 123, None):
            with self.subTest(name=name):
                self.check_bad("bad_manifest", name=name)

    def test_차원(self):
        for key in ("obs_dim", "act_dim"):
            for v in (0, -1, 4097, True, 1.5, "4", None):
                with self.subTest(key=key, v=v):
                    self.check_bad("bad_manifest", **{key: v})

    def test_객체가_아니면_거부(self):
        with self.assertRaises(bundle.BundleError):
            bundle.validate_manifest([MANIFEST])


class GenerationTests(unittest.TestCase):
    """모델의 세대 표시: 훈련장에서 한 판을 거칠 때마다 오른다."""

    def layers(self):
        rng = np.random.default_rng(1)
        return [(rng.standard_normal((4, 3)), np.zeros(4), "tanh"), (rng.standard_normal((2, 4)), np.zeros(2), "tanh")]

    def test_생략하면_manifest에_없고_0으로_본다(self):
        b = bundle.read_bundle(bundle.pack_mlp(self.layers()))
        self.assertNotIn("generation", b.manifest)
        self.assertEqual(bundle.generation_of(b.manifest), 0)

    def test_주면_manifest에_들어간다(self):
        b = bundle.read_bundle(bundle.pack_mlp(self.layers(), generation=7))
        self.assertEqual(b.manifest["generation"], 7)
        self.assertEqual(bundle.generation_of(b.manifest), 7)

    def test_올리면_세대만_바뀌고_모델은_한_바이트도_안_바뀐다(self):
        blob = bundle.pack_mlp(self.layers(), generation=3)
        old, new = bundle.read_bundle(blob), bundle.read_bundle(bundle.bump_generation(blob))
        self.assertEqual(new.manifest["generation"], 4)
        self.assertEqual({k: v for k, v in new.manifest.items() if k != "generation"},
                         {k: v for k, v in old.manifest.items() if k != "generation"})
        self.assertEqual((new.wasm, new.data), (old.wasm, old.data))

    def test_세대_표시가_없던_번들도_올릴_수_있다(self):
        new = bundle.read_bundle(bundle.bump_generation(bundle.pack_mlp(self.layers()), by=5))
        self.assertEqual(new.manifest["generation"], 5)

    def test_여러_번_올리면_더해진다(self):
        blob = bundle.pack_mlp(self.layers())
        for _ in range(4):
            blob = bundle.bump_generation(blob)
        self.assertEqual(bundle.read_bundle(blob).manifest["generation"], 4)
        self.assertEqual(bundle.read_bundle(bundle.bump_generation(blob, by=0)).manifest["generation"], 4)

    def test_같은_입력은_같은_바이트다(self):
        blob = bundle.pack_mlp(self.layers(), generation=1)
        self.assertEqual(bundle.bump_generation(blob), bundle.bump_generation(blob))
        self.assertEqual(bundle.bump_generation(blob, by=2), bundle.pack_mlp(self.layers(), generation=3))

    def test_올리는_수가_이상하면_거부(self):
        blob = bundle.pack_mlp(self.layers())
        for bad in (-1, 1.5, "1", None, True):
            with self.subTest(by=bad), self.assertRaises(bundle.BundleError) as cm:
                bundle.bump_generation(blob, by=bad)
            self.assertEqual(cm.exception.code, "bad_generation")

    def test_상한을_넘으면_거부(self):
        blob = bundle.pack_mlp(self.layers(), generation=bundle.MAX_GENERATION)
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.bump_generation(blob)
        self.assertEqual(cm.exception.code, "bad_generation")
        bundle.bump_generation(bundle.pack_mlp(self.layers(), generation=bundle.MAX_GENERATION - 1))

    def test_manifest의_세대_값_검사(self):
        for bad in (-1, bundle.MAX_GENERATION + 1, True, 1.5, "3", None):
            with self.subTest(generation=bad):
                m = dict(MANIFEST, generation=bad)
                with self.assertRaises(bundle.BundleError) as cm:
                    bundle.validate_manifest(m)
                self.assertEqual(cm.exception.code, "bad_manifest")
        for ok in (0, 1, bundle.MAX_GENERATION):
            bundle.validate_manifest(dict(MANIFEST, generation=ok))

    def test_깨진_번들은_올릴_수_없다(self):
        with self.assertRaises(bundle.BundleError):
            bundle.bump_generation(b"not a bundle")

    def test_세대가_있어도_실행에는_영향이_없다(self):
        """세대 표시는 경기 결과에 영향이 없다: 같은 모델의 세대만 다른 두 번들은 같은 행동을 낸다."""
        from sdk import runner
        a = runner.load(bundle.pack_mlp(self.layers(), generation=0))
        b = runner.load(bundle.pack_mlp(self.layers(), generation=999))
        obs = np.array([0.3, -0.2, 0.9], dtype=np.float32)
        np.testing.assert_array_equal(a.step(obs), b.step(obs))


class MlpDataTests(unittest.TestCase):
    def layers(self):
        rng = np.random.default_rng(1)
        return [(rng.standard_normal((8, 4)), rng.standard_normal(8), "tanh"),
                (rng.standard_normal((2, 8)), rng.standard_normal(2), "identity")]

    def bad(self, layers, **kw):
        with self.assertRaises(bundle.BundleError) as cm:
            bundle.mlp_data(layers, **kw)
        self.assertEqual(cm.exception.code, "bad_model")

    def test_차원과_크기(self):
        data, obs_dim, act_dim = bundle.mlp_data(self.layers())
        self.assertEqual((obs_dim, act_dim), (4, 2))
        # 헤더 32 + 레이어 2개의 (헤더 16 + 가중치 + 편향)
        self.assertEqual(len(data), 32 + (16 + 8 * 4 * 4 + 8 * 4) + (16 + 2 * 8 * 4 + 2 * 4))
        self.assertEqual(int.from_bytes(data[8:12], "little"), len(data))

    def test_정규화를_넣으면_크기가_늘고_표시가_켜진다(self):
        a, _, _ = bundle.mlp_data(self.layers())
        b, _, _ = bundle.mlp_data(self.layers(), obs_mean=np.zeros(4), obs_std=np.ones(4))
        self.assertEqual(len(b) - len(a), 4 * 8)
        self.assertEqual(int.from_bytes(b[24:28], "little"), 1)

    def test_레이어가_없으면_거부(self):
        self.bad([])

    def test_레이어_모양이_틀리면_거부(self):
        self.bad([(np.zeros((3, 4)), np.zeros(2), "tanh")])        # b 길이 불일치
        self.bad([(np.zeros(4), np.zeros(4), "tanh")])             # W 가 1차원
        self.bad([(np.zeros((3, 4)), np.zeros(3), "tanh"), (np.zeros((2, 5)), np.zeros(2), "tanh")])  # 연결 불일치

    def test_알_수_없는_활성화는_거부(self):
        self.bad([(np.zeros((3, 4)), np.zeros(3), "gelu")])

    def test_NaN과_무한대는_거부(self):
        w = np.zeros((3, 4))
        w[0, 0] = np.nan
        self.bad([(w, np.zeros(3), "tanh")])
        w[0, 0] = np.inf
        self.bad([(w, np.zeros(3), "tanh")])
        self.bad([(np.zeros((3, 4)), np.array([0, np.nan, 0]), "tanh")])

    def test_차원과_레이어_개수_한도(self):
        self.bad([(np.zeros((1025, 4)), np.zeros(1025), "tanh")])
        self.bad([(np.zeros((4, 1025)), np.zeros(4), "tanh")])
        self.bad([(np.zeros((4, 4)), np.zeros(4), "tanh")] * 17)

    def test_data_크기_한도(self):
        # 1024x1024 레이어 3개 = 약 12 MiB
        big = [(np.zeros((1024, 1024)), np.zeros(1024), "tanh")] * 3
        self.bad(big)

    def test_정규화_인자_규칙(self):
        self.bad(self.layers(), obs_mean=np.zeros(4))                                  # std 없이 mean 만
        self.bad(self.layers(), obs_mean=np.zeros(3), obs_std=np.ones(3))             # 길이 불일치
        self.bad(self.layers(), obs_mean=np.zeros(4), obs_std=np.zeros(4))            # std 0
        self.bad(self.layers(), obs_mean=np.zeros(4), obs_std=-np.ones(4))            # std 음수
        self.bad(self.layers(), obs_mean=np.array([0, np.nan, 0, 0]), obs_std=np.ones(4))


class CoreWasmTests(unittest.TestCase):
    def test_코어가_기록된_sha256과_같다(self):
        self.assertTrue(bundle.core_wasm().startswith(b"\x00asm"))

    def test_기록이_다르면_거부한다(self):
        # 저장소의 파일은 건드리지 않는다. 임시 폴더에 복사해서 그쪽의 기록을 틀리게 만든다.
        # (읽기 전용으로 배포된 곳에서도 돌아야 하고, 시험이 중간에 죽어도 저장소 파일이 망가지면 안 된다)
        src = os.path.join(os.path.dirname(bundle.__file__), "core.wasm")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "core.wasm")
            shutil.copyfile(src, path)
            shutil.copyfile(src + ".sha256", path + ".sha256")
            self.assertEqual(bundle.core_wasm(path), bundle.core_wasm())  # 복사본은 처음에는 통과한다
            with open(path + ".sha256", "w", encoding="ascii", newline="\n") as f:
                f.write("0" * 64 + "\n")
            with self.assertRaises(bundle.BundleError) as cm:
                bundle.core_wasm(path)
            self.assertEqual(cm.exception.code, "core_mismatch")
        bundle.core_wasm()  # 저장소의 코어는 그대로라 여전히 통과한다

    def test_코어_내용이_바뀌어도_거부한다(self):
        src = os.path.join(os.path.dirname(bundle.__file__), "core.wasm")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "core.wasm")
            shutil.copyfile(src, path)
            shutil.copyfile(src + ".sha256", path + ".sha256")
            with open(path, "ab") as f:
                f.write(b"\0")  # 한 바이트만 덧붙여도 해시가 달라진다
            with self.assertRaises(bundle.BundleError) as cm:
                bundle.core_wasm(path)
            self.assertEqual(cm.exception.code, "core_mismatch")


if __name__ == "__main__":
    unittest.main()
