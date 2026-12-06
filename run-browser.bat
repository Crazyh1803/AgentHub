@echo off
rem Starts Agent Hub in your default browser instead of its own window (run.bat).
rem Close the Agent Hub page in the browser (or this window) to stop the server.
setlocal
rem Set HUB_PORT before running to use a different port.
set "HUB_HOST=127.0.0.1"
if not defined HUB_PORT set "HUB_PORT=8000"
set "HUB_URL=http://%HUB_HOST%:%HUB_PORT%/"

cd /d "%~dp0"

if not exist ".venv\Scripts\activate.bat" (
    echo No virtual environment found in "%~dp0.venv".
    echo Create it once with:
    echo     py -3.12 -m venv .venv
    echo     .venv\Scripts\python -m pip install -r requirements.txt
    pause
    exit /b 1
)

call ".venv\Scripts\activate.bat"

rem Something already answers on the port: say so, never open it.
powershell -NoProfile -Command "try { Invoke-WebRequest '%HUB_URL%hub/instance' -UseBasicParsing -TimeoutSec 3 | Out-Null; exit 1 } catch [System.Net.WebException] { if ($_.Exception.Response) { exit 1 } else { exit 0 } } catch { exit 0 }"
if errorlevel 1 (
    echo Something is already running at %HUB_URL% - probably an Agent Hub.
    echo Close it first, or use it in your browser.
    pause
    exit /b 1
)

rem Open the browser once THIS start answers (its launch token), never another.
set "HUB_LAUNCH_ID=%RANDOM%%RANDOM%%RANDOM%"
start "" /b powershell -NoProfile -WindowStyle Hidden -Command ^
  "for ($i = 0; $i -lt 120; $i++) { try { $hub = Invoke-RestMethod '%HUB_URL%hub/instance' -TimeoutSec 3; if ($hub.launch -eq '%HUB_LAUNCH_ID%') { Start-Process '%HUB_URL%'; break } } catch {}; Start-Sleep -Milliseconds 500 }"

echo Starting Agent Hub at %HUB_URL%
python -m uvicorn app.main:app --host %HUB_HOST% --port %HUB_PORT%

rem The server stops by itself when the last Agent Hub page in the browser is
rem closed; this window then closes too. It stays open only after an error.
if errorlevel 1 (
    echo.
    echo Agent Hub stopped with an error. See the messages above.
    pause
)
