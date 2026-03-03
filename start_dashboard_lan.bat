@echo off
setlocal

cd /d "%~dp0"

set "PORT="
for %%P in (8000 8001 8002 8003 8010 8011 8012) do (
  netstat -ano | findstr /R /C:":%%P .*LISTENING" >nul
  if errorlevel 1 (
    set "PORT=%%P"
    goto :port_found
  )
)
set "PORT=8015"
:port_found

set "LAN_IP="
for /f %%I in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 -PrefixOrigin Dhcp,Manual -ErrorAction SilentlyContinue ^| Where-Object { $_.IPAddress -notlike ''169.254*'' -and $_.IPAddress -ne ''127.0.0.1'' } ^| Select-Object -ExpandProperty IPAddress -First 1)"') do (
  set "LAN_IP=%%I"
)

set "PYTHONUTF8=1"
start "LiveQC Backend LAN" cmd /k "cd /d ""%~dp0"" && python -m uvicorn dashboard_api:app --host 0.0.0.0 --port %PORT%"

timeout /t 2 >nul
start "" "http://127.0.0.1:%PORT%"

echo Dashboard LAN mode is starting...
echo Local URL: http://127.0.0.1:%PORT%
if defined LAN_IP (
  echo LAN URL  : http://%LAN_IP%:%PORT%
) else (
  echo LAN URL  : (IP auto-detect failed, run ipconfig to check your IPv4)
)
echo.
echo Tip: allow Windows Firewall access when prompted.

endlocal
