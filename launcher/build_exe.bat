@echo off
rem 런처를 exe 로 만든다. 윈도우에서만 된다(리눅스에서는 윈도우용 exe 를 만들 수 없다). 저장소 루트의 어디서 실행해도 된다.
rem   launcher\build_exe.bat
rem 결과: dist\MachineMusumeLauncher.exe  (파이썬이 없는 PC 에서도 실행된다. 클라이언트를 돌릴 파이썬 환경은 따로 필요하다: launcher\README.md "아직 안 한 것")
setlocal
cd /d "%~dp0\.."
if not exist launcher\update_public_key.txt (
  echo 업데이트 서명 공개키 launcher\update_public_key.txt 가 없습니다. 서버 PC 에서 서명 키를 만든 뒤 출력된 공개키를 저장소에 넣어야 합니다. ^(launcher\README.md "서명 키 만들기"^)
  exit /b 1
)
python -m pip install --disable-pip-version-check pyinstaller || exit /b 1
rem 서명된 runtime 목록이 있으면 같이 넣는다(launcher\README.md "실행 환경 검증"). 없으면 runtime 은 검증하지 않는다
set "RTDATA="
if exist launcher\runtime_manifest.json if exist launcher\runtime_manifest.sig set "RTDATA=--add-data launcher\runtime_manifest.json;. --add-data launcher\runtime_manifest.sig;."
python -m PyInstaller --noconfirm --onefile --console --name MachineMusumeLauncher --paths . --add-data "launcher\update_public_key.txt;." %RTDATA% launcher\exe_entry.py || exit /b 1
echo.
echo 만들었습니다: dist\MachineMusumeLauncher.exe
echo 확인: dist\MachineMusumeLauncher.exe --help
