"""방(훈련장, 사설방)의 규칙: 대표 모델 수, 개인당 출전 모델 수, 라인 수, 봇, 중복 금지, 세대. 설명은 sim/README.md.

네트워크와 저장소를 모르는 **순수한 규칙**이다. 서버가 이 코드로 방 옵션과 출전 명단을 권위 있게 검사하고,
클라이언트도 같은 코드로 미리 검사해서 화면에 이유를 보여 줄 수 있다.

    options = RoomOptions(kind="private", models_per_player=2, lanes=8, bots=("lurcher", "stander"), open=True)
    lineup = build_lineup(options, [Entry("alice", 1, bundle_a1), Entry("alice", 3, bundle_a3), Entry("bob", 2, bundle_b2)])
    result = run_room_race(options, entries, seed=1)     # 봇까지 포함해서 경기를 계산한다
    result.credits()                                      # 훈련장이면 이 판으로 세대가 오르는 모델들

규칙 (사용자 결정):
- **대표 모델은 사용자마다 3개까지** 등록할 수 있다. 칸(slot) 번호 1~3이고, 같은 칸에 다시 올리면 덮어쓴다.
- 방은 두 종류다.
    - **훈련장(training)**: **개인방**이다. 한 사람의 모델만 낼 수 있고 다른 사람이 들어오지 못한다. 한 판을 거칠 때마다 그 판에 출전한
      모델의 **세대가 오르고**, 그 판이 학습 데이터에 반영된다.
    - **사설방(private)**: 학습과 관계없이 승부를 내는 방이다. 방을 **열면** 다른 플레이어가 입장할 수 있다. 세대도 학습 데이터도 **반영되지 않는다**.
- 두 방 모두 **라인 수**(트랙수), **개인당 출전 가능 모델 수**(1~3), **봇**을 설정한다.
- **같은 모델 중복 출전**: **사설방은 내용이 같은 모델을 여러 번 낼 수 있다** (칸만 바꿔 내거나, 다른 사람이 같은 모델을 내도 된다. 사용자 결정).
  **훈련장은 한 번만** 낼 수 있다 (한 판에 세대가 한 번씩 오르는 규칙과 맞추려는 것이다). 어느 방이든 같은 사람의 **같은 칸을 두 번** 내는 것(`duplicate_entry`)은 안 된다.
"""
import hashlib
from dataclasses import dataclass, field

from sdk import bundle as _bundle

from . import bots as _bots

MAX_REPRESENTATIVE_MODELS = 3                 # 사용자당 등록할 수 있는 대표 모델 수 (칸 1~3)
MODELS_PER_PLAYER_MIN, MODELS_PER_PLAYER_MAX = 1, 3
MAX_UNITS = 32                                  # 한 경기에 들어갈 수 있는 유닛(사람 모델 + 봇)의 수. sim.race 의 한도와 같다
LANES_MIN, LANES_MAX = 1, MAX_UNITS
DEFAULT_LANES = 8
MAX_OWNER_CHARS = 32
ROOM_KINDS = {"private": "사설방", "training": "훈련장"}


class RulesError(ValueError):
    """규칙에 어긋난다. code 는 짧은 영문 식별자, message 는 사용자에게 보여 줄 설명이다."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def check_slot(slot):
    """대표 모델 칸 번호(1~3)를 검사한다. 통과하면 그대로 돌려준다."""
    if not _is_int(slot) or not (1 <= slot <= MAX_REPRESENTATIVE_MODELS):
        raise RulesError("bad_slot", f"대표 모델 칸은 1~{MAX_REPRESENTATIVE_MODELS} 이어야 한다 (받은 값: {slot!r})")
    return slot


@dataclass(frozen=True)
class RoomOptions:
    kind: str = "private"            # "private"(사설방) | "training"(훈련장, 개인방)
    models_per_player: int = 1       # 개인당 출전 가능 모델 수 (1~3)
    lanes: int = DEFAULT_LANES       # 라인 수(트랙수): 한 경기에 나갈 수 있는 유닛(사람 모델 + 봇)의 최대 수
    bots: tuple = ()                 # 방에 넣는 봇의 id 들 (같은 봇을 여러 번 넣을 수 있다)
    open: bool = False               # 방을 열어 다른 플레이어가 입장할 수 있게 한다. 사설방에만 있다

    def __post_init__(self):
        if self.kind not in ROOM_KINDS:
            raise RulesError("bad_room_kind", f"방 종류는 {sorted(ROOM_KINDS)} 중 하나여야 한다 (받은 값: {self.kind!r})")
        if not _is_int(self.models_per_player) or not (MODELS_PER_PLAYER_MIN <= self.models_per_player <= MODELS_PER_PLAYER_MAX):
            raise RulesError("bad_models_per_player",
                             f"개인당 출전 가능 모델 수는 {MODELS_PER_PLAYER_MIN}~{MODELS_PER_PLAYER_MAX} 이어야 한다 (받은 값: {self.models_per_player!r})")
        if not _is_int(self.lanes) or not (LANES_MIN <= self.lanes <= LANES_MAX):
            raise RulesError("bad_lanes", f"라인 수는 {LANES_MIN}~{LANES_MAX} 이어야 한다 (받은 값: {self.lanes!r})")
        if not isinstance(self.open, bool):
            raise RulesError("bad_open", f"open 은 참/거짓이어야 한다 (받은 값: {self.open!r})")
        if self.open and self.kind == "training":
            raise RulesError("training_room_is_personal", "훈련장은 개인방이라 열어서 다른 플레이어를 들일 수 없다")
        if isinstance(self.bots, (str, bytes)) or not isinstance(self.bots, (list, tuple)):
            raise RulesError("bad_bots", "봇은 id 의 목록이어야 한다")
        object.__setattr__(self, "bots", tuple(self.bots))
        for b in self.bots:
            try:
                _bots.get(b)
            except _bots.BotError:
                raise RulesError("unknown_bot", f"없는 봇 {b!r} (가능: {', '.join(_bots.ids())})") from None
        if len(self.bots) > self.lanes:
            raise RulesError("too_many_units", f"봇({len(self.bots)}개)이 라인 수({self.lanes})보다 많다")

    @property
    def kind_label(self):
        return ROOM_KINDS[self.kind]

    @property
    def is_personal(self):
        """개인방인가: 한 사람의 모델만 낼 수 있고 다른 사람이 들어오지 못한다 (훈련장)."""
        return self.kind == "training"

    @property
    def allows_same_model(self):
        """내용이 같은 모델을 한 방에 여러 번 낼 수 있는가 (사설방만). 훈련장은 한 번만이다."""
        return self.kind == "private"

    @property
    def counts_for_training(self):
        """이 방의 경기가 모델의 세대와 학습 데이터에 반영되는가 (훈련장만)."""
        return self.kind == "training"

    @property
    def joinable(self):
        """다른 플레이어가 입장할 수 있는가 (열린 사설방)."""
        return self.kind == "private" and self.open

    def to_dict(self):
        return {"kind": self.kind, "models_per_player": self.models_per_player, "lanes": self.lanes,
                "bots": list(self.bots), "open": self.open}

    @staticmethod
    def from_dict(d):
        """프로토콜로 받은 값에서 만든다. 모르는 키는 무시하고, 없는 키는 기본값을 쓴다. 값이 이상하면 RulesError."""
        if not isinstance(d, dict):
            raise RulesError("bad_room_options", "방 옵션은 객체여야 한다")
        kwargs = {k: d[k] for k in ("kind", "models_per_player", "lanes", "bots", "open") if k in d}
        return RoomOptions(**kwargs)


@dataclass(frozen=True)
class Entry:
    """사람이 낸 모델 하나: 누가(owner), 대표 모델 몇 번 칸(slot)의 것을(서버가 보관 중인 것), 번들 바이트."""
    owner: str
    slot: int
    bundle: bytes


@dataclass(frozen=True)
class Lane:
    lane: int
    label: str          # 화면에 보일 이름. 사람 모델은 "아이디"(한 사람이 둘 이상 내면 "아이디#칸"), 봇은 봇 이름
    owner: str          # 사람 모델의 주인. 봇이면 ""
    slot: int           # 사람 모델의 대표 모델 칸. 봇이면 0
    bot_id: str         # 봇의 id. 사람 모델이면 ""
    bundle: bytes

    @property
    def is_bot(self):
        return bool(self.bot_id)


@dataclass(frozen=True)
class Lineup:
    options: RoomOptions
    lanes: tuple = field(default=())

    def bundles(self):
        return [ln.bundle for ln in self.lanes]

    def to_dict(self):
        """JSON 으로 보낼 수 있는 요약 (번들 바이트 제외)."""
        return [{"lane": ln.lane, "label": ln.label, "owner": ln.owner, "slot": ln.slot, "bot_id": ln.bot_id} for ln in self.lanes]


def model_fingerprint(blob):
    """같은 모델인지 가르는 지문: 모델 본체(policy.wasm)와 데이터(data.bin)의 해시.

    이름이나 **세대 표시**처럼 모델이 아닌 부분이 달라도 같은 모델이면 지문이 같다. 그래서 세대가 올라간 뒤에도 같은 모델을
    다른 칸에 올려 중복 출전하는 것을 막을 수 있다. 번들로 읽을 수 없으면 바이트 전체의 해시다.
    """
    try:
        b = _bundle.read_bundle(bytes(blob))
        return hashlib.sha256(b.wasm + b"\x00" + b.data).digest()
    except _bundle.BundleError:
        return hashlib.sha256(bytes(blob)).digest()


def build_lineup(options, entries):
    """방 옵션과 출전 모델(entries)을 검사해서 라인 배정(Lineup)을 만든다. 사람 모델이 먼저, 봇이 뒤에 온다.

    검사: 칸 번호, **같은 칸의 중복**(같은 주인의 같은 칸, 어느 방이든), **내용이 같은 모델의 중복**(**훈련장만**. 사설방은 같은 모델을 여러 번 낼 수 있다),
    **개인당 출전 가능 모델 수**, **훈련장은 한 사람만**, **라인 수**. 어긋나면 RulesError. 라인 순서는 입력 순서 그대로다. 섞고 싶으면 부르는 쪽이 entries 의 순서를 정한다.
    """
    if not isinstance(options, RoomOptions):
        raise TypeError("RoomOptions 가 필요하다")
    seen, contents, per_owner = set(), {}, {}
    for e in entries:
        if not isinstance(e, Entry):
            raise TypeError("Entry 가 필요하다")
        if not isinstance(e.owner, str) or not e.owner or len(e.owner) > MAX_OWNER_CHARS or not e.owner.isprintable():
            raise RulesError("bad_owner", f"주인 아이디는 1~{MAX_OWNER_CHARS}자의 출력 가능한 문자열이어야 한다 (받은 값: {e.owner!r})")
        check_slot(e.slot)
        if not isinstance(e.bundle, (bytes, bytearray)) or not e.bundle:
            raise RulesError("bad_bundle", f"{e.owner} 의 {e.slot}번 칸 모델 번들이 비어 있다")
        if (e.owner, e.slot) in seen:
            raise RulesError("duplicate_entry", f"{e.owner} 의 {e.slot}번 칸 모델을 두 번 낼 수 없다")
        seen.add((e.owner, e.slot))
        if not options.allows_same_model:
            digest = model_fingerprint(e.bundle)
            if digest in contents:
                first = contents[digest]
                raise RulesError("duplicate_model",
                                 f"{options.kind_label}에서는 같은 모델을 한 번만 낼 수 있다 ({first[0]} 의 {first[1]}번 칸과 {e.owner} 의 {e.slot}번 칸이 같은 모델이다)")
            contents[digest] = (e.owner, e.slot)
        per_owner[e.owner] = per_owner.get(e.owner, 0) + 1
        if per_owner[e.owner] > options.models_per_player:
            raise RulesError("too_many_models",
                             f"{e.owner} 는 이 방({options.kind_label})에 모델을 {options.models_per_player}개까지만 낼 수 있다")
    if options.is_personal and len(per_owner) > 1:
        raise RulesError("training_room_is_personal", f"{options.kind_label}은 개인방이라 한 사람의 모델만 낼 수 있다 ({', '.join(sorted(per_owner))})")
    total = len(entries) + len(options.bots)
    if total < 1:
        raise RulesError("empty_lineup", "출전하는 모델이 하나도 없다")
    if total > options.lanes:
        raise RulesError("too_many_units", f"출전 유닛({total}개)이 라인 수({options.lanes})를 넘는다")

    lanes = []
    for e in entries:
        label = e.owner if per_owner[e.owner] == 1 else f"{e.owner}#{e.slot}"
        lanes.append(Lane(len(lanes), label, e.owner, e.slot, "", bytes(e.bundle)))
    counts = {}
    for bot_id in options.bots:
        counts[bot_id] = counts.get(bot_id, 0) + 1
        name = _bots.get(bot_id).name
        label = name if options.bots.count(bot_id) == 1 else f"{name} {counts[bot_id]}"   # 같은 봇을 여럿 넣으면 번호를 붙인다
        lanes.append(Lane(len(lanes), label, "", 0, bot_id, _bots.bundle(bot_id)))
    return Lineup(options=options, lanes=tuple(lanes))


def generation_credits(lineup):
    """끝난 한 판으로 세대가 오르는 모델들: [{"owner", "slot", "delta"}]. **훈련장에서만**, **사람 모델만**(봇은 제외) 1씩이다.

    사설방은 학습과 관계없이 승부만 내는 방이라 빈 목록이다. 중단된(RaceCancelled) 판은 끝난 판이 아니므로 부르지 않는다.
    모델의 세대 표시는 sdk.bundle.bump_generation 으로 올린다.
    """
    if not lineup.options.counts_for_training:
        return []
    return [{"owner": ln.owner, "slot": ln.slot, "delta": 1} for ln in lineup.lanes if not ln.is_bot]


@dataclass
class RoomRaceResult:
    lineup: Lineup
    race: object            # sim.race.RaceResult

    def rows(self):
        """순위대로, 라인 정보(누구의 모델인지, 봇인지)와 경기 결과를 합친 목록."""
        out = []
        for rank, lane_index in enumerate(self.race.ranking, start=1):
            ln, u = self.lineup.lanes[lane_index], self.race.units[lane_index]
            out.append({"rank": rank, "lane": ln.lane, "label": ln.label, "owner": ln.owner, "slot": ln.slot,
                        "bot_id": ln.bot_id, "distance": u.distance, "finished": u.finished, "finish_time": u.finish_time,
                        "dq": u.dq, "dq_message": u.dq_message})
        return out

    def credits(self):
        """이 판으로 세대가 오르는 모델들 (훈련장만). `generation_credits` 참고."""
        return generation_credits(self.lineup)

    def to_dict(self):
        """JSON 으로 보낼 수 있는 요약 (리플레이 제외). 화면은 이것의 race 부분과 리플레이로 경기를 그린다."""
        return {"options": self.lineup.options.to_dict(), "lanes": self.lineup.to_dict(), "race": self.race.to_dict(),
                "rows": self.rows(), "generation_credits": self.credits()}


def run_room_race(options, entries, seed, config=None, replay_hz=25, limits=None, should_stop=None):
    """방 규칙대로 출전 명단을 검사하고(봇 포함) 경기를 끝까지 계산한다. sdk(wasmtime)가 필요하다.

    should_stop 은 sim.race.run_race 의 것과 같다(제어 스텝마다 부르고, 참이면 RaceCancelled).

    결과의 유닛 이름(`race.units[i].name`)은 라인 이름(Lane.label)으로 바뀌어 있다. 그래서 같은 봇이 둘이어도 구분되고,
    사람 모델은 번들 안의 이름이 아니라 주인 아이디로 보인다.
    """
    from . import race
    from .arena import ArenaConfig
    lineup = build_lineup(options, entries)
    kwargs = {"seed": seed, "config": config or ArenaConfig(), "replay_hz": replay_hz}
    if limits is not None:
        kwargs["limits"] = limits
    if should_stop is not None:
        kwargs["should_stop"] = should_stop
    result = race.run_race(lineup.bundles(), **kwargs)
    for ln, u in zip(lineup.lanes, result.units):
        u.name = ln.label
    return RoomRaceResult(lineup=lineup, race=result)
