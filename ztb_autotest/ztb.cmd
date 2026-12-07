@echo off
chcp 65001 >nul
setlocal
rem ---- 上面两行必须保持纯英文、放在最前：cmd 先按系统编码（GBK）读文件，切到 UTF-8 之后中文注释才不会被读乱 ----
rem ztb_autotest 统一入口：优先用自带的免安装运行环境（runtime\python），没有再用电脑上装的 Python
rem 用法：ztb tools/init_config.py    ztb tools/run_req.py --req xxx --env local    ztb -m common.db --env local "SELECT 1"
rem 不带参数：运行环境检查（tools/setup_env.py）。命令里的相对路径都相对 ztb_autotest 目录
rem 第一次用、还没有 runtime：ztb --get-runtime  自动下载运行环境包并解压（只用系统自带的 PowerShell，不需要 Python）
rem 注意：全部参数原样交给 Python，下面不用括号代码块包住参数，免得参数里的括号（如 SQL 的 count）打断批处理；注释里也不要写百分号变量
set "ZTB_ROOT=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
rem 临时目录放到工程自己的 .runtime\tmp：有的公司电脑不让浏览器驱动在系统临时目录建文件（EPERM mkdtemp）；设 ZTB_KEEP_TEMP=1 保留系统的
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
echo [ztb] 没找到可用的 Python：
echo [ztb]   推荐：执行 ztb --get-runtime 自动下载运行环境包（约 80 MB），不用安装 Python
echo [ztb]   或者：把拿到的运行环境包 ztb_runtime_*.zip 解压到本目录（得到 runtime\python\python.exe）
echo [ztb]   或者：安装 Python 3.9 及以上（安装时勾选 Add python.exe to PATH）
echo [ztb]   注意：只有「应用商店」占位的 python 不算，要真正安装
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
