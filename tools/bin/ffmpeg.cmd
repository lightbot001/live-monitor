@echo off
for /f "delims=" %%i in ('python -c "import imageio_ffmpeg as i; print(i.get_ffmpeg_exe())"') do set "FFMPEG_EXE=%%i"
if not defined FFMPEG_EXE exit /b 1
"%FFMPEG_EXE%" %*