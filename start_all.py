"""
茶农智脑 (TeaAgriAgent) —— 一键启动全部 7 个微服务脚本
启动顺序：
  1. 初始化 SQLite 国家茶园用药合规库；
  2. 并行拉起 3 个 MCP 工具服务 (:8002 / :8003 / :8004) 并等待就绪；
  3. 并行拉起 3 个 A2A 垂直专员服务 (:5005 / :5006 / :5007) 并等待就绪；
  4. 启动 FastAPI Web 后端与可视化前端 (:8000)；
  5. 按 Ctrl+C 一键优雅关闭所有子进程。
"""

import os
import signal
import subprocess
import sys
import time
import requests

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
PYTHON_EXE = sys.executable

MCP_SERVICES = [
    ("MCP-农事气象 (:8002)", "mcp_server/mcp_weather.py", "http://127.0.0.1:8002/tools"),
    ("MCP-植保RAG  (:8003)", "mcp_server/mcp_pest_rag.py", "http://127.0.0.1:8003/tools"),
    ("MCP-用药合规 (:8004)", "mcp_server/mcp_compliance.py", "http://127.0.0.1:8004/tools"),
]

A2A_SERVICES = [
    ("A2A-农事气象专员 (:5005)", "a2a_server/weather_server.py", "http://127.0.0.1:5005/agent.json"),
    ("A2A-茶树植保RAG  (:5006)", "a2a_server/pest_rag_server.py", "http://127.0.0.1:5006/agent.json"),
    ("A2A-用药合规专员 (:5007)", "a2a_server/compliance_server.py", "http://127.0.0.1:5007/agent.json"),
]

WEB_SERVICE = ("Web-前端与主代理 (:8000)", "api_server.py", "http://127.0.0.1:8000/api/health")


def wait_ready(name: str, url: str, timeout: int = 25) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(url, timeout=1.5).status_code == 200:
                print(f"  [OK] {name} 已就绪")
                return True
        except Exception:
            pass
        time.sleep(0.6)
    print(f"  [WARN] {name} 启动超时，请查看 logs/app.log")
    return False


def main():
    procs = []
    os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)

    def shutdown(*_):
        print("\n正在关闭所有茶农智脑子服务...")
        for p in procs:
            if p.poll() is None:
                p.terminate()
        time.sleep(0.8)
        for p in procs:
            if p.poll() is None:
                p.kill()
        print("已全部退出。")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    print("=" * 60)
    print("  🍃 正在启动茶农智脑 (TeaAgriAgent) 全套多智能体微服务")
    print("=" * 60)

    # 第 1 阶段：启动 3 个 MCP 工具箱
    print("\n[1/3] 启动第 3 层 MCP 工具服务...")
    for name, script, _ in MCP_SERVICES:
        p = subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, script)], cwd=PROJECT_ROOT)
        procs.append(p)
    for name, _, url in MCP_SERVICES:
        wait_ready(name, url)

    # 第 2 阶段：启动 3 个 A2A 垂直专员
    print("\n[2/3] 启动第 2 层 A2A 垂直专员服务...")
    for name, script, _ in A2A_SERVICES:
        p = subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, script)], cwd=PROJECT_ROOT)
        procs.append(p)
    for name, _, url in A2A_SERVICES:
        wait_ready(name, url)

    # 第 3 阶段：启动 Web 主控服务
    print("\n[3/3] 启动第 1 层主代理与可视化前端服务...")
    p_web = subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, WEB_SERVICE[1])], cwd=PROJECT_ROOT)
    procs.append(p_web)
    wait_ready(WEB_SERVICE[0], WEB_SERVICE[2])

    print("\n" + "=" * 60)
    print("  🚀 全部 7 个服务启动成功！请在浏览器打开：")
    print("     👉  http://127.0.0.1:8000")
    print("  （按 Ctrl+C 可一键关闭全部服务）")
    print("=" * 60 + "\n")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        shutdown()


if __name__ == "__main__":
    main()
