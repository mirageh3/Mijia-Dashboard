#!/bin/bash
cd "$(dirname "$0")" || exit 1
echo "============================================"
echo "  米家设备状态看板 - 一键启动"
echo "============================================"
if ! python3 -c "import fastapi,uvicorn,qrcode,mijiaAPI" 2>/dev/null; then
  echo "首次运行，正在自动安装依赖，请稍候（约 1-3 分钟）..."
  python3 -m pip install -r requirements.txt || {
    echo "依赖安装失败，请检查网络后重试。"
    exit 1
  }
  echo "依赖安装完成。"
fi
echo ""
echo "服务启动中，请在浏览器打开：http://localhost:8765"
echo "按 Ctrl+C 可停止服务"
echo ""
python3 server.py
