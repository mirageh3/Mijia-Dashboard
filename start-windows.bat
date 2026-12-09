@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Mi Home Status Dashboard - Launcher
echo ============================================
python -c "import fastapi,uvicorn,qrcode,mijiaAPI" >nul 2>&1
if errorlevel 1 (
  echo First run: installing dependencies, please wait...
  python -m pip install -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Dependency installation failed. Check your network and retry.
    echo Or run manually: python -m pip install -r requirements.txt
    pause
    exit /b 1
  )
  echo Dependencies installed.
)
echo.
echo Starting server. Open http://localhost:8765 in your browser
echo Press Ctrl+C to stop the server
echo.
python server.py
echo.
echo Server stopped.
pause
