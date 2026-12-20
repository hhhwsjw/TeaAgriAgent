"""
Web 接口层：FastAPI 异步后端服务（端口 :8000）
能力：
  1. 托管 static/ 目录下的 AI 导购 & 直播助播双模式可视化工作台；
  2. POST /api/chat/stream  —— 原生异步 SSE 实时流式推送（Checkpoint -> Planning -> A2A 专员逐卡点亮 -> 护栏告警 -> 流式合成）；
  3. POST /api/chat         —— 异步 JSON 接口（供自动化 Eval Harness 与压测基准调用）；
  4. GET  /api/health       —— 实时探测全部 9 个微服务（AI 网关 / MCP 网关 / 3 MCP / 3 A2A / 存储与缓存状态）；
  5. GET  /api/metrics      —— 聚合 AI Gateway、MCP Gateway 与 Runtime 轨迹的可观测性大盘数据；
  6. POST /api/clear        —— 清空 MySQL 中指定会话的短期记忆与挂起断点。
"""

import json
import os
import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import Config
from create_logger import get_logger
from runtime.engine import TeaCommerceRuntime

conf = Config()
logger = get_logger("APIServer")

app = FastAPI(title="茶源智播 TeaCommerce-Agent API v3", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

runtime = TeaCommerceRuntime()
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatRequest(BaseModel):
    message: str
    session_id: str = "default"
    scene_mode: str = "guide"  # "guide" | "live"


class ClearRequest(BaseModel):
    session_id: str = "default"


async def _probe_json(client: httpx.AsyncClient, url: str):
    try:
        resp = await client.get(url, timeout=2.0)
        if resp.status_code == 200:
            try:
                return True, resp.json()
            except Exception:
                return True, {}
    except Exception:
        pass
    return False, {}


@app.get("/")
async def serve_index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/api/health")
async def health_check():
    async with httpx.AsyncClient() as client:
        ai_ok, ai_info = await _probe_json(client, f"{conf.ai_gateway_url}/health")
        mcp_gw_ok, mcp_gw_info = await _probe_json(client, f"{conf.mcp_gateway_url}/health")

        services = []
        for agent_name, meta in conf.agent_registry.items():
            a2a_ok, _ = await _probe_json(client, f"{meta['url']}/agent.json")
            mcp_ok, _ = await _probe_json(client, f"http://127.0.0.1:{meta['mcp_port']}/health")
            services.append(
                {
                    "agent_name": agent_name,
                    "display_name": meta["display_name"],
                    "role": meta["role"],
                    "a2a_port": meta["port"],
                    "mcp_port": meta["mcp_port"],
                    "a2a_online": a2a_ok,
                    "mcp_online": mcp_ok,
                }
            )

    all_ok = ai_ok and mcp_gw_ok and all(s["a2a_online"] and s["mcp_online"] for s in services)
    return {
        "status": "healthy" if all_ok else "degraded",
        "version": "3.0.0",
        "storage": runtime.store.db.status_info(),
        "gateways": {
            "ai_gateway": {"port": conf.ai_gateway_port, "online": ai_ok, "detail": ai_info},
            "mcp_gateway": {"port": conf.mcp_gateway_port, "online": mcp_gw_ok, "detail": mcp_gw_info},
        },
        "services": services,
    }


@app.get("/api/metrics")
async def metrics_dashboard():
    async with httpx.AsyncClient() as client:
        _, ai_metrics = await _probe_json(client, f"{conf.ai_gateway_url}/metrics")
        _, mcp_metrics = await _probe_json(client, f"{conf.mcp_gateway_url}/gateway/metrics")
    return {
        "storage": runtime.store.db.status_info(),
        "ai_gateway": ai_metrics,
        "mcp_gateway": mcp_metrics,
        "recent_trajectories": runtime.store.list_trajectories(limit=10),
    }


@app.post("/api/chat")
async def chat_endpoint(req: ChatRequest):
    if not req.message.strip():
        return {"reply": "请输入您的购茶咨询或直播间弹幕/话术。", "trace": {"agents": [], "safety_alerts": []}}
    return await runtime.handle_query(
        user_input=req.message.strip(),
        session_id=req.session_id,
        scene_mode=req.scene_mode,
    )


@app.post("/api/chat/stream")
async def chat_stream_endpoint(req: ChatRequest):
    query = req.message.strip() or "你好，请介绍一下茶源智播的功能。"

    async def event_generator():
        try:
            async for item in runtime.stream_query(
                user_input=query,
                session_id=req.session_id,
                scene_mode=req.scene_mode,
            ):
                payload = json.dumps(item["data"], ensure_ascii=False)
                yield f"event: {item['event']}\ndata: {payload}\n\n"
        except Exception as exc:
            logger.exception(f"SSE 流式接口异常: {exc}")
            err = json.dumps({"error": str(exc)}, ensure_ascii=False)
            yield f"event: error\ndata: {err}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/clear")
async def clear_endpoint(req: ClearRequest):
    runtime.clear_session(req.session_id)
    return {"ok": True, "message": "已清空当前会话持久化记忆与挂起断点"}


if __name__ == "__main__":
    logger.info(f"茶源智播 Web & Runtime 服务 v3 启动 -> http://{conf.api_host}:{conf.api_port}")
    uvicorn.run(app, host=conf.api_host, port=conf.api_port)
