"""모델 번들을 만들고, 시험하고, 샌드박스에서 실행하는 코드. 설명은 sdk/README.md.

저장소 루트가 import 경로에 있으면 `from sdk import bundle, runner` 로 쓴다.
(일반 패키지로 두는 이유는 common/__init__.py 와 같다: 같은 이름의 `sdk` 패키지가 설치돼 있어도 이쪽이 먼저 잡히게 하려는 것)
"""
