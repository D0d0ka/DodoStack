@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" goto missing
".venv\Scripts\python.exe" -m dodo.start_code
set "result=%errorlevel%"
echo.
pause
popd
exit /b %result%
:missing
echo Run setup\setup.bat first to create the Python environment. 1>&2
popd
pause
exit /b 1
