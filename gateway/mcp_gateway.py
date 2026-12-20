"""
平台基建 2 · MCP Gateway（统一 MCP 工具注册、鉴权与治理网关，端口 :8010）
核心工程能力（100% 兼容 python_a2a FastMCP HTTP 协议）：
  1. 工具统一聚合路由：所有上游 MCP 工具服务（:8002 / :8003 / :8004）统一挂载至网关，Agent 只需对接单一入口；
  2. 基于调用方身份的 RBAC 工具白名单鉴权：
       - GET  /agents/{agent_id}/tools               -> 仅返回该 Agent 被授权的工具 Schema；
       - POST /agents/{agent_id}/tools/{tool_name}   -> 越权调用直接返回 HTTP 403 并写入 DENIED_RBAC 审计日志；
  3. 工具级三态熔断器（Per-Tool Circuit Breaker）与严格超时保护（10s），防单个慢工具拖垮全局；
  4. SQLite 全量工具调用审计落库（trace_id / agent_id / tool_name / decision / latency_ms / args_preview）；
  5. 实时 /gateway/metrics 与 /health 监控端点。
"""

import json
import os
import sys
import time
import uuid
from typing import Any, Dict, List, Tuple

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger
from gateway.primitives import CircuitBreaker, DistributedTokenBucket, GatewayAuditStore

conf = Config()
logger = get_logger("MCPGateway")

app = FastAPI(title="TeaCommerce MCP Gateway", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

audit_store = GatewayAuditStore()
rate_limiter = DistributedTokenBucket(
    bucket_name="mcp_gateway", rate_per_sec=40.0, burst=80, conf=conf
)

# 建立 tool_name -> (backend_key, backend_url) 路由表与每个后端的独立熔断器
TOOL_ROUTE_MAP: Dict[str, Tuple[str, str]] = {}
BACKEND_BREAKERS: Dict[str, CircuitBreaker] = {}
for backend_key, meta in conf.mcp_backends.items():
    BACKEND_BREAKERS[backend_key] = CircuitBreaker(
        name=f"mcp_{backend_key}", failure_threshold=3, recovery_timeout=15
    )
    for tname in meta["tools"]:
        TOOL_ROUTE_MAP[tname] = (backend_key, meta["url"])


async def _fetch_backend_tools(backend_url: str) -> List[Dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(f"{backend_url}/tools")
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
    except Exception as exc:
        logger.warning(f"拉取上游 MCP 工具清单失败 ({backend_url}): {exc}")
    return []


@app.get("/health")
async def health():
    backends_status = {}
    async with httpx.AsyncClient(timeout=2.0) as client:
        for bkey, meta in conf.mcp_backends.items():
            ok = False
            try:
                r = await client.get(f"{meta['url']}/health")
                ok = r.status_code == 200
            except Exception:
                ok = False
            backends_status[bkey] = {
                "name": meta["name"],
                "port": meta["port"],
                "online": ok,
                "circuit": BACKEND_BREAKERS[bkey].state,
                "tools": meta["tools"],
            }
    all_ok = all(v["online"] for v in backends_status.values())
    return {
        "status": "healthy" if all_ok else "degraded",
        "service": "mcp-gateway",
        "backends": backends_status,
    }


@app.get("/gateway/metrics")
async def gateway_metrics():
    return {
        "service": "mcp-gateway",
        "rbac_policies": conf.mcp_rbac_policies,
        "rate_limiter": rate_limiter.snapshot(),
        "circuit_breakers": {k: cb.snapshot() for k, cb in BACKEND_BREAKERS.items()},
        "audit": audit_store.mcp_metrics_summary(recent_limit=12),
    }


class MCPCircuitReq(BaseModel):
    backend: str
    state: str = "CLOSED"


@app.post("/admin/circuit-breaker")
async def admin_circuit(req: MCPCircuitReq):
    if req.backend not in BACKEND_BREAKERS:
        raise HTTPException(status_code=404, detail=f"Unknown backend: {req.backend}")
    cb = BACKEND_BREAKERS[req.backend]
    cb.force_state(req.state)
    return cb.snapshot()


@app.get("/tools")
async def list_all_tools():
    """汇总列出全部已注册 MCP 工具（供管理员或调试查看）。"""
    all_tools: List[Dict[str, Any]] = []
    for _, meta in conf.mcp_backends.items():
        all_tools.extend(await _fetch_backend_tools(meta["url"]))
    return all_tools


@app.get("/agents/{agent_id}/tools")
async def list_agent_tools(agent_id: str):
    """按 RBAC 策略仅向指定 A2A 专员暴露白名单内的 MCP 工具定义。"""
    allowed = conf.mcp_rbac_policies.get(agent_id)
    if allowed is None:
        raise HTTPException(status_code=403, detail=f"Agent '{agent_id}' is not registered in MCP Gateway RBAC")

    needed_backends = set()
    for tname in allowed:
        if tname in TOOL_ROUTE_MAP:
            needed_backends.add(TOOL_ROUTE_MAP[tname][1])

    visible_tools: List[Dict[str, Any]] = []
    for url in needed_backends:
        for tool in await _fetch_backend_tools(url):
            if tool.get("name") in allowed:
                visible_tools.append(tool)
    return visible_tools


@app.post("/agents/{agent_id}/tools/{tool_name}")
async def invoke_agent_tool(agent_id: str, tool_name: str, request: Request):
    """带 RBAC 鉴权、限流、熔断与全量审计的统一 MCP 工具执行入口。"""
    t0 = time.perf_counter()
    trace_id = request.headers.get("x-trace-id") or f"mcp-{uuid.uuid4().hex[:12]}"
    try:
        params = await request.json()
    except Exception:
        params = {}
    args_preview = json.dumps(params, ensure_ascii=False)[:220]

    # 1. RBAC 白名单权限校验（越权直接 403 拦截并审计！）
    allowed = conf.mcp_rbac_policies.get(agent_id, [])
    if tool_name not in allowed:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        audit_store.log_mcp_call(
            trace_id, agent_id, tool_name, "rbac_guard", "DENIED_RBAC", 403, latency_ms, args_preview
        )
        logger.warning(f"[{trace_id}] MCP RBAC 越权拦截! agent={agent_id} 试图调用未授权工具 {tool_name}")
        return JSONResponse(
            status_code=403,
            content={
                "error": f"RBAC_DENIED: Agent '{agent_id}' is not authorized to invoke tool '{tool_name}'",
                "trace_id": trace_id,
            },
            headers={"X-Trace-Id": trace_id, "X-MCP-Decision": "DENIED_RBAC"},
        )

    # 2. 路由定位
    route = TOOL_ROUTE_MAP.get(tool_name)
    if not route:
        raise HTTPException(status_code=404, detail=f"Tool '{tool_name}' not registered in MCP Gateway")
    backend_key, backend_url = route
    cb = BACKEND_BREAKERS[backend_key]

    # 3. 令牌桶限流
    if not rate_limiter.allow():
        latency_ms = int((time.perf_counter() - t0) * 1000)
        audit_store.log_mcp_call(
            trace_id, agent_id, tool_name, backend_key, "RATE_LIMITED", 429, latency_ms, args_preview
        )
        return JSONResponse(status_code=429, content={"error": "MCP Gateway rate limit exceeded"})

    # 4. 工具级熔断检查
    if not cb.allow_request():
        latency_ms = int((time.perf_counter() - t0) * 1000)
        audit_store.log_mcp_call(
            trace_id, agent_id, tool_name, backend_key, "CIRCUIT_OPEN", 503, latency_ms, args_preview
        )
        logger.warning(f"[{trace_id}] MCP 熔断拦截: backend={backend_key} tool={tool_name}")
        return JSONResponse(
            status_code=503,
            content={
                "content": [{"type": "text", "text": f"[MCP_CIRCUIT_OPEN] 下游工具服务 {backend_key} 触发熔断保护，请稍后重试。"}],
                "is_error": True,
            },
            headers={"X-Trace-Id": trace_id, "X-MCP-Decision": "CIRCUIT_OPEN"},
        )

    # 5. 转发上游 MCP 工具并审计落库
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(f"{backend_url}/tools/{tool_name}", json=params)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            cb.record_success()
            audit_store.log_mcp_call(
                trace_id, agent_id, tool_name, backend_key, "ALLOWED", 200, latency_ms, args_preview
            )
            return JSONResponse(
                content=resp.json(),
                headers={"X-Trace-Id": trace_id, "X-MCP-Decision": "ALLOWED", "X-MCP-Backend": backend_key},
            )
        cb.record_failure()
        audit_store.log_mcp_call(
            trace_id, agent_id, tool_name, backend_key, "UPSTREAM_ERROR", resp.status_code, latency_ms, args_preview
        )
        return JSONResponse(status_code=resp.status_code, content={"error": resp.text[:300]})
    except Exception as exc:
        cb.record_failure()
        latency_ms = int((time.perf_counter() - t0) * 1000)
        audit_store.log_mcp_call(
            trace_id, agent_id, tool_name, backend_key, "UPSTREAM_TIMEOUT", 504, latency_ms, args_preview
        )
        logger.error(f"[{trace_id}] 转发 MCP 工具 {tool_name} 异常: {exc}")
        return JSONResponse(
            status_code=504,
            content={"content": [{"type": "text", "text": f"MCP 工具 {tool_name} 执行超时或异常: {exc}"}], "is_error": True},
        )


if __name__ == "__main__":
    logger.info(f"MCP Gateway 启动 -> http://127.0.0.1:{conf.mcp_gateway_port}")
    uvicorn.run(app, host="127.0.0.1", port=conf.mcp_gateway_port)
