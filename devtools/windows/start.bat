@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0" || exit /b 1
if not exist "runtime\python.exe" (
  echo Please extract the entire ZIP before starting.
  pause
  exit /b 1
)
"runtime\python.exe" -X utf8 -B "launcher.py" %*
if errorlevel 1 (
  echo Startup failed. Please keep the error message above.
  pause
  exit /b 1
)
popd
