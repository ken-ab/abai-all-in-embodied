@rem Shared by the launchers (call "%~dp0_env.cmd"): sets REBOT_PYTHON and UTF-8 mode. The caller has run chcp 65001.
@rem Which Python: B601_PYTHON, else the one setup.cmd wrote to state\python.txt, else <repo>\.venv-lerobot.
@rem The runtime folder (PCAN, FFmpeg) comes from the rig file.
set "PYTHONUTF8=1"
set "REBOT_PYTHON="
if defined B601_PYTHON set "REBOT_PYTHON=%B601_PYTHON%"
if not defined REBOT_PYTHON if exist "%~dp0..\state\python.txt" set /p REBOT_PYTHON=<"%~dp0..\state\python.txt"
if not defined REBOT_PYTHON set "REBOT_PYTHON=%~dp0..\.venv-lerobot\Scripts\python.exe"
if not exist "%REBOT_PYTHON%" (
    echo 找不到装好 LeRobot 的 Python。先双击平台文件夹里的 setup.cmd。
    exit /b 1
)
exit /b 0
