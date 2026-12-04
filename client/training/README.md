# client/training - 로컬 훈련장

내 모델을 **로컬에** 저장하고, **훈련장 방**에서 봇과 함께 달리게 하며 훈련하고, **대표 모델 3칸**에 올릴 준비를 한다. Qt를 쓰지 않는 **파이썬 라이브러리**다.
서버와 통신하지 않는다. (서버에 올리는 것은 서버의 2단계가 정해지면 `prepare_uploads()`가 만든 묶음을 보낸다.)

**학습 프로그램과의 연결 방식은 이 파이썬 라이브러리가 기본이다**(사용자 동의, 2026-11-16). 다른 언어로 만든 학습 프로그램을 위한 소켓 방식은 나중에 이것 위에 얹는다.
모델 자체는 어떤 언어로 만들어도 된다(번들은 WASM이다). 이 라이브러리를 쓰는 것은 **학습 프로그램**(환경에서 관측을 받아 행동을 내는 쪽)이다.

## 사용자가 정한 훈련장의 성격

([docs/MODEL_INTERFACE.md](../../docs/MODEL_INTERFACE.md)의 결정 4)

- **개인방**이다: 내 모델만 낼 수 있다. 라인 수, 봇, 개인당 출전 모델 수(1~3)를 정한다.
- **로컬**에서 계산하고 로컬에 저장한다. 서버는 관여하지 않는다.
- **한 판을 거칠 때마다 출전한 모델의 세대가 1 오르고, 그 판이 훈련 데이터로 저장된다.** 봇은 세대가 오르지 않는다. 중단한 판은 세지 않는다.
- 환경은 **보상을 주지 않는다.** 무엇을 좋게 볼지는 학습 프로그램이 정한다.
- 대표 모델로 **등록할 때 한 번에** 서버에 올린다(칸 1~3).

## 쓰는 법

```python
from client.training import ModelStore, TrainingGround

store = ModelStore()                              # 사용자 설정 폴더의 models/ (ModelStore(폴더)로 바꿀 수 있다)
me = store.create("내 모델")                       # 번들 없이 시작해도 된다 (학습 중인 모델)

ground = TrainingGround(store, [me.id], bots=("stander", "lurcher"), weather="rain")
for episode in range(100):
    obs = ground.reset()                          # 새 판. obs: (38,)
    done = False
    while not done:
        obs, done, info = ground.step(my_policy(obs))      # 행동: (10,), [-1, 1]. info 에는 보상이 없다
    print(info["generations"])                    # {"m1": 세대}  <- 판이 끝나는 이 step 에서 세대가 오르고 데이터가 저장됐다

store.save_bundle(me.id, packed)                  # 학습한 가중치를 모델 번들로 저장 (sdk.bundle.pack_mlp)
store.assign_slot(1, me.id)                       # 대표 모델 1번 칸에 둔다
plan = store.prepare_uploads()                    # 칸 전체를 서버에 올릴 수 있는지 검사하고 묶는다 (보내지는 않는다)
```

**학습하는 동안 보기**: `folder = ground.show()` 를 부르면 경기 화면(`client.viewer --live`)이 따로 떠서, 판이 끝날 때마다 그 판을 재생한다(`show(every=5)` 면 5판에 한 번). 학습은 화면을 기다리지 않는다. `ground.close()`(또는 `with` 문)로 창을 닫고 임시 폴더를 지운다. 자세한 것은 [client/viewer/README.md](../viewer/README.md).

**모델 파이썬 코드 작성 규칙**(관측·행동 표, 가중치 형식, 한도와 측정한 연산량, 오류 메시지, 완성된 예): [model_code_rules.txt](./model_code_rules.txt). 게임의 **모델 만들기** 탭에서도 읽는다. 업데이트에서 `.md`는 빠져서(`launcher/manifest.py`) 설치본에는 이 `.txt`만 간다. 값이 코드와 어긋나지 않는지, 문서의 예가 실제로 도는지는 `test_rules_doc.py`가 본다.

**돌아가는 예제**: [example_learner.py](./example_learner.py) (`python -m client.training.example_learner --iterations 10 --duration 4`). 가장 단순한 언덕 오르기로 위의 흐름을 모두 거친다.
이것은 라이브러리 쓰는 법을 보여 주는 것이고, 잘 달리게 만드는 학습법이 아니다.

### 모델을 둘 이상 낼 때 (개인당 출전 모델 수 2~3)

```python
ground = TrainingGround(store, [a.id, b.id, c.id])
obs = ground.reset()                              # obs: (3, 38)
obs, done, info = ground.step(actions)            # actions: (3, 10), info["distance"] 등은 모델마다의 목록
```

한 판은 내 모델들이 모두 결승선을 지나거나 제한 시간이 되면 끝나고, **모델마다** 세대가 1씩 오르며 **각자의** 훈련 데이터가 저장된다. 라인이 떨어져 있어서 한 모델의 움직임이 다른 모델에 영향을 주지 않는다(시험).

### 번들이 이미 있는 모델은 학습 프로그램 없이도 달린다

```python
info = ground.play(seed=1)       # 저장된 번들의 정책이 샌드박스에서 유닛을 조종해 한 판을 달린다 (경기와 같은 실행기, 같은 한도)
```

`python -m client.training play m1 --bots stander,lurcher`. 같은 시드의 `sim.race` 경기와 달린 거리가 같다(시험). 이 판도 한 판이라 세대가 오르고 데이터가 저장된다.

## 구성

| 파일 | 역할 |
|---|---|
| `store.py` | `ModelStore`: 모델, 세대, 대표 모델 칸, 업로드 준비, 훈련 데이터 저장·읽기 |
| `ground.py` | `TrainingGround`: 훈련장 방. 한 판의 시작과 끝, 세대 올리기, 훈련 데이터 기록, `play()` |
| `records.py` | 훈련 랭킹의 기록(공식 조건, 좋고 나쁨, 검사). `store.py`가 저장하고 `ground.py`가 판마다 남긴다 |
| `cli.py` | `python -m client.training`: 목록, 가져오기, 칸, 업로드 검사, 달리기, 훈련 데이터, 지우기 |
| `example_learner.py` | 학습 프로그램이 이 라이브러리를 쓰는 최소한의 예 |
| `model_code_rules.txt` | **모델 파이썬 코드 작성 규칙**(마크다운 문법의 글). 게임의 모델 만들기 탭이 보여 주고, `.txt`라서 업데이트로 배포된다. `test_rules_doc.py`가 코드와의 일치와 완성된 예의 실행을 본다 |
| `gui_worker.py` | 게임 화면의 **훈련장 탭**이 별도 프로세스로 띄우는 실행기: 번들이 있는 모델이 봇과 달리거나(`play`) 예제 학습기가 학습한다(`example`). 한 줄에 JSON 하나로 판마다 알리고, 판을 경기 화면(`show()`)으로 보여 주며, 표준 입력의 `stop` 이나 입력이 닫히면 멈춘다 |
| `test_*.py` | 단위 테스트 |

환경 자체는 [sim/training.py](../../sim/training.py)의 `TrainingEnv`(조종하는 유닛 수 `units`)이고, 방 규칙은 [sim/rules.py](../../sim/rules.py)의 `RoomOptions`다.

## 저장소 (`ModelStore`)

기본 위치는 사용자 설정 폴더의 `models/`다(Windows `%APPDATA%\MachineMusume\models`, 그 밖 `~/.config/machinemusume/models`. 환경 변수 `MACHINEMUSUME_CONFIG_DIR`로 바꾼다).

```
models/
  slots.json            {"1": "m3", "2": null, "3": "m1"}     대표 모델 칸 1~3에 둔 로컬 모델
  m1/
    meta.json           {"id", "name", "generation", "created", "updated"}
    bundle.mmb          모델 번들 (없을 수 있다: 아직 학습 중인 모델)
    episodes/g000012.npz   세대 12가 된 판의 훈련 데이터
```

| 하는 일 | 함수 |
|---|---|
| 모델 | `create(name, bundle=None)`, `import_bundle(blob, name=None)`, `models()`, `get(id)`, `rename`, `delete`, `bundle(id)` |
| 번들 저장 | `save_bundle(id, blob)`: 학습한 모델을 현재 번들로 저장한다. **이전 번들은 덮어쓴다** |
| 세대 | `bump_generation(id, by=1)`. 훈련장이 판마다 부른다 |
| 대표 모델 칸 | `slots()`, `assign_slot(칸, id)`, `clear_slot(칸)`, `slot_of(id)` |
| 서버에 올릴 준비 | `prepare_uploads()` |
| 훈련 데이터 | `episodes(id)`, `load_episode(id, 세대)`, `prune_episodes(id, keep)`, `episodes_size(id)` |

- **세대**는 `meta.json`이 기준이고 번들의 `manifest.generation`에도 같이 적는다(서버에 올라가는 것이 번들이라서). 어긋나면(저장 도중에 꺼진 경우) 큰 쪽을 따른다. **세대는 줄지 않는다**: 세대가 낮은 번들을 저장하면 저장소의 세대로 올려서 저장한다. 세대는 경기 결과에 영향이 없다.
- **대표 모델 칸**: 같은 칸에 다시 두면 덮어쓴다. **같은 모델을 여러 칸에 둘 수 있다**(사설방에서 같은 모델을 여러 번 내려면 서로 다른 칸에 둔다. `slot_of`는 가장 작은 칸, `slots_of`는 모두). 칸에 두는 것은 **서버에 올리는 것이 아니다.**
- **`prepare_uploads()`**: 칸마다 번들이 있는지, 이 게임의 모델인지(interface와 관측·행동 길이), 샌드박스에서 실제로 도는지, **스텝당 연산량이 등록 기준 1,000,000 이하인지**(사용자 결정)를 확인한다. 같은 모델이 여러 칸에 있어도 문제가 아니다(사설방은 같은 모델을 여러 번 낼 수 있다). 하나라도 문제면 `plan.ok`가 거짓이고 칸 번호와 이유가 문제마다 있다. 비어 있는 칸은 문제가 아니다. 서버로 보내지 않는다.
- 모든 파일은 임시 파일에 쓴 뒤 바꿔치기해서 쓰다가 끊겨도 옛 파일이 남는다. 상태를 메모리에 들고 있지 않고 매번 디스크에서 읽는다.
- 모델 번호(`m1`, `m2`...)는 모양을 엄격히 확인해서 경로를 벗어날 수 없다(시험). 한 저장소에 모델 100개까지.

## 훈련 데이터

판이 끝날 때마다 **모델마다** 하나의 `.npz`가 `episodes/g<세대>.npz`로 저장된다(그 판으로 모델이 된 세대).

| 배열 | 모양 | 내용 |
|---|---|---|
| `obs` | (T, 38) float32 | 각 스텝에서 행동을 고르기 전의 관측 |
| `act` | (T, 10) float32 | 그 스텝에 **환경이 실제로 쓴** 행동 (NaN과 ±무한대는 0, 나머지는 [-1, 1]로 잘림) |
| `distance` | (T,) float32 | 그 스텝을 마친 뒤 앞으로 간 거리(m) |
| `meta` | JSON 문자열 | 시드, 날씨, 트랙 길이, 제한 시간, 봇, 완주 여부, 최종 거리, 같은 방의 모델들, 시각 |

- **보상은 저장하지 않는다**(환경에 보상이 없다). 학습 프로그램이 이 데이터로 자기 목표를 계산한다.
- **pickle을 쓰지 않는다.** 남이 준 파일을 열다가 코드가 실행되지 않는다(시험).
- **크기**: 한 판에 모델마다 제어 스텝(50Hz)당 약 0.16KB라서, **30초 판이 약 235KB**(실측: 6초 판 47KB)다. 모델마다 최근 200판만 남기고(`keep_episodes`, 기본 200) 오래된 것부터 지우므로 모델 하나가 최대 약 47MB다. 끄려면 `record=False`.
- 읽을 수 없는 파일은 목록에서 건너뛰고, `load_episode`로 읽으면 `corrupt_episode`다.

## 훈련 랭킹의 기록

훈련장 판이 끝날 때마다 출전한 **모델마다** 그 판의 결과가 모델의 **최고 기록**(`models/<id>/records.json`, 날씨마다 하나)과 겨룬다. 더 좋을 때만 바뀐다. 보여 주고 서버에 올리는 것은 게임의 **랭킹** 탭이 한다([client/README.md](../README.md)).

- **공식 조건의 판만 기록이 된다**: 트랙 50m, 제한 시간 30초(경기의 기본값, `records.OFFICIAL_*`. 같은지는 `test_records.py`가 본다). 날씨는 맑음·비·황사마다 따로다. 봇과 라인 수는 조건이 아니다(라인이 떨어져 있어서 내 기록에 영향이 없다).
- **좋고 나쁨**: 결승선을 넘은 기록이 먼저이고 빠른 쪽이 낫다. 못 넘었으면 멀리 간 쪽이 낫다(경기의 순위 규칙과 같다). **한 번이라도 넘었으면 넘은 것이다**(`sim.race`와 같다. `TrainingEnv`의 `info["finished"]`는 마지막 순간의 위치로 가리므로 쓰지 않는다).
- `ground.last_records`: 방금 끝난 판에서 **새로 세운** 최고 기록 {모델 번호: 기록}. 새 기록이 없으면 비어 있다. 기록을 못 써도(디스크 오류) 훈련은 계속된다. `record=False`(훈련 데이터를 남기지 않음)여도 기록은 남는다.
- `store.records(모델)`, `store.update_record(모델, 기록)`(더 좋을 때만 바꾸고 True), `store.best_records()`(날씨마다 모든 모델 중 최고). 저장 파일이 망가져도 읽기는 죽지 않는다(올바른 항목만 읽는다).
- **운이 섞인다**: 시드가 판마다 달라서 장애물 배치가 다르다(사용자가 "훈련장 판의 최고 기록"으로 정했다, 2026-11-18). 같은 조건으로 공정하게 겨루려면 서버가 같은 코스에서 대표 모델을 달리게 해야 한다(표준 코스. 정하지 않았다).
- **이 기록은 본인이 알리는 값이고 서버가 확인하지 않는다**: 저장 파일을 고치면 거짓 기록도 만들 수 있다.

## 규칙을 어기면

방을 만들 때 `sim.rules.RulesError`: `empty_lineup`(모델 없음), `duplicate_entry`(같은 모델 두 번), `duplicate_model`(내용이 같은 모델. **훈련장만**: 사설방은 같은 모델을 여러 번 낼 수 있다), `too_many_models`(개인당 출전 모델 수 초과), `too_many_units`(라인 수 초과), `bad_room_kind`(훈련장이 아닌 방). 없는 모델은 `StoreError("no_such_model")`. 오류는 모두 사용자에게 보여 줄 한국어 `.message`가 있다.

## 한계와 아직 정하지 않은 것

- **같은 모델을 두 프로세스가 동시에 훈련하지 않는다고 가정한다.** 파일 쓰기는 원자적이지만 세대 올리기는 읽고-더하고-쓰기라서, 동시에 올리면 한 번이 사라질 수 있다. 화면(앞으로 만들 것)과 학습 프로그램이 같은 모델을 동시에 훈련하게 되면 잠금을 더한다.
- **판이 진행되는 중간을 실시간으로 보여 주지는 않는다.** `show()`는 끝난 판을 재생한다. 진행 중인 판의 지금 모습은 `ground.poses()`로 얻을 수 있지만 화면에 잇지는 않았다.
- **다른 언어의 학습 프로그램을 위한 통신 방식(소켓)은 없다.** 파이썬 라이브러리가 기본이고 소켓은 나중에 얹는다. 모델 번들은 언어와 무관하다.
- 이 PC에서 확인한 것은 환경과 저장소의 동작이다. **유닛이 학습으로 서는 것은 확인했고, 걷는 것은 박자 입력이 있을 때 0.5~0.7m/s 까지 확인했다. 달리기와 설계 목표 속도는 확인하지 못했다**(`tools/research/README.md`. 이 라이브러리의 예제는 API 사용법이지 학습이 성공한다는 증거가 아니다).
- `save_bundle`은 이전 번들을 덮어쓴다(기록을 남기지 않는다). 좋은 모델을 잃고 싶지 않으면 `import_bundle`로 사본을 만들어 두면 된다.
- 서버에 올리는 통신은 없다. 대표 모델을 올리는 메시지 형식은 서버 PC가 정한다. `prepare_uploads()`가 그 입력(칸, 이름, 세대, 번들 바이트)을 만든다.

## 시험

```
python -m unittest discover -s client/training -t .      # 저장소, 훈련장 방, 명령줄, 예제 (178개. numpy, wasmtime, mujoco 필요)
python -m unittest discover -s sim                       # 환경(TrainingEnv units) 시험 포함
```
