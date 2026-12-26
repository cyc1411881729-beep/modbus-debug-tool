#!/usr/bin/env python3
"""Modbus 本地调试工具入口。

安装与运行：
    pip install -r requirements.txt
    python3 run.py

启动后浏览器打开 http://localhost:8080 。可选参数见 python3 run.py --help。
"""
import sys

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
