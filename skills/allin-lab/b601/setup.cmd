@echo off
rem First-time setup on a new PC: double-click. Finds (or installs) a Python with LeRobot, then runs
rem platform\b601_setup.py, which detects the arms and cameras, writes rig\local.yaml and puts the
rem shortcuts on the desktop. Nothing here powers or moves the arm. Safe to run again after changing USB ports.
rem With --check it only reports: it installs nothing, so without a Python it says what is missing and stops.
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "CHECK_ONLY="
for %%A in (%*) do if /i "%%~A"=="--check" set "CHECK_ONLY=1"

call "%~dp0platform\_env.cmd" >nul 2>nul
if errorlevel 1 goto install
"%REBOT_PYTHON%" -c "import lerobot, cv2, yaml" >nul 2>nul
if errorlevel 1 goto install
goto run

:install
if defined CHECK_ONLY (echo 没找到装好 LeRobot 的 Python。) else echo 没找到装好 LeRobot 的 Python，要先装一个（放在这个文件夹的 .venv-lerobot 里）。
rem Everything that is missing is said at once, Python first, before the question about the 3 GB.
set "PY312="
py -3.12 -c "" >nul 2>nul && set "PY312=py -3.12"
if not defined PY312 python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" >nul 2>nul && set "PY312=python"
set "LACKING="
if not defined PY312 (
    echo.
    echo 缺 Python 3.12（别的版本不行）。在 PowerShell 里运行：
    echo     winget install -e --id Python.Python.3.12
    echo   也可以下载安装包：https://www.python.org/downloads/release/python-31210/
    set "LACKING=1"
)
where git >nul 2>nul
if errorlevel 1 (
    echo.
    echo 缺 Git（LeRobot 要从 GitHub 下载）。在 PowerShell 里运行：
    echo     winget install -e --id Git.Git
    set "LACKING=1"
)
if defined CHECK_ONLY (
    echo.
    echo （只检查）什么都没有安装。要装就双击 setup.cmd：它会先问要不要新建 Python 环境并安装 LeRobot，约 3 GB。
    echo 本机别处已经有装好 LeRobot 的 Python 时，把那个 python.exe 的完整路径写进 state\python.txt，再运行一次。
    exit /b 1
)
if defined LACKING (
    echo.
    echo 装好以后，再双击一次 setup.cmd。
    pause
    exit /b 1
)
choice /c YN /m "现在新建 Python 环境并安装 LeRobot 吗（要下载约 3 GB，几分钟到半小时）"
if errorlevel 2 exit /b 1
%PY312% -m venv "%~dp0.venv-lerobot"
if errorlevel 1 (
    echo 新建环境失败，看上面的报错。
    pause
    exit /b 1
)
set "REBOT_PYTHON=%~dp0.venv-lerobot\Scripts\python.exe"
"%REBOT_PYTHON%" -m pip install --upgrade pip
"%REBOT_PYTHON%" -m pip install -r "%~dp0platform\requirements.txt"
if errorlevel 1 (
    echo 安装没成功，看上面的报错。网络不好时可以多试几次。
    pause
    exit /b 1
)

:run
set "PYTHONUTF8=1"
"%REBOT_PYTHON%" -u "%~dp0platform\b601_setup.py" %*
echo.
echo 按任意键关闭这个窗口。
pause >nul
