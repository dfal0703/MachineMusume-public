"""아이콘 원본(투명 배경 PNG) 셋을 런처와 게임에 쓸 파일들로 바꾼다. Pillow 가 필요하다.

    python tools/launcher_gui/assets/make_icons.py "런처 사각형 아이콘.png" "exe 원형 아이콘.png" "달리기 아이콘.png"
    (순서: 런처 사각형, exe 원형, 달리기)

**런처와 게임(실제로 실행되는 exe)의 아이콘은 섞지 않는다.**

- **런처**(`MachineMusume.exe`, 런처 창) 는 **런처 사각형 아이콘만** 쓴다. 이 폴더에 만든다.
    `launcher_icon.ico`(16~256 픽셀 일곱 크기): exe 파일의 아이콘(탐색기), 런처 창의 제목 줄(상단바)과 작업 표시줄
    `launcher_logo_64.png`, `_96.png`, `_128.png`: 런처 창의 제목 옆 로고(화면 배율에 맞춰 고른다. tk 는 그림을 부드럽게 줄이지 못해서 크기별로 만든다)
    `launcher_icon.png`(256 픽셀): `.ico` 를 못 읽는 옛 경로의 대비
- **게임**(클라이언트 창, 경기 화면) 은 **원형 exe 아이콘**과 **달리기 아이콘**만 쓴다. `client/assets/` 에 만든다.
    `app_icon.ico`(원형, 16~256 픽셀 일곱 크기): 제목 줄(상단바)과 작업 표시줄
    `app_run.png`(달리기, 높이 192, 가로로 긴 그림이라 비율 그대로): 제목 옆 로고

원본은 저장소에 넣지 않는다(크다). 결과물(작은 파일들)만 커밋한다.
"""
import os
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
CLIENT_ASSETS = os.path.join(REPO, "client", "assets")
SIZES = [(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]


def trimmed(path, pad=0.0):
    """투명한 여백을 잘라 낸다(가로세로 비율은 그대로, 사방 pad 비율의 여백)."""
    img = Image.open(path).convert("RGBA")
    box = img.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
    if box:
        img = img.crop(box)
    if pad:
        px, py = int(img.width * pad), int(img.height * pad)
        out = Image.new("RGBA", (img.width + 2 * px, img.height + 2 * py), (0, 0, 0, 0))
        out.paste(img, (px, py), img)
        img = out
    return img


def squared(path, pad=0.04):
    """투명 여백을 자르고, 가장 긴 변에 맞춰 정사각형으로 (사방 pad 비율의 여백)."""
    img = trimmed(path)
    side = int(max(img.size) * (1 + 2 * pad))
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    return out


def save_png(img, path, size):
    img.resize((size, size), Image.LANCZOS).save(path, optimize=True)


def main(launcher_png, exe_png, run_png):
    os.makedirs(CLIENT_ASSETS, exist_ok=True)
    made = []
    launcher = squared(launcher_png)
    path = os.path.join(HERE, "launcher_icon.ico")
    launcher.resize((256, 256), Image.LANCZOS).save(path, sizes=SIZES)
    made.append(path)
    for size in (64, 96, 128):
        path = os.path.join(HERE, f"launcher_logo_{size}.png")
        save_png(launcher, path, size)
        made.append(path)
    path = os.path.join(HERE, "launcher_icon.png")
    save_png(launcher, path, 256)
    made.append(path)
    path = os.path.join(CLIENT_ASSETS, "app_icon.ico")
    squared(exe_png).resize((256, 256), Image.LANCZOS).save(path, sizes=SIZES)
    made.append(path)
    run = trimmed(run_png, pad=0.02)
    path = os.path.join(CLIENT_ASSETS, "app_run.png")
    run.resize((round(run.width * 192 / run.height), 192), Image.LANCZOS).save(path, optimize=True)
    made.append(path)
    for path in made:
        print(os.path.relpath(path, REPO), os.path.getsize(path), "bytes")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2], sys.argv[3])
