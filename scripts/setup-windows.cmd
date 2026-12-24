@echo off
setlocal
rem Run from the extracted plugin folder, independently of the agent's command session.
set "PY=%LocalAppData%\Programs\Python\Launcher\py.exe"
if exist "%SystemRoot%\py.exe" set "PY=%SystemRoot%\py.exe"
if exist "%PY%" (
    "%PY%" -3 -B "%~dp0octoparse-one-shot.py" auth-web --chrome --watch --timeout 900 --language zh
) else (
    python -B "%~dp0octoparse-one-shot.py" auth-web --chrome --watch --timeout 900 --language zh
)
echo.
echo Setup finished. You can close this window.
pause
