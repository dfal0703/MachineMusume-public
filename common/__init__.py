"""클라이언트, 서버, 런처가 같이 쓰는 코드. 규칙은 common/README.md.

저장소 루트가 import 경로에 있으면 `from common import wire` 로 쓴다.
(일반 패키지로 두는 이유: 이 폴더에 __init__.py 가 없으면 같은 이름 `common` 패키지가 설치돼 있을 때 그쪽이 먼저 잡힐 수 있다)
"""
