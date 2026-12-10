@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Play 订阅目录监控

set "PY="
for %%P in (py.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=py -3"
if not defined PY for %%P in (python.exe) do if not defined PY if exist "%%~$PATH:P" set "PY=python"
if not defined PY (
  echo [X] 未找到 Python。装 Python 3.9+ 后再运行。
  pause ^& exit /b 1
)

set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

:menu
cls
echo ============================================================
echo   Play 订阅目录监控
echo ============================================================
echo.
echo   1. 跑一次监控（用内置 Google One 目录）
echo   2. 用我的目录文件跑（catalog.json）
echo   3. 查看历史快照
echo   4. 持续监控（每 5 分钟一次）
echo   0. 退出
echo.
set /p "CH=请选择: "

if "%CH%"=="1" goto run1
if "%CH%"=="2" goto run2
if "%CH%"=="3" goto hist
if "%CH%"=="4" goto watch
if "%CH%"=="0" exit /b 0
goto menu

:run1
cls
%PY% "monitor.py"
echo.
pause
goto menu

:run2
cls
if not exist "catalog.json" (
  echo [X] 找不到 catalog.json
  echo     可以先把 catalog_sample.json 复制成 catalog.json 再改。
  pause
  goto menu
)
%PY% "monitor.py" --catalog "catalog.json"
echo.
pause
goto menu

:hist
cls
echo 历史快照：
echo ------------------------------------------------------------
if exist "snapshots" (
  dir /b /o-d "snapshots\*.json" 2>nul
) else (
  echo （还没有快照）
)
echo ------------------------------------------------------------
echo 输入文件名可以看内容，直接回车返回。
set /p "F=文件名: "
if not "%F%"=="" if exist "snapshots\%F%" (
  cls
  %PY% -c "import json;d=json.load(open(r'snapshots\%F%',encoding='utf-8'));print(json.dumps(d,ensure_ascii=False,indent=2)[:3000])"
  pause
)
goto menu

:watch
cls
echo 每 5 分钟跑一次，Ctrl-C 退出。
echo.
%PY% "monitor.py" --watch 300
pause
goto menu
