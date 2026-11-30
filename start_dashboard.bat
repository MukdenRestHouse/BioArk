@echo off
setlocal
cd /d "%~dp0"

set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [error] Python environment not found: "%PYTHON%"
    echo [help] Follow the Windows setup instructions in README.md first.
    pause
    exit /b 1
)

echo [1/3] Checking whether the local gateway is already running...
powershell -NoProfile -Command "try { $health = (Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 1).Content | ConvertFrom-Json; if ($health.api_version -eq 7) { exit 0 }; if ($health.status -eq 'ready') { exit 2 }; exit 1 } catch { exit 1 }" >nul 2>&1
if errorlevel 2 goto gateway_outdated
if not errorlevel 1 goto gateway_already_ready

echo [2/3] Starting the gateway in a separate visible window...
start "Global Brain MCP Gateway" "%PYTHON%" -u -m web_gateway

set /a attempts=0
:wait_for_gateway
powershell -NoProfile -Command "try { $health = (Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 1).Content | ConvertFrom-Json; if ($health.api_version -eq 7) { exit 0 }; exit 1 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 goto gateway_ready
set /a attempts+=1
set /a remainder=attempts %% 5
if %remainder%==0 echo [wait] Gateway is starting... %attempts% seconds elapsed.
if %attempts% GEQ 30 goto gateway_timeout
ping -n 2 127.0.0.1 >nul
goto wait_for_gateway

:gateway_already_ready
echo [ready] Gateway API is already responding at http://127.0.0.1:8765
goto open_dashboard

:gateway_outdated
echo [error] An outdated gateway is still running on port 8765.
echo [help] Close its gateway window, then run this launcher again.
pause
exit /b 1

:gateway_ready
echo [3/3] Current gateway API check succeeded.
echo [ready] Opening the dashboard. Keep the gateway window open.
goto open_dashboard

:open_dashboard
start "" "http://127.0.0.1:8765"
exit /b 0

:gateway_timeout
echo [error] The gateway did not become ready within 30 seconds.
echo [help] Check the visible "Global Brain MCP Gateway" window for startup errors.
echo [help] Also check whether port 8765 is already in use.
pause
exit /b 1
