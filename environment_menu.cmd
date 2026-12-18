@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
pushd "%~dp0"
if errorlevel 1 exit /b 1
set "ENV_PY=%~dp0.venv\Scripts\python.exe"
:menu
echo.
echo ===== 微信总结与文件收集：环境配置 =====
echo 建议依次执行 1、2、3、4、5，然后按需执行测试。
echo 1. 创建独立环境并安装依赖
echo 2. 编辑 config.py 配置文件
echo 3. 列出群聊及群 ID
echo 4. 选择群聊并列出成员 ID，用于摘要过滤
echo 5. 检查依赖、配置及微信数据库，不发送、不上传
echo 6. 总结测试：调用 API，仅预览，不发送微信
echo 7. 总结测试：调用 API 并发送一条测试摘要到所选群
echo 8. 收集文件测试：尝试下载并收集附件到本地，不连接 NAS
echo 9. NAS 测试：只收集上传一个附件，并更新根目录 Excel 台账
echo 10. 启动正式监听，早上 8 点发送过去 24 小时摘要
echo 11. 全群项目汇总测试：调用 API，仅预览，不发送微信
echo 12. 导出历史总结到 runtime 目录，不调用 API
echo 13. 手动补跑全部正式步骤：群摘要、项目汇总、文件下载收集及 NAS 归档
echo 0. 退出
set "MENU_CHOICE="
set /p "MENU_CHOICE=选择步骤 [0-13]: "
if "%MENU_CHOICE%"=="0" goto done
if "%MENU_CHOICE%"=="1" goto install
if "%MENU_CHOICE%"=="2" goto edit
if not exist "%ENV_PY%" goto missing
if "%MENU_CHOICE%"=="3" goto groups
if "%MENU_CHOICE%"=="4" goto members
if "%MENU_CHOICE%"=="5" goto check
if "%MENU_CHOICE%"=="6" goto preview
if "%MENU_CHOICE%"=="7" goto send
if "%MENU_CHOICE%"=="8" goto collect
if "%MENU_CHOICE%"=="9" goto nas
if "%MENU_CHOICE%"=="10" goto run
if "%MENU_CHOICE%"=="11" goto aggregate_preview
if "%MENU_CHOICE%"=="12" goto export_summaries
if "%MENU_CHOICE%"=="13" goto run_now
echo 无效选择。
goto menu
:install
if exist "%ENV_PY%" goto packages
set "BOOT="
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 set "BOOT=python"
if defined BOOT goto create
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 set "BOOT=py -3"
if not defined BOOT goto python_missing
:create
%BOOT% -m venv "%~dp0.venv"
if errorlevel 1 goto failed
:packages
"%ENV_PY%" -m pip install -r requirements.txt
goto result
:edit
start /wait notepad.exe "%~dp0config.py"
goto menu
:groups
"%ENV_PY%" -u main.py --list-groups
goto result
:members
"%ENV_PY%" -u setup_check.py members
goto result
:check
"%ENV_PY%" -u setup_check.py check
goto result
:preview
"%ENV_PY%" -u main.py --test summary-preview
goto result
:send
"%ENV_PY%" -u main.py --test summary-send
goto result
:collect
"%ENV_PY%" -u main.py --test collect
goto result
:nas
"%ENV_PY%" -u main.py --test nas
goto result
:run
"%ENV_PY%" -u main.py
goto result
:aggregate_preview
"%ENV_PY%" -u main.py --test aggregate-preview
goto result
:export_summaries
"%ENV_PY%" -u main.py --export-summaries "runtime\summaries-export-%RANDOM%-%RANDOM%.json"
goto result
:run_now
echo 请先退出正式监听。将真实发送群消息并按配置上传 NAS；已发送摘要自动跳过。
echo 使用最近已结束的 08:00 周期；文件执行一轮，保留批量及退避限制。
"%ENV_PY%" -u main.py --run-now
goto result
:result
if errorlevel 1 goto failed
echo 步骤完成。
pause
goto menu
:failed
echo 步骤失败，请查看上方错误。不要在发送结果不确定时重复执行发送测试。
pause
goto menu
:python_missing
echo 请先安装 Python 3.11 或更新版本，然后重新执行步骤 1。
pause
goto menu
:missing
echo 尚未安装独立环境，请先执行步骤 1。
pause
goto menu
:done
popd
exit /b 0
