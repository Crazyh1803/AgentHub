@echo off
rem Double-click to start Agent Hub in its own window. Closing the window
rem stops the hub. run-browser.bat starts it in a browser tab instead.
rem Set HUB_PORT before running to use a different port.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
    echo No virtual environment found in "%~dp0.venv".
    echo Create it once with:
    echo     py -3.12 -m venv .venv
    echo     .venv\Scripts\python -m pip install -r requirements.txt
    pause
    exit /b 1
)

rem pythonw has no console; the server's messages go to data\hub.log.
start "" ".venv\Scripts\pythonw.exe" -m app.desktop
