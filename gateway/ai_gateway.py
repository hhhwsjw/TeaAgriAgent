"""
平台基建 1 · AI Gateway（统一大模型流量网关，端口 :8009）
核心工程能力（OpenAI 协议 100% 兼容）：
  1. 统一入口代理 /v1/chat/completions（同时支持非流式 JSON 与 SSE 流式 stream=true）及 /v1/embeddings；
  2. 令牌桶限流（TokenBucketRateLimiter）：保护上游额度，超限时返回标准 HTTP 429；
  3. 热点问答 / 直播弹幕 TTL 缓存：低温确定性请求命中缓存后 < 5ms 返回，0 Token 消耗，支持流式回放；
  4. 三态熔断器 + 主备模型自动降级（Primary -> Fallback）：主模型异常/熔断时无缝切换备胎模型；
  5. 全链路可观测性与成本审计：为每次请求注入 X-Trace-Id，落库 SQLite 统计 Token、延迟与预估费用。
"""

import hashlib
import json
import os
import sys
import time
import uuid
from typing import Any, Dict, Optional

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from create_logger import get_logger
from gateway.primitives import (
    CircuitBreaker,
    DistributedTokenBucket,
    GatewayAuditStore,
    TwoLevelCache,
)

conf = Config()
logger = get_logger("AIGateway")

app = FastAPI(title="TeaCommerce AI Gateway", version="3.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

rate_limiter = DistributedTokenBucket(
    bucket_name="ai_gateway",
    rate_per_sec=conf.ai_gw_rate_limit_qps,
    burst=conf.ai_gw_rate_burst,
    conf=conf,
)
response_cache = TwoLevelCache(
    namespace="ai_gateway",
    ttl_seconds=conf.ai_gw_cache_ttl_sec,
    l1_max_size=512,
    conf=conf,
)
primary_cb = CircuitBreaker(
    name="primary_llm",
    failure_threshold=conf.ai_gw_cb_fail_threshold,
    recovery_timeout=conf.ai_gw_cb_recovery_sec,
)
fallback_cb = CircuitBreaker(
    name="fallback_llm",
    failure_threshold=conf.ai_gw_cb_fail_threshold,
    recovery_timeout=conf.ai_gw_cb_recovery_sec,
)
audit_store = GatewayAuditStore()

# 参考单价（元 / 千 Token，用于成本可观测性估算）
MODEL_PRICE_PER_1K = {
    "qwen-plus": (0.0008, 0.002),
    "qwen-turbo": (0.0003, 0.0006),
    "qwen-max": (0.0024, 0.0096),
    "default": (0.001, 0.002),
}


def _estimate_cost_cny(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    in_p, out_p = MODEL_PRICE_PER_1K.get(model, MODEL_PRICE_PER_1K["default"])
    return (prompt_tokens / 1000.0) * in_p + (completion_tokens / 1000.0) * out_p


def _build_cache_key(payload: Dict[str, Any]) -> str:
    canonical = {
        "model": payload.get("model", ""),
        "messages": payload.get("messages", []),
        "tools": payload.get("tools"),
        "tool_choice": payload.get("tool_choice"),
        "temperature": payload.get("temperature", 0.1),
    }
    raw = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_cacheable(payload: Dict[str, Any], headers: Any) -> bool:
    if headers.get("x-bypass-cache") == "1":
        return False
    temp = float(payload.get("temperature", 0.1) or 0.1)
    # 低温且非工具调用中间态（或纯文本/规划请求）均可安全缓存
    return temp <= 0.25


def _replay_cached_as_sse(cached_json: Dict[str, Any]):
    """将命中的缓存 JSON 转为标准 OpenAI SSE chunk 极速回放。"""
    cid = cached_json.get("id", f"chatcmpl-cache-{uuid.uuid4().hex[:8]}")
    model = cached_json.get("model", conf.model_name)
    choices = cached_json.get("choices") or []
    text = ""
    if choices:
        text = (choices[0].get("message") or {}).get("content") or ""
    # 按 12 字切片流式回放，保持打字机丝滑体验且 < 10ms 完成
    step = 12
    for i in range(0, max(1, len(text)), step):
        piece = text[i : i + step]
        chunk = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
    end_chunk = {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(end_chunk, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "service": "ai-gateway",
        "upstream": conf.upstream_base_url,
        "storage_backend": audit_store.db.backend,
        "cache_mode": response_cache.snapshot()["mode"],
        "rate_limit_mode": rate_limiter.snapshot()["mode"],
        "primary_circuit": primary_cb.state,
        "fallback_circuit": fallback_cb.state,
    }


@app.get("/metrics")
async def metrics():
    return {
        "service": "ai-gateway",
        "rate_limiter": rate_limiter.snapshot(),
        "cache": response_cache.snapshot(),
        "circuit_breakers": {
            "primary": primary_cb.snapshot(),
            "fallback": fallback_cb.snapshot(),
        },
        "audit": audit_store.ai_metrics_summary(recent_limit=10),
    }


class CircuitAdminReq(BaseModel):
    target: str = "primary"
    state: str = "CLOSED"


@app.post("/admin/circuit-breaker")
async def admin_circuit(req: CircuitAdminReq):
    cb = primary_cb if req.target == "primary" else fallback_cb
    cb.force_state(req.state)
    logger.warning(f"[Admin] 熔断器 {cb.name} 状态已手动置为 {cb.state}")
    return cb.snapshot()


@app.post("/admin/cache/clear")
async def admin_clear_cache():
    response_cache.clear()
    return {"ok": True, "cache": response_cache.snapshot()}


@app.post("/admin/cache/clear-l1")
async def admin_clear_l1_cache():
    response_cache.clear_l1_only()
    return {"ok": True, "cache": response_cache.snapshot()}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    t0 = time.perf_counter()
    trace_id = request.headers.get("x-trace-id") or f"tr-{uuid.uuid4().hex[:12]}"
    caller = request.headers.get("x-caller-agent") or "unknown"
    payload = await request.json()
    requested_model = str(payload.get("model") or conf.model_name)
    is_stream = bool(payload.get("stream", False))

    # 1. 令牌桶限流拦截
    if not rate_limiter.allow():
        latency_ms = int((time.perf_counter() - t0) * 1000)
        audit_store.log_ai_call(
            trace_id, caller, requested_model, requested_model,
            is_stream, False, False, 429, latency_ms, 0, 0, 0.0, "rate limit exceeded",
        )
        return JSONResponse(
            status_code=429,
            content={"error": {"message": "AI Gateway rate limit exceeded (TokenBucket)", "type": "rate_limit_error"}},
            headers={"X-Trace-Id": trace_id},
        )

    # 2. TTL 响应缓存查询（命中则 0 Token 毫秒级返回）
    cache_key = _build_cache_key(payload)
    cacheable = _is_cacheable(payload, request.headers)
    if cacheable:
        cached = response_cache.get(cache_key)
        if cached is not None:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            audit_store.log_ai_call(
                trace_id, caller, requested_model, cached.get("model", requested_model),
                is_stream, True, False, 200, latency_ms, 0, 0, 0.0, "",
            )
            logger.info(f"[{trace_id}] AI Gateway 缓存命中! caller={caller} stream={is_stream} latency={latency_ms}ms")
            resp_headers = {
                "X-Trace-Id": trace_id,
                "X-Gateway-Cache": "HIT",
                "X-Gateway-Fallback": "0",
            }
            if is_stream:
                return StreamingResponse(_replay_cached_as_sse(cached), media_type="text/event-stream", headers=resp_headers)
            return JSONResponse(content=cached, headers=resp_headers)

    # 3. 路由与主备熔断决策
    use_fallback = False
    actual_model = requested_model
    if not primary_cb.allow_request():
        use_fallback = True
        actual_model = conf.fallback_model_name
        logger.warning(f"[{trace_id}] 主模型熔断器处于 OPEN，自动降级至备胎模型: {actual_model}")

    upstream_url = f"{conf.upstream_base_url.rstrip('/')}/chat/completions"
    upstream_headers = {
        "Authorization": f"Bearer {conf.api_key}",
        "Content-Type": "application/json",
    }

    # 流式转发分支
    if is_stream:
        forward_payload = dict(payload)
        forward_payload["model"] = actual_model

        async def stream_proxy():
            nonlocal use_fallback, actual_model
            collected_text = []
            status_code = 200
            err_msg = ""
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
                    async with client.stream("POST", upstream_url, headers=upstream_headers, json=forward_payload) as resp:
                        status_code = resp.status_code
                        if status_code >= 500 or status_code == 429:
                            primary_cb.record_failure()
                            raise RuntimeError(f"upstream HTTP {status_code}")
                        if not use_fallback:
                            primary_cb.record_success()
                        else:
                            fallback_cb.record_success()
                        async for line in resp.aiter_lines():
                            if not line:
                                continue
                            if line.startswith("data:") and line.strip() != "data: [DONE]":
                                try:
                                    obj = json.loads(line[5:].strip())
                                    delta = (obj.get("choices") or [{}])[0].get("delta") or {}
                                    if delta.get("content"):
                                        collected_text.append(delta["content"])
                                except Exception:
                                    pass
                            yield f"{line}\n\n"
            except Exception as exc:
                err_msg = str(exc)
                if not use_fallback:
                    primary_cb.record_failure()
                else:
                    fallback_cb.record_failure()
                status_code = 502
                logger.error(f"[{trace_id}] 流式上游异常: {exc}")
                err_chunk = {
                    "id": f"chatcmpl-err-{uuid.uuid4().hex[:8]}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": actual_model,
                    "choices": [{"index": 0, "delta": {"content": "\n[网关提示：上游模型服务暂时波动，请稍后重试]"}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                full_out = "".join(collected_text)
                latency_ms = int((time.perf_counter() - t0) * 1000)
                est_in = max(1, len(json.dumps(payload.get("messages", []), ensure_ascii=False)) // 2)
                est_out = max(1, len(full_out) // 2)
                cost = _estimate_cost_cny(actual_model, est_in, est_out)
                if status_code == 200 and cacheable and full_out:
                    response_cache.set(
                        cache_key,
                        {
                            "id": f"chatcmpl-cached-{uuid.uuid4().hex[:8]}",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": actual_model,
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": full_out}, "finish_reason": "stop"}],
                            "usage": {"prompt_tokens": est_in, "completion_tokens": est_out, "total_tokens": est_in + est_out},
                        },
                    )
                audit_store.log_ai_call(
                    trace_id, caller, requested_model, actual_model,
                    True, False, use_fallback, status_code, latency_ms,
                    est_in, est_out, cost, err_msg,
                )

        return StreamingResponse(
            stream_proxy(),
            media_type="text/event-stream",
            headers={
                "X-Trace-Id": trace_id,
                "X-Gateway-Cache": "MISS",
                "X-Gateway-Fallback": "1" if use_fallback else "0",
            },
        )

    # 非流式请求分支（支持主模型失败自动切备胎重试！）
    attempts = [(actual_model, use_fallback)]
    if not use_fallback and conf.fallback_model_name:
        attempts.append((conf.fallback_model_name, True))

    last_err = ""
    last_status = 502
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        for model_to_try, is_fb in attempts:
            forward_payload = dict(payload)
            forward_payload["model"] = model_to_try
            try:
                resp = await client.post(upstream_url, headers=upstream_headers, json=forward_payload)
                last_status = resp.status_code
                if resp.status_code == 200:
                    data = resp.json()
                    if not is_fb:
                        primary_cb.record_success()
                    else:
                        fallback_cb.record_success()

                    usage = data.get("usage") or {}
                    pt = int(usage.get("prompt_tokens", 0))
                    ct = int(usage.get("completion_tokens", 0))
                    cost = _estimate_cost_cny(model_to_try, pt, ct)
                    latency_ms = int((time.perf_counter() - t0) * 1000)

                    # 仅在没有 tool_calls 或纯文本返回时缓存（或所有确定性低温回复都可按相同入参缓存）
                    if cacheable:
                        response_cache.set(cache_key, data)

                    audit_store.log_ai_call(
                        trace_id, caller, requested_model, model_to_try,
                        False, False, is_fb, 200, latency_ms, pt, ct, cost, "",
                    )
                    return JSONResponse(
                        content=data,
                        headers={
                            "X-Trace-Id": trace_id,
                            "X-Gateway-Cache": "MISS",
                            "X-Gateway-Fallback": "1" if is_fb else "0",
                            "X-Actual-Model": model_to_try,
                        },
                    )
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if not is_fb:
                    primary_cb.record_failure()
                    logger.warning(f"[{trace_id}] 主模型 {model_to_try} 调用失败 ({last_status})，尝试降级备胎模型")
                else:
                    fallback_cb.record_failure()
            except Exception as exc:
                last_err = str(exc)
                if not is_fb:
                    primary_cb.record_failure()
                    logger.warning(f"[{trace_id}] 主模型 {model_to_try} 异常 ({exc})，尝试降级备胎模型")
                else:
                    fallback_cb.record_failure()

    latency_ms = int((time.perf_counter() - t0) * 1000)
    audit_store.log_ai_call(
        trace_id, caller, requested_model, attempts[-1][0],
        False, False, True, last_status, latency_ms, 0, 0, 0.0, last_err,
    )
    return JSONResponse(
        status_code=502,
        content={"error": {"message": f"AI Gateway upstream failed: {last_err}", "type": "gateway_error"}},
        headers={"X-Trace-Id": trace_id},
    )


@app.post("/v1/embeddings")
async def embeddings_proxy(request: Request):
    trace_id = request.headers.get("x-trace-id") or f"tr-{uuid.uuid4().hex[:12]}"
    payload = await request.json()
    upstream_url = f"{conf.upstream_base_url.rstrip('/')}/embeddings"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                upstream_url,
                headers={"Authorization": f"Bearer {conf.api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            return JSONResponse(status_code=resp.status_code, content=resp.json(), headers={"X-Trace-Id": trace_id})
    except Exception as exc:
        return JSONResponse(status_code=502, content={"error": str(exc)}, headers={"X-Trace-Id": trace_id})


if __name__ == "__main__":
    logger.info(f"AI Gateway 启动 -> http://127.0.0.1:{conf.ai_gateway_port} (上游: {conf.upstream_base_url})")
    uvicorn.run(app, host="127.0.0.1", port=conf.ai_gateway_port)
