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

REM Read expected API version from source so the launcher never goes stale after a version bump.
set "EXPECTED_API=10"
for /f "tokens=3" %%v in ('findstr /b "GATEWAY_API_VERSION" web_gateway.py') do set "EXPECTED_API=%%v"

echo [1/4] Checking gateway status (expected API v%EXPECTED_API%)...
powershell -NoProfile -Command "try { $h=(Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 2).Content|ConvertFrom-Json; if ($h.api_version -eq %EXPECTED_API% -and $h.status -eq 'ready' -and $h.python_has_mcp -eq $true) { exit 0 } } catch {}; exit 1" >nul 2>&1
if not errorlevel 1 goto gateway_ready

echo [2/4] Cleaning up any stale gateway on port 8765...
powershell -NoProfile -Command "& { $c=Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue; if (-not $c) { exit 0 }; $root=$c.OwningProcess; $rp=Get-CimInstance Win32_Process -Filter ('ProcessId='+$root) -ErrorAction SilentlyContinue; if (-not $rp -or $rp.CommandLine -notmatch 'web_gateway') { Write-Host ('[error] Port 8765 is in use by a non-gateway process (PID '+$root+')'); exit 1 }; $cur=$root; for ($i=0; $i -lt 5 -and $cur; $i++) { $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$cur) -ErrorAction SilentlyContinue; if (-not $p -or $p.CommandLine -notmatch 'web_gateway') { break }; Write-Host ('[cleanup] Stopping stale gateway PID '+$cur); Stop-Process -Id $cur -Force -ErrorAction SilentlyContinue; $cur=$p.ParentProcessId } }"
if errorlevel 1 goto port_blocked
ping -n 2 127.0.0.1 >nul

echo [3/4] Starting the gateway in a separate window...
start "Global Brain MCP Gateway" "%PYTHON%" -u -m web_gateway

set /a attempts=0
:wait_for_gateway
powershell -NoProfile -Command "try { $h=(Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 1).Content|ConvertFrom-Json; if ($h.api_version -eq %EXPECTED_API% -and $h.status -eq 'ready') { exit 0 } } catch {}; exit 1" >nul 2>&1
if not errorlevel 1 goto gateway_ready
set /a attempts+=1
set /a remainder=attempts %% 5
if %remainder%==0 echo [wait] Gateway is starting... %attempts% seconds elapsed.
if %attempts% GEQ 30 goto gateway_timeout
ping -n 2 127.0.0.1 >nul
goto wait_for_gateway

:gateway_ready
echo [4/4] Gateway is ready. Opening the dashboard...
start "" "http://127.0.0.1:8765"
exit /b 0

:port_blocked
echo [error] Port 8765 is occupied by a program that is not the BioArk gateway.
echo [help] Close that program, then run this launcher again.
pause
exit /b 1

:gateway_timeout
echo [error] The gateway did not become ready within 30 seconds.
echo [help] Check the visible "Global Brain MCP Gateway" window for startup errors.
pause
exit /b 1
