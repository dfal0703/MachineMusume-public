"""docs/PROTOCOL.md 와 실제 코드가 어긋나지 않는지 대조한다. 코드를 바꾸고 문서를 안 고치면(또는 반대로) 여기서 실패한다.
실행: cd server && python3 -m unittest
"""
import json
import os
import re
import tempfile
import unittest

import accounts
import hub as hubmod
import lobby as lobbymod
import models as modelsmod
import records as recordsmod
import tlsutil
import updates as updatesmod
import machine_server  # 저장소 루트를 import 경로에 넣어 준다
from common import wire

DOC_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "PROTOCOL.md")


def read_doc():
    with open(DOC_PATH, encoding="utf-8") as f:
        return f.read()


class ProtocolDocTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = read_doc()
        cls.cfg = hubmod.Config()

    def test_에러_코드_표가_코드의_ERRORS_와_같다(self):
        rows = re.findall(r"^\| `([a-z_]+)` \| (닫음|유지) \|", self.doc, re.MULTILINE)
        doc_errors = {code: (closing == "닫음") for code, closing in rows}
        code_errors = {code: fatal for code, (fatal, _) in hubmod.ERRORS.items()}
        self.assertEqual(sorted(doc_errors), sorted(code_errors), "문서의 에러 코드 목록과 hub.ERRORS 가 다름")
        for code, fatal in code_errors.items():
            self.assertEqual(doc_errors[code], fatal, f"{code}: 연결을 닫는지 여부가 문서와 코드에서 다름")

    def test_hello_예시가_실제_hello_와_같다(self):
        m = re.search(r'^\{"type":"hello".*\}$', self.doc, re.MULTILINE)
        self.assertIsNotNone(m, "문서에 hello 예시가 없음")
        example = json.loads(m.group(0))
        hub = hubmod.Hub(accounts_mod_stub(), self.cfg)
        actual = hub.connect(1, "1.1.1.1", 0.0)[0].msg
        self.assertEqual(example, actual)

    def test_ping_프레임_바이트_예시(self):
        self.assertIn(wire.encode({"type": "ping"}).hex(" "), self.doc)

    def test_기본값들(self):
        self.assertEqual(machine_server.DEFAULT_PORT, 7979)
        self.assertIn("**7979**", self.doc)
        self.assertEqual(wire.MAX_FRAME, 65536)
        self.assertIn("65536", self.doc)
        self.assertEqual(wire.PROTOCOL_VERSION, 1)
        self.assertIn("**프로토콜 버전 1.**", self.doc)

    def test_아이디와_비밀번호_규칙(self):
        self.assertIn(accounts.ID_PATTERN.pattern, self.doc)
        self.assertIn(f"**{accounts.PW_MIN}~{accounts.PW_MAX}자**", self.doc)
        self.assertIn(f"`[a-z0-9_]{{3,16}}`", self.doc)

    def test_서버_제한_수치(self):
        c = self.cfg
        self.assertIn(f"전체 {c.max_conns}, 같은 IP {c.max_conns_per_addr}", self.doc)
        self.assertIn(f"{int(c.fail_window // 60)}분 안에 **{c.fail_limit}번**", self.doc)
        self.assertIn(f"**{int(c.block_time // 60)}분** 막는다", self.doc)
        self.assertIn(f"{int(c.create_window // 3600)}시간에 {c.create_limit}개", self.doc)
        self.assertIn(f"서버 전체 {c.max_accounts}개", self.doc)
        self.assertIn(f"{c.max_errors}번 쌓이면", self.doc)

    def test_시간_제한(self):
        c = self.cfg
        self.assertIn(f"`login_timeout` {int(c.login_timeout)}초", self.doc)
        self.assertIn(f"`idle_timeout` {int(c.idle_timeout)}초", self.doc)
        self.assertIn(f"`ping_interval` {int(c.ping_interval)}초", self.doc)
        self.assertIn(f"{int(c.login_job_timeout)}초", self.doc)
        self.assertEqual(c.ping_interval * 3, c.idle_timeout, "문서가 ping_interval 을 idle_timeout 의 1/3 이라고 함")

    def test_모든_메시지_종류가_문서에_있다(self):
        for t in ("hello", "login", "login_ok", "ping", "pong", "kicked", "error"):
            self.assertIn(f"**`{t}`**", self.doc, t)

    def test_에러에_붙는_추가_필드가_문서에_있다(self):
        self.assertIn("`retry_after`", self.doc)
        self.assertIn("`supported`", self.doc)


class _StubAccounts:
    def count(self):
        return 0


def accounts_mod_stub():
    return _StubAccounts()



class LobbyDocTests(unittest.TestCase):
    """대표 모델 / 사설 방 / 경기와 리플레이 섹션이 실제 코드와 어긋나지 않는지 본다."""

    def assertIn(self, needle, doc, msg=None):  # 실패했을 때 문서 전체를 찍지 않는다
        if needle not in doc:
            self.fail(f"문서에 {needle!r} 가 없음" + (f" ({msg})" if msg else ""))

    def assertRegex(self, doc, pattern, msg=None):
        if not re.search(pattern, doc):
            self.fail(f"문서에 {pattern!r} 에 맞는 곳이 없음" + (f" ({msg})" if msg else ""))

    @classmethod
    def setUpClass(cls):
        cls.doc = read_doc()
        cls.cfg = hubmod.Config()
        cls.lobby = lobbymod.Lobby(cls.cfg, models=None, err=None, conn_of=None, records=object())  # 랭킹 처리기도 켠다

    def test_클라이언트가_보내는_로비_메시지가_모두_문서에_있다(self):
        for mtype in self.lobby._handlers:
            self.assertIn(f"`{mtype}`", self.doc, mtype)

    def test_서버가_보내는_메시지가_모두_문서에_있다(self):
        for mtype in ("model_upload_ready", "model_stored", "model_rejected", "model_upload_cancelled", "model_info", "model_deleted",
                      "room_state", "room_left", "room_closed", "room_start_ok", "match_started", "match_result", "match_failed",
                      "match_list", "match_info", "replay_chunk", "model_chunk", "record_stored", "ranking"):
            self.assertIn(f"`{mtype}`", self.doc, mtype)
            self.assertIn(f'"type":"{mtype}"', self.doc, f"{mtype} 의 예시가 없음") if mtype not in ("room_left", "model_upload_cancelled") else None

    def test_코드가_보내는_메시지_종류가_문서에_있다(self):
        """lobby.py 소스에서 보내는 type 이름을 뽑아 문서와 대조한다 (새 메시지를 추가하고 문서를 빼먹는 것을 막는다)."""
        import inspect
        src = inspect.getsource(lobbymod)
        sent = set(re.findall(r'_(?:reply|push)\([^"]*"([a-z_]+)"', src))
        self.assertGreaterEqual(len(sent), 10)
        for mtype in sent:
            self.assertIn(f"`{mtype}`", self.doc, f"{mtype}: 로비가 보내는 메시지인데 문서에 없음")

    def test_수치(self):
        c = self.cfg
        self.assertIn(f"**1 ~ {c.max_bundle_bytes}(16MiB)**", self.doc)
        self.assertEqual(c.max_bundle_bytes, 16 * 1024 * 1024)
        self.assertIn(f"`chunk_size`({c.chunk_size})", self.doc)
        self.assertIn(f"{c.chunk_size}바이트", self.doc)
        self.assertIn(f"**{int(c.upload_timeout)}초**", self.doc)
        self.assertIn(f"서버 전체에서 {c.max_uploads}개", self.doc)
        self.assertIn(f"서버 전체 저장 용량 | {c.max_total_model_bytes // 1024 ** 3}GiB", self.doc)
        self.assertIn(f"1 ~ {c.max_lanes}의 정수", self.doc)
        self.assertIn(f"라인 수 {c.max_lanes}까지", self.doc)
        self.assertIn(f"**서버는 {c.max_lanes}까지**", self.doc)
        self.assertIn(f"(최대 {c.max_lanes})", self.doc)
        self.assertIn(f"방은 {c.max_rooms}개, 방 하나는 {c.room_max_members}명까지", self.doc)
        self.assertIn(f"**{int(c.room_idle // 60)}분 동안**", self.doc)
        self.assertIn(f"{c.max_match_bundle_bytes // (1024 * 1024)}MiB", self.doc)
        self.assertIn(f"{c.max_running_matches}판 미만", self.doc)
        self.assertIn(f"최근 **{c.max_matches_kept}판**, **{int(c.match_ttl // 3600)}시간**", self.doc)
        self.assertIn(f"보관 한도({c.max_replay_bytes // (1024 * 1024)}MiB)", self.doc)
        self.assertIn(f"리플레이 하나 {c.max_replay_bytes // (1024 * 1024)}MiB", self.doc)

    def test_방_코드(self):
        self.assertIn(lobbymod.CODE_ALPHABET, self.doc)
        self.assertIn(f"중 {lobbymod.CODE_LENGTH}자", self.doc)
        self.assertIn(f"**{lobbymod.CODE_LENGTH}자리 코드**", self.doc)

    def test_방_설정_범위(self):
        for key, (lo, hi) in lobbymod.CONFIG_RANGES.items():
            self.assertRegex(self.doc, rf"\| `{key}` \|[^|]*{lo} ~ {hi}[^|]*\|", key)
        for key in lobbymod.CONFIG_KEYS:
            self.assertIn(f"| `{key}` |", self.doc)

    def test_청크_크기와_프레임_한도(self):
        """가득 찬 청크(청크 번호가 매우 크고 rid 가 64자)도 프레임 한도 안이어야 한다."""
        import base64
        c = self.cfg
        msg = {"type": "model_upload_chunk", "seq": 10 ** 9, "data": base64.b64encode(bytes(c.chunk_size)).decode(), "rid": "x" * 64}
        self.assertLessEqual(len(wire.encode(msg)) - 4, wire.MAX_FRAME)
        reply = {"type": "replay_chunk", "match_id": "x" * 8, "offset": 10 ** 9, "total": 10 ** 9, "eof": False,
                 "data": base64.b64encode(bytes(c.chunk_size)).decode(), "sha256": "a" * 64, "rid": "x" * 64}
        self.assertLessEqual(len(wire.encode(reply)) - 4, c.max_frame)

    def test_새_에러_코드의_추가_필드가_문서에_있다(self):
        for extra in ("`user`", "`slot`", "`total`", "`limit`", "`worker_code`"):
            self.assertIn(extra, self.doc)

    # ---- sim 의 값과 같은가: 로비는 sim 을 불러오지 못해서(numpy/mujoco) 같은 값을 따로 갖고 있다. 소스 글자로 대조한다 ----

    @staticmethod
    def sim_source(name):
        with open(os.path.join(os.path.dirname(DOC_PATH), "..", "sim", name), encoding="utf-8") as f:
            return f.read()

    def test_문서와_로비의_날씨_목록이_sim_과_같다(self):
        block = re.search(r"WEATHERS = \{(.*?)\n\}", self.sim_source("arena.py"), re.DOTALL).group(1)
        names = re.findall(r'^\s*"([a-z]+)":', block, re.MULTILINE)
        self.assertGreaterEqual(len(names), 3)
        self.assertEqual(sorted(lobbymod.KNOWN_WEATHERS), sorted(names), "lobby.KNOWN_WEATHERS 가 sim/arena.py 의 WEATHERS 와 다름")
        m = re.search(r"지금 경기가 아는 날씨: ([^|]*)\|", self.doc)
        self.assertIsNotNone(m)
        self.assertEqual(sorted(re.findall(r"`([a-z]+)`", m.group(1))), sorted(names), "문서의 날씨 목록이 sim/arena.py 와 다름")

    def test_문서와_로비의_봇_목록이_sim_과_같다(self):
        ids = re.findall(r'^\s*Bot\("([a-z_]+)"', self.sim_source("bots.py"), re.MULTILINE)
        self.assertGreaterEqual(len(ids), 5)
        self.assertEqual(list(lobbymod.KNOWN_BOTS), ids, "lobby.KNOWN_BOTS 가 sim/bots.py 의 BOTS 와 다름")
        row = re.search(r"\| `bots` \|[^\n]*", self.doc).group(0)
        for bot_id in ids:
            self.assertIn(f"`{bot_id}`", row, f"문서의 bots 행에 {bot_id} 가 없음")

    def test_로비의_방_규칙_상수가_sim_rules_와_같다(self):
        rules = self.sim_source("rules.py")
        n = int(re.search(r"^MAX_REPRESENTATIVE_MODELS = (\d+)", rules, re.MULTILINE).group(1))
        self.assertEqual(modelsmod.SLOTS, tuple(range(1, n + 1)), "대표 모델 칸 수가 sim.rules 와 다름")
        lo, hi = map(int, re.search(r"^MODELS_PER_PLAYER_MIN, MODELS_PER_PLAYER_MAX = (\d+), (\d+)", rules, re.MULTILINE).groups())
        self.assertEqual(lobbymod.MODELS_PER_PLAYER, (lo, hi))
        kinds = re.findall(r'"([a-z]+)":', re.search(r"^ROOM_KINDS = \{(.*?)\}", rules, re.MULTILINE).group(1))
        self.assertEqual(list(lobbymod.ROOM_KINDS), ["private"], "서버에는 사설방만 있다 (훈련장은 클라이언트 로컬: C-9)")
        self.assertTrue(set(lobbymod.ROOM_KINDS) <= set(kinds))
        self.assertEqual(lobbymod.DEFAULT_LANES, int(re.search(r"^DEFAULT_LANES = (\d+)", rules, re.MULTILINE).group(1)))
        lo, hi = re.search(r"^LANES_MIN, LANES_MAX = (\d+), (\w+)", rules, re.MULTILINE).groups()
        self.assertEqual(int(lo), 1)
        self.assertLessEqual(self.cfg.max_lanes, int(re.search(r"^MAX_UNITS = (\d+)", rules, re.MULTILINE).group(1)))  # LANES_MAX = MAX_UNITS
        keys = re.search(r'for k in \(([^)]*)\) if k in d', rules).group(1)
        self.assertEqual(list(lobbymod.OPTION_KEYS), re.findall(r'"([a-z_]+)"', keys), "방 옵션 항목이 sim.rules.RoomOptions.from_dict 와 다름")
        self.assertEqual(lobbymod.DEFAULT_OPTIONS["open"], False)

    # ---- 훈련 랭킹 ----

    def test_훈련_랭킹의_공식_조건이_sim_의_기본값과_같다(self):
        block = re.search(r"class ArenaConfig:(.*?)\n\n\n", self.sim_source("arena.py"), re.DOTALL).group(1)
        track = float(re.search(r"^\s*track_length: float = ([0-9.]+)", block, re.MULTILINE).group(1))
        duration = float(re.search(r"^\s*duration: float = ([0-9.]+)", block, re.MULTILINE).group(1))
        self.assertEqual((recordsmod.OFFICIAL_TRACK_LENGTH, recordsmod.OFFICIAL_DURATION), (track, duration),
                         "records.OFFICIAL_* 가 sim/arena.py 의 ArenaConfig 기본값과 다름")
        self.assertIn(f"트랙 길이 **{track:g}m**, 제한 시간 **{duration:g}초**", self.doc)

    def test_문서의_랭킹_제한_수치(self):
        c = self.cfg
        self.assertIn(f"한 사용자가 **{c.record_window:g}초에 {c.record_limit}번**까지", self.doc)
        self.assertIn(f"사용자당 {c.record_window:g}초에 {c.record_limit}번", self.doc)
        self.assertIn(f"완주 기록의 평균 속도(`track_length / time`)가 **{recordsmod.MAX_SPEED:g}m/s**를 넘으면", self.doc)
        self.assertIn(f"순위표는 한 번에 {recordsmod.RANKING_LIMIT}명까지", self.doc)
        self.assertIn(f"`limit`은 1~{recordsmod.RANKING_LIMIT}의 정수이고 생략하면 {recordsmod.RANKING_LIMIT}", self.doc)

    def test_문서의_record_submit_예시가_검사를_통과한다(self):
        example = json.loads(re.search(r'^\{"type":"record_submit".*\}$', self.doc, re.MULTILINE).group(0))
        record, error = recordsmod.validate(example, lobbymod.KNOWN_WEATHERS)
        self.assertIsNone(error)
        self.assertEqual(sorted(example), sorted(["type", "rid", "track_length", "duration", *record]))   # 문서의 필드 표가 검사하는 필드와 같다

    def test_문서의_순위표_항목과_record_stored_의_모양이_코드와_같다(self):
        store = recordsmod.RecordStore(":memory:")
        try:
            example = json.loads(re.search(r'^\{"type":"record_submit".*\}$', self.doc, re.MULTILINE).group(0))
            record, _ = recordsmod.validate(example, lobbymod.KNOWN_WEATHERS)
            actual = store.submit("alice", record, 1.0)
            stored = json.loads(re.search(r'^\{"type":"record_stored".*\}$', self.doc, re.MULTILINE).group(0))
            self.assertEqual(sorted(stored), sorted(["type", "weather", "rid", *actual]))
            self.assertEqual(sorted(stored["best"]), sorted(actual["best"]))
            ranking = json.loads(re.search(r'^\{"type":"ranking".*\}$', self.doc, re.MULTILINE).group(0))
            self.assertEqual(sorted(ranking), sorted(["type", "weather", "rid", *store.ranking("clear", "alice")]))
            self.assertEqual(sorted(ranking["entries"][0]), sorted(actual["best"]))
            # 문서의 예시 값이 실제 저장소의 결과와 같다 (순위 1, 사용자 alice 의 같은 기록)
            self.assertEqual({k: v for k, v in stored["best"].items() if k != "rank"}, {k: v for k, v in actual["best"].items() if k != "rank"})
        finally:
            store.close()

    def test_랭킹_에러_코드는_표에_있다(self):
        for code in ("bad_weather", "bad_record", "record_conditions", "record_limited"):
            self.assertIn(f"`{code}`", self.doc, code)
            self.assertIn(code, hubmod.ERRORS)

    def test_접속_이름_절의_계산식과_단계표가_코드와_같다(self):
        from common import sniname
        section = self.doc[self.doc.index("### 접속 이름 (SNI)"):self.doc.index("\n## 메시지 형식")]
        self.assertIn(f'"{sniname.PREFIX}" + sha256(b"{sniname._SALT.decode().replace(chr(0), chr(92) + "0")}" + 지문).hexdigest()[:32] + "{sniname.SUFFIX}"', section)
        rows = re.findall(r"^\| `(off|A|B|C|R)`[^|]*\| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", section, re.MULTILINE)
        self.assertEqual([r[0] for r in rows], list(tlsutil.SNI_PHASES), "문서의 단계 표가 tlsutil.SNI_PHASES 와 다름")
        word = {"옛 인증서": "old", "새 인증서": "new", "예비 인증서": "spare", "닫음": None}
        for phase, *cells in rows:
            doc_rules = tuple(word[c.replace("**", "").strip()] for c in cells)
            self.assertEqual(doc_rules, tlsutil.SNI_RULES[phase], f"단계 {phase}: 문서의 표가 코드와 다름")

    def test_접속_이름_절의_로그_줄_모양이_서버의_것과_같다(self):
        logs = []
        gate = tlsutil.SniGate("a" * 64)
        gate.counts.update(none=1, old=2, new=0, unknown=3)
        store = accounts.AccountStore(":memory:")
        self.addCleanup(store.close)
        srv = machine_server.Server(store, logger=logs.append, sni_gate=gate)
        srv.log_sni()
        self.assertEqual(logs, ["[SNI] 이름 없음 1, 옛 이름 2, 새 이름 0, 모르는 이름 3 (단계 off)"])
        self.assertIn("`[SNI] 이름 없음 n, 옛 이름 n, 새 이름 n, 모르는 이름 n (단계 X)`", self.doc)
        srv.log_sni()   # 센 것이 없으면 줄을 남기지 않는다
        self.assertEqual(len(logs), 1)

    def test_sim_rules_의_오류_코드가_서버의_에러_표에_있다(self):
        """sim.rules 가 내는 오류 코드를 클라이언트가 그대로 보게 되므로(같은 규칙을 로비가 미리 검사한다) 표에 있어야 한다.
        주인 아이디와 번들 바이트 검사는 서버가 이미 보장하는 것이라 제외한다."""
        # training_room_is_personal 과 duplicate_model 은 훈련장(개인방) 규칙이라, 사설방만 받는 서버가(bad_room_kind) 클라이언트에게 보낼 일이 없다
        # (사설방은 같은 모델을 여러 번 낼 수 있다: C-32). 그래서 duplicate_model 은 서버의 에러 표에도 없다
        codes = set(re.findall(r'RulesError\("([a-z_]+)"', self.sim_source("rules.py"))) - {"bad_owner", "bad_bundle", "training_room_is_personal", "duplicate_model"}
        self.assertGreaterEqual(len(codes), 8)
        self.assertEqual(sorted(c for c in codes if c not in hubmod.ERRORS), [], "sim.rules 의 오류 코드가 hub.ERRORS 에 없음")
        for code in codes:
            self.assertIn(f"| `{code}` | 유지 |", self.doc)


class UpdateDocTests(unittest.TestCase):
    """클라이언트 업데이트(런처) 섹션이 실제 코드와 어긋나지 않는지 본다."""

    @classmethod
    def setUpClass(cls):
        cls.doc = read_doc()
        cls.cfg = hubmod.Config()

    def test_메시지가_문서에_있다(self):
        for mtype in ("update_info", "update_get", "update_chunk"):
            self.assertIn(f"`{mtype}`", self.doc, mtype)
            self.assertIn(f'"type":"{mtype}"', self.doc, f"{mtype} 의 예시가 없음")

    def test_수치(self):
        c = self.cfg
        self.assertIn(f"연결한 지 {int(c.update_session)}초가 지나면", self.doc)
        self.assertIn(f"| 한 연결이 받는 총량 | {c.update_bytes_per_conn // (1024 * 1024)}MiB", self.doc)
        self.assertIn(f"{updatesmod.MAX_TOTAL // (1024 * 1024)}MiB 이하여야 서버가 제공한다", self.doc)
        self.assertIn(f"`length`는 기본이자 최대 `chunk_size`", self.doc)

    def test_매니페스트_예시의_키가_실제와_같다(self):
        import json
        from launcher import manifest
        m = re.search(r'^\{"commit":.*\}$', self.doc, re.MULTILINE)
        self.assertIsNotNone(m, "문서에 매니페스트 예시가 없음")
        example = json.loads(m.group(0).replace(", ...]", "]"))
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "client"))
            with open(os.path.join(tmp, "client", "a.py"), "wb") as f:
                f.write(b"x")
            real = manifest.build(tmp, "v1", "c")
        self.assertEqual(sorted(example), sorted(real))
        self.assertEqual(sorted(example["files"][0]), sorted(real["files"][0]))
        self.assertEqual((example["format"], example["product"]), (manifest.FORMAT, manifest.PRODUCT))

    def test_런처가_지킬_규칙의_경로_폴더가_코드와_같다(self):
        from launcher import manifest
        for top in manifest.MANAGED_DIRS:
            self.assertIn(f"`{top}`", self.doc)
        self.assertIn("`client/`, `sim/`, `sdk/`, `common/`", self.doc)


if __name__ == "__main__":
    unittest.main()

    def test_채널(self):
        """런처 코드 채널 설명이 실제 코드와 어긋나지 않는다."""
        from launcher import manifest
        self.assertIn("`channel`", self.doc)
        self.assertIn(f"`{manifest.CODE_PRODUCT}`", self.doc)
        self.assertIn(f"`{manifest.PRODUCT}`", self.doc)
        self.assertIn("`min_exe`", self.doc)
        self.assertIn(", ".join(f"`{d}`" for d in manifest.CODE_DIRS), self.doc)
        self.assertIn('{"type":"update_info","channel":"code"}', self.doc)
        self.assertIn("update_public_key.txt", manifest.CODE_EXCLUDED_NAMES)    # 문서가 "뺀다"고 쓴 신뢰의 뿌리가 실제로 빠진다
        self.assertIn("update_public_key.txt", self.doc)
        self.assertEqual(sorted(manifest.PRODUCT_DIRS), sorted([manifest.PRODUCT, manifest.CODE_PRODUCT]))

    def test_채널_오류_코드는_표에_있다(self):
        for code in ("bad_message", "no_update", "no_such_file", "update_limit"):
            self.assertIn(f"| `{code}` |", self.doc)

    def test_채널을_안_보내면_응답에_channel_이_없다고_적었다(self):
        self.assertIn("한 글자 다르지 않다", self.doc)

