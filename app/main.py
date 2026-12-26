"""程序入口：解析参数、启动从站与 FastAPI 网页。"""
import argparse
import os
import sys
import threading
import time
from pathlib import Path

from . import PROGRAM_VERSION
from .logs import Logger, log, set_logger
from .modbus import master as master_module
from .modbus.manager import Manager
from .web import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent


def start_web_fastapi(manager, host, port):
    """Start uvicorn serving the FastAPI app. Returns True when listening.
    Raises ImportError when fastapi/uvicorn are missing."""
    import uvicorn

    app = create_app(manager)
    manager.web_engine = "FastAPI"
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            return True
        if not thread.is_alive():
            return False
        time.sleep(0.1)
    return bool(server.started)


def main():
    script_dir = str(ROOT_DIR)
    ap = argparse.ArgumentParser(description="Modbus 本地调试工具（FastAPI：从站模拟 + 主站调试 + 日志）")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址，默认 0.0.0.0")
    ap.add_argument("--web-port", type=int, default=None,
                    help="网页端口（默认用配置里的 web_port）")
    ap.add_argument("--no-web", action="store_true", help="不开网页，只跑从站（不需要 FastAPI）")
    ap.add_argument("--config", default=os.path.join(script_dir, "modbus_config.yaml"),
                    help="配置文件路径，默认项目根目录的 modbus_config.yaml")
    ap.add_argument("--log-file", default=os.path.join(script_dir, "modbus_sim.log"),
                    help="日志文件路径，默认项目根目录的 modbus_sim.log")
    args = ap.parse_args()

    set_logger(Logger(args.log_file))
    log("system", "Modbus 本地调试工具启动，程序版本 %s" % PROGRAM_VERSION)
    manager = Manager(args.host, args.config)
    master_module.set_manager(manager)
    cfg = manager.load_initial()
    threading.Thread(target=manager.behavior_loop, daemon=True).start()

    web_port = args.web_port if args.web_port is not None else int(cfg.get("webPort", 8080))
    manager.web_port = web_port
    if not args.no_web:
        try:
            started = start_web_fastapi(manager, args.host, web_port)
        except ImportError:
            print("", flush=True)
            print("还没装 FastAPI / uvicorn，网页和接口没法启动。先运行这条命令装好，再重新运行本程序：", flush=True)
            print("    pip install -r requirements.txt", flush=True)
            print("（只想跑从站不要网页：python3 run.py --no-web）", flush=True)
            log("error", "未检测到 FastAPI/uvicorn，网页未启动（安装命令：pip install -r requirements.txt）")
            return 2
        if started:
            log("system", "网页已启动（FastAPI）：http://localhost:%d ，接口文档 http://localhost:%d/docs"
                % (web_port, web_port))
        else:
            log("error", "FastAPI 网页端口 %d 启动失败（可能已被占用，换 --web-port 试试，或停掉占用端口的程序）"
                % web_port)
            return 2
    else:
        log("system", "已按 --no-web 跳过网页，只跑从站")

    log("system", "已启动，按 Ctrl+C 停止。配置文件 %s，日志文件 %s"
        % (args.config, args.log_file))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        log("system", "已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
