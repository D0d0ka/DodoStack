@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto environment
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 goto create_py
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 goto create_python
python3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 goto create_python3
echo Install Python 3.11 or newer and add it to PATH. 1>&2
set "result=1"
goto finish
:create_py
py -3 -m venv .venv
goto created
:create_python
python -m venv .venv
goto created
:create_python3
python3 -m venv .venv
:created
if errorlevel 1 goto failed
:environment
if exist ".env" goto dependencies
copy /y ".env.example" ".env" >nul
if errorlevel 1 goto failed
:dependencies
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" server.py
:failed
set "result=%errorlevel%"
:finish
popd
exit /b %result%
