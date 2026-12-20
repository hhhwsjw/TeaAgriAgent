"""
茶源智播 (TeaCommerce-Agent v3) —— 一键按序启动全部 9 个微服务脚本
启动拓扑：
  [Stage 1] 3 个上游 MCP 确定性工具箱 (:8002 混合RAG / :8003 MySQL算价 / :8004 广告法红线)
  [Stage 2] 2 个后端治理双网关 (:8009 AI Gateway / :8010 MCP Gateway)
  [Stage 3] 3 个 A2A 垂直业务专员 (:5005 选品导购 / :5006 库存算价 / :5007 直播场控合规)
  [Stage 4] 1 个 FastAPI Web & 有状态异步 Agent Runtime 主控 (:8000)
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
    ("MCP-选品混合RAG  (:8002)", "mcp_server/mcp_product_rag.py", "http://127.0.0.1:8002/health"),
    ("MCP-MySQL库存算价 (:8003)", "mcp_server/mcp_pricing.py", "http://127.0.0.1:8003/health"),
    ("MCP-广告法红线库 (:8004)", "mcp_server/mcp_ad_compliance.py", "http://127.0.0.1:8004/health"),
]

GATEWAY_SERVICES = [
    ("AI Gateway       (:8009)", "gateway/ai_gateway.py", "http://127.0.0.1:8009/health"),
    ("MCP Gateway      (:8010)", "gateway/mcp_gateway.py", "http://127.0.0.1:8010/health"),
]

A2A_SERVICES = [
    ("A2A-选品导购专员 (:5005)", "a2a_server/guide_server.py", "http://127.0.0.1:5005/agent.json"),
    ("A2A-库存算价专员 (:5006)", "a2a_server/pricing_server.py", "http://127.0.0.1:5006/agent.json"),
    ("A2A-直播合规专员 (:5007)", "a2a_server/live_compliance_server.py", "http://127.0.0.1:5007/agent.json"),
]

WEB_SERVICE = ("Web-Runtime 主控   (:8000)", "api_server.py", "http://127.0.0.1:8000/api/health")


def wait_ready(name: str, url: str, timeout: int = 25) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(url, timeout=1.5).status_code == 200:
                print(f"  [OK] {name} 已就绪")
                return True
        except Exception:
            pass
        time.sleep(0.5)
    print(f"  [WARN] {name} 启动超时，请检查 logs/app.log")
    return False


def main():
    procs = []
    os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)

    def shutdown(*_):
        print("\n正在优雅关闭全部 9 个微服务...")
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

    print("=" * 66)
    print("  🍵 正在启动茶源智播 (TeaCommerce-Agent v3) 全套 9 个微服务")
    print("=" * 66)

    # 先单进程初始化数据库与种子数据，避免多服务并发建表锁竞争
    subprocess.run([PYTHON_EXE, os.path.join(PROJECT_ROOT, "data/init_commerce_db.py")], cwd=PROJECT_ROOT, check=False)

    print("\n[1/4] 启动第 3 层 MCP 确定性工具服务（MySQL 8 / 混合 RAG）...")
    for name, script, _ in MCP_SERVICES:
        procs.append(subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, script)], cwd=PROJECT_ROOT))
    for name, _, url in MCP_SERVICES:
        wait_ready(name, url)

    print("\n[2/4] 启动后端治理双网关（AI Gateway + MCP Gateway）...")
    for name, script, _ in GATEWAY_SERVICES:
        procs.append(subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, script)], cwd=PROJECT_ROOT))
    for name, _, url in GATEWAY_SERVICES:
        wait_ready(name, url)

    print("\n[3/4] 启动第 2 层 A2A 垂直业务专员（经由双网关接入）...")
    for name, script, _ in A2A_SERVICES:
        procs.append(subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, script)], cwd=PROJECT_ROOT))
    for name, _, url in A2A_SERVICES:
        wait_ready(name, url)

    print("\n[4/4] 启动第 1 层有状态异步 Agent Runtime 与可视化前端...")
    procs.append(subprocess.Popen([PYTHON_EXE, os.path.join(PROJECT_ROOT, WEB_SERVICE[1])], cwd=PROJECT_ROOT))
    wait_ready(WEB_SERVICE[0], WEB_SERVICE[2])

    print("\n" + "=" * 66)
    print("  🚀 全部 9 个微服务已就绪！请访问：")
    print("     👉  http://127.0.0.1:8000       （AI 导购 & 直播助播工作台）")
    print("     👉  http://127.0.0.1:8009/metrics （AI Gateway 实时监控）")
    print("     👉  http://127.0.0.1:8010/gateway/metrics （MCP Gateway RBAC 审计）")
    print("  （按 Ctrl+C 可一键关闭全部服务）")
    print("=" * 66 + "\n")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        shutdown()


if __name__ == "__main__":
    main()
