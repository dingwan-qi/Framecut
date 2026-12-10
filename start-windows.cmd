@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0" || goto :folder_error
if not exist "studio\api.py" goto :incomplete
if exist "runtime\" goto :portable

where ffmpeg.exe >nul 2>&1 || goto :source_needs_ffmpeg
where ffprobe.exe >nul 2>&1 || goto :source_needs_ffmpeg
if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>&1
  if errorlevel 1 (
    python -m venv .venv
  ) else (
    py -3 -m venv .venv
  )
  if errorlevel 1 goto :setup_error
)
set "FRAMECUT_PY=.venv\Scripts\python.exe"
"%FRAMECUT_PY%" -c "import fastapi, uvicorn, numpy, PIL, httpx, python_multipart" >nul 2>&1
if errorlevel 1 (
  "%FRAMECUT_PY%" -m pip install -r requirements.txt
  if errorlevel 1 goto :setup_error
)
goto :run

:portable
if not exist "runtime\python\python.exe" goto :incomplete
if not exist "runtime\ffmpeg\bin\ffmpeg.exe" goto :incomplete
if not exist "runtime\ffmpeg\bin\ffprobe.exe" goto :incomplete
set "FRAMECUT_PY=runtime\python\python.exe"
set "PATH=%CD%\runtime\ffmpeg\bin;%PATH%"
echo 正在检查包内的 Python、FFmpeg 和视频编码功能...

:run
if /I "%~1"=="--check" (
  "%FRAMECUT_PY%" run.py --check
) else (
  "%FRAMECUT_PY%" run.py --open
)
if errorlevel 1 goto :setup_error
popd
exit /b 0

:source_needs_ffmpeg
echo 这是开发源码版。Windows 离线包 Framecut-Windows-x64.zip 自带 FFmpeg 和 Python。
goto :error

:incomplete
echo 请右键压缩包选择“全部提取”，然后在解压出来的 Framecut 文件夹中双击本文件。
goto :error

:setup_error
echo 启动未完成。上方保留了具体报错。

:error
if /I not "%~1"=="--check" pause
popd
exit /b 1

:folder_error
echo 无法进入项目目录，请先把压缩包解压到可写的文件夹。
if /I not "%~1"=="--check" pause
exit /b 1
