@echo off
setlocal

for %%A in (8000 8001 8002 8003 8010 8011 8012 8015) do (
  for /f "tokens=5" %%P in ('netstat -ano ^| findstr /R /C:":%%A .*LISTENING"') do (
    taskkill /PID %%P /F >nul 2>nul
  )
)

echo Dashboard backend stop command has been sent for ports 8000/8001/8002/8003/8010/8011/8012/8015.

endlocal
