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

set "PYTHONUTF8=1"
start "LiveQC Backend" cmd /k "cd /d ""%~dp0"" && python -m uvicorn dashboard_api:app --host 127.0.0.1 --port %PORT%"

timeout /t 2 >nul
start "" "http://127.0.0.1:%PORT%"

echo Dashboard is starting...
echo Port: %PORT%
echo If browser does not open automatically, visit http://127.0.0.1:%PORT%

endlocal
