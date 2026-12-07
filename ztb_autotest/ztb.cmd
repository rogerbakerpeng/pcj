@echo off
setlocal
rem ztb_autotest launcher. Keep this file ASCII-only: cmd.exe misreads non-ASCII lines in .cmd files
rem (a line gets cut and run as a command), whatever the code page. Docs in Chinese: README.md.
rem   ztb                      environment check (tools/setup_env.py)
rem   ztb tools/xxx.py ...     run a framework script; paths are relative to ztb_autotest
rem   ztb -m common.db ...     run a module
rem   ztb --get-runtime [zip]  download / install the portable runtime into runtime\ (PowerShell only)
rem Prefers runtime\python\python.exe, then the py launcher, then a real python on PATH.
rem Arguments are passed through untouched; never wrap them in parenthesized blocks.
set "ZTB_ROOT=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem Temp dir inside the project: some company PCs forbid the browser driver to write the system temp (EPERM mkdtemp).
if /i "%ZTB_KEEP_TEMP%"=="1" goto keeptemp
if not exist "%ZTB_ROOT%.runtime\tmp" mkdir "%ZTB_ROOT%.runtime\tmp" >nul 2>nul
set "TEMP=%ZTB_ROOT%.runtime\tmp"
set "TMP=%ZTB_ROOT%.runtime\tmp"
:keeptemp
if /i "%~1"=="--get-runtime" goto getrt
set "ZTB_RUN="
if exist "%ZTB_ROOT%runtime\python\python.exe" set ZTB_RUN="%ZTB_ROOT%runtime\python\python.exe"
if defined ZTB_RUN if exist "%ZTB_ROOT%runtime\ms-playwright" set "PLAYWRIGHT_BROWSERS_PATH=%ZTB_ROOT%runtime\ms-playwright"
if defined ZTB_RUN goto run
where py >nul 2>nul && set "ZTB_RUN=py -3"
if defined ZTB_RUN goto run
python -c "import sys" >nul 2>nul && set "ZTB_RUN=python"
if defined ZTB_RUN goto run
echo [ztb] No usable Python found.
echo [ztb]   Recommended: run "ztb --get-runtime" to download the portable runtime (about 80 MB, no install needed),
echo [ztb]   or unzip ztb_runtime_*.zip into this folder (you get runtime\python\python.exe),
echo [ztb]   or install Python 3.9+ (tick "Add python.exe to PATH"). The Microsoft Store stub does not count.
exit /b 9009

:getrt
powershell -NoProfile -ExecutionPolicy Bypass -File "%ZTB_ROOT%tools\get_runtime.ps1" "%~2"
exit /b %ERRORLEVEL%

:run
pushd "%ZTB_ROOT%"
if "%~1"=="" goto check
%ZTB_RUN% %*
goto done
:check
%ZTB_RUN% tools\setup_env.py --no-git
:done
set "ZTB_RC=%ERRORLEVEL%"
popd
exit /b %ZTB_RC%
