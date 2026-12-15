@echo off
setlocal
chcp 65001 >nul
call "%~dp0_env.cmd" || (pause & exit /b 1)
"%REBOT_PYTHON%" -u "%~dp0episode_viewer.py" %*
if errorlevel 1 pause
