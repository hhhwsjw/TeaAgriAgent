"""
Web 接口层：FastAPI 后端服务（端口 :8000）
能力：
  1. 托管 static/ 目录下的 HTML5 + CSS3 + ES6 JS 前端页面；
  2. POST /api/chat/stream —— SSE 实时流式对话（Planning -> 逐专员完成推送 -> 打字机逐字回复）；
  3. POST /api/chat        —— 同步 JSON 对话接口（供自动化评测与外部系统调用，支持图片 base64）；
  4. GET  /api/health      —— 实时探测全部 6 个 A2A/MCP 微服务在线状态；
  5. POST /api/clear       —— 清空当前会话短期多轮记忆。
"""

import json
import os
import requests
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import Config
from create_logger import get_logger
from core.orchestrator import TeaAgriOrchestrator

conf = Config()
logger = get_logger("APIServer")

app = FastAPI(title="茶农智脑 TeaAgriAgent API v2", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

orchestrator = TeaAgriOrchestrator()
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatRequest(BaseModel):
    message: str
    session_id: str = "default"
    image_base64: str = ""
    image_filename: str = ""


class ClearRequest(BaseModel):
    session_id: str = "default"


def _probe_url(url: str) -> bool:
    try:
        resp = requests.get(url, timeout=1.5)
        return resp.status_code == 200
    except Exception:
        return False


@app.get("/")
def serve_index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/api/health")
def health_check():
    services = []
    for agent_name, meta in conf.agent_registry.items():
        a2a_ok = _probe_url(f"{meta['url']}/agent.json")
        mcp_ok = _probe_url(f"http://127.0.0.1:{meta['mcp_port']}/tools")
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
    all_ok = all(s["a2a_online"] and s["mcp_online"] for s in services)
    return {"status": "healthy" if all_ok else "degraded", "services": services}


@app.post("/api/chat")
def chat_endpoint(req: ChatRequest):
    if not req.message.strip() and not req.image_base64:
        return {"reply": "请输入您的茶园农事问题或上传茶树叶片照片。", "trace": {"agents": [], "safety_alerts": []}}
    query = req.message.strip() or "请帮我诊断这张茶树叶片照片的病虫害并给出绿色防控建议。"
    return orchestrator.handle_query(
        query,
        session_id=req.session_id,
        image_base64=req.image_base64,
        image_filename=req.image_filename,
    )


@app.post("/api/chat/stream")
def chat_stream_endpoint(req: ChatRequest):
    query = req.message.strip() or "请帮我诊断这张茶树叶片照片的病虫害并给出绿色防控建议。"

    def event_generator():
        try:
            for item in orchestrator.stream_query(
                user_input=query,
                session_id=req.session_id,
                image_base64=req.image_base64,
                image_filename=req.image_filename,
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
def clear_endpoint(req: ClearRequest):
    orchestrator.clear_memory(req.session_id)
    return {"ok": True, "message": "已清空当前会话短期记忆"}


if __name__ == "__main__":
    logger.info(f"茶农智脑 Web 服务 v2 启动 -> http://{conf.api_host}:{conf.api_port}")
    uvicorn.run(app, host=conf.api_host, port=conf.api_port)
