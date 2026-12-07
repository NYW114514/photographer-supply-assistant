@echo off
setlocal
chcp 65001 >nul
title 摄影师供给助手 - 本地页面
pushd "%~dp0"
if errorlevel 1 goto directory_error
python -c "import sys; sys.exit(not (sys.version_info >= (3, 10)))" >nul 2>&1
if not errorlevel 1 goto use_python
py -3 -c "import sys; sys.exit(not (sys.version_info >= (3, 10)))" >nul 2>&1
if not errorlevel 1 goto use_launcher
echo 未找到 Python 3.10 或以上版本，请先安装并添加到 PATH。
goto failed
:use_python
set "python_command=python"
goto check_packages
:use_launcher
set "python_command=py -3"
:check_packages
%python_command% -c "import streamlit,pandas,openpyxl,xlrd" >nul 2>&1
if errorlevel 1 (
    echo 页面依赖尚未安装。请在项目文件夹执行：
    echo %python_command% -m pip install -r requirements.txt
    echo 安装完成后，重新双击本文件。
    goto failed
)
echo 即将打开本地页面：http://localhost:8501
echo 页面使用期间请保留本窗口，关闭窗口会停止服务。
%python_command% -m streamlit run "%~dp0app.py" --server.address 127.0.0.1 --server.port 8501 --server.headless false --browser.gatherUsageStats false
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo.
echo 如果提示端口已占用，请检查是否已有本项目窗口正在运行。
pause
popd
exit /b 1
:directory_error
echo 无法进入项目文件夹，请检查本文件所在路径。
pause
exit /b 1
