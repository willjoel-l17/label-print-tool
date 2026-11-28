@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
cd /d "%~dp0"
set "HERE=%~dp0"
set "PYC=%HERE%.venv\Scripts\python.exe"
set "PYW=%HERE%.venv\Scripts\pythonw.exe"

rem ---- already set up? ------------------------------------------------
if exist "%PYC%" (
  "%PYC%" -c "import pymupdf, PIL" >nul 2>&1
  if not errorlevel 1 goto run
)

echo [setup] First run: preparing the Python environment, please wait...
call :findpython
if not defined SYSPY_CMD (
  echo.
  echo [error] Python 3.10 or newer was not found on this computer.
  echo         Install it from https://www.python.org/downloads/windows/
  echo         and tick "Add python.exe to PATH" during setup.
  echo.
  pause
  exit /b 1
)

echo [setup] Using: %SYSPY_CMD%
%SYSPY_CMD% -m venv "%HERE%.venv"
if errorlevel 1 goto fail

"%PYC%" -m pip install --disable-pip-version-check --quiet --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple
"%PYC%" -m pip install --disable-pip-version-check --quiet -r "%HERE%requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 goto fail
echo [setup] Done.
echo.

:run
if defined LABEL_PRINT_SETUP_ONLY (
  echo [ok] environment ready
  exit /b 0
)
start "" "%PYW%" "%HERE%label_print.py" --gui %*
exit /b 0

:fail
echo.
echo [error] Setup failed. Check your network connection and try again.
echo         Manual fallback:
echo           %PYC% -m pip install pymupdf pillow -i https://pypi.tuna.tsinghua.edu.cn/simple
echo.
pause
exit /b 1

:findpython
set "SYSPY_CMD="
for %%P in (python.exe) do if not defined SYSPY_CMD set "SYSPY_CMD=%%~$PATH:P"
if defined SYSPY_CMD goto :eof
for %%V in (314 313 312 311 310) do (
  if not defined SYSPY_CMD if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" set "SYSPY_CMD=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
)
if defined SYSPY_CMD goto :eof
where py >nul 2>&1 && set "SYSPY_CMD=py -3"
goto :eof
