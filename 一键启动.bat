@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   米家设备状态看板 - 一键启动
echo ============================================
python -c "import fastapi,uvicorn,qrcode,mijiaAPI" >nul 2>&1
if errorlevel 1 (
  echo 首次运行，正在自动安装依赖，请稍候（约 1-3 分钟）...
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo 依赖安装失败，请检查网络连接后重试。
    echo 也可以手动执行：python -m pip install -r requirements.txt
    pause
    exit /b 1
  )
  echo 依赖安装完成。
)
echo.
echo 服务启动中，请在浏览器打开：http://localhost:8765
echo 按 Ctrl+C 可停止服务
echo.
python server.py
echo.
echo 服务已停止。
pause
