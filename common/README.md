# common/ - 공용 코드

클라이언트, 서버, 런처가 **같이 쓰는 코드**를 둔다. 통신 메시지 형식 같은 것이 어긋나지 않도록 한곳에 모은다.

## 규칙

- 여기 있는 코드는 양쪽 이상에서 쓰일 때만 둔다. 한쪽에서만 쓰면 그쪽 디렉터리에 둔다.
- Qt, 물리엔진 같은 무거운 의존성을 넣지 않는다. (서버와 런처에도 필요하기 때문)
- 이 디렉터리를 바꾸면 클라이언트와 서버 양쪽이 영향받는다. 같은 `feature/` 브랜치에서 양쪽 변경을 함께 확인한다.

> 쓸 일이 없어지면(공용 코드가 모두 한쪽으로 옮겨지면) 이 디렉터리를 지워도 된다.

## 지금 있는 것

| 파일 | 내용 |
|---|---|
| `wire.py` | 통신 프레이밍: 4바이트 big-endian 길이 + UTF-8 JSON 객체. `encode`, `parse_header`, `decode_body`, `FrameError`, `PROTOCOL_VERSION`, `MAX_FRAME`. 표준 라이브러리만 쓰고 소켓/asyncio에 의존하지 않는다. 규칙은 [docs/PROTOCOL.md](../docs/PROTOCOL.md)의 "프레임". |
| `test_wire.py` | `wire.py`의 단위 테스트. |
| `addrcode.py` | 서버 주소를 화면, 파일, 로그에 그대로 드러내지 않는 **가림막**(`encode`, `decode`, `mask_text`, 이 윈도우 계정에 묶는 `encode_local`). **암호화가 아니다**: 눈에 띄는 노출만 막고 접속한 뒤의 주소(`netstat`)는 숨길 수 없다. 런처 exe 와 클라이언트가 같이 쓴다(클라이언트 PC 가 추가, 2026-11-17). 표준 라이브러리만 쓴다. |
| `test_addrcode.py` | `addrcode.py`의 단위 테스트. |

- 서버 PC가 `server/wire.py`에서 옮겼다. (2026-11-16, 클라이언트 PC와 `C-2`에서 합의)
- **가져다 쓰는 법**: 저장소 루트가 import 경로(`sys.path`)에 있으면 `from common import wire`. 서버는 `server/hub.py`와 `server/machine_server.py`가 루트를 경로에 넣어 준다. 클라이언트는 자기 실행 방식에 맞게 같은 일을 하면 된다. (`common/`은 일반 패키지(`__init__.py`)라서, 같은 이름의 `common` 패키지가 설치돼 있어도 저장소의 것이 먼저 잡히도록 경로 맨 앞에 넣는다.)
- 테스트: `python3 -m unittest discover -s common`
- 규칙 문서(`docs/PROTOCOL.md`)와 어긋나는 변경을 하면 `server/test_protocol_doc.py`가 실패한다.
