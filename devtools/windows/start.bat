@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0..\.." || exit /b 1
if exist "runtime\python.exe" (
  set "PY=runtime\python.exe"
) else (
  if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv || goto :missing
  )
  set "PY=.venv\Scripts\python.exe"
  ".venv\Scripts\python.exe" -X utf8 devtools\bootstrap.py || goto :failed
)
"%PY%" -X utf8 -B devtools\windows\launcher.py %*
if errorlevel 1 goto :failed
popd
exit /b 0
:missing
echo Install Python 3.12 with the Python Launcher or extract the full portable package.
:failed
popd
exit /b 1
