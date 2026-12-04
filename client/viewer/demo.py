"""뷰어를 시험하고 보여 주기 위한 데모 경기. **봇들을 한 방에 넣고** 방 규칙(sim.rules)대로 sim.race 로 계산한다.

실제 서버의 방 경기와 같은 경로다. 사용자 모델은 없고 봇(sim/bots/)만 나온다. 유닛이 5개를 넘으면 같은 봇이 되풀이되고
"쏠림이 2" 처럼 번호가 붙는다.
"""
from sim import bots
from sim.arena import ArenaConfig
from sim.rules import RoomOptions, run_room_race


def demo_race(n=6, seed=1, weather="clear", duration=None):
    """(RaceResult, 리플레이 바이트)."""
    all_ids = bots.ids()
    options = RoomOptions(kind="private", lanes=max(n, 1), bots=tuple(all_ids[i % len(all_ids)] for i in range(n)))
    cfg = ArenaConfig(weather=weather) if duration is None else ArenaConfig(weather=weather, duration=duration)
    res = run_room_race(options, [], seed=seed, config=cfg)
    return res.race, res.race.replay
