"""启动或复用本地预览服务。只有写了 --open 才打开浏览器。"""
from __future__ import annotations
import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from serve_preview import REGISTRY, SERVER, STATE, fingerprint
from _common import ToolError, main_guard

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 访问本机不走系统代理

HERE = Path(__file__).resolve().parent

def healthy():
    try:
        state = json.loads(SERVER.read_text(encoding="utf-8"))
        base = state["base_url"]
        if not base.startswith("http://127.0.0.1:"):
            return None
        with LOCAL.open(base + "/health", timeout=1.5) as res:
            info = json.load(res)
        if info.get("service") == "all-in-mobile-preview" and info.get("project") == fingerprint():
            return base
    except (OSError, ValueError, KeyError):
        pass
    return None

def ensure_service():
    base = healthy()
    if base:
        return base
    with (STATE / "server.log").open("wb") as log:
        subprocess.Popen([sys.executable, "-X", "utf8", str(HERE / "serve_preview.py")],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=HERE,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), close_fds=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        base = healthy()
        if base:
            return base
        time.sleep(.12)
    raise ToolError(f"手机预览服务没起来，日志在 {STATE / 'server.log'}")

def stop():
    if healthy() is None:
        print("没有在运行的预览服务")
        return
    os.kill(json.loads(SERVER.read_text(encoding="utf-8"))["pid"], signal.SIGTERM)
    SERVER.unlink(missing_ok=True)
    print("预览服务已经关掉")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--id")
    parser.add_argument("--stop", action="store_true", help="关掉后台的预览服务")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    if args.stop:
        return stop()
    if not args.id:
        parser.error("要写 --id，或者用 --stop 关掉服务")
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if args.id not in registry:
        raise ToolError("这个预览没有登记过，重新跑一次 build_preview.py")
    url = ensure_service() + "/p/" + args.id + "/"
    print(url, flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)

if __name__ == "__main__":
    main_guard(main)
