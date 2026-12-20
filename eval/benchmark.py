"""
TeaCommerce-Agent v3 —— 双网关并发压测与多级缓存加速比基准（eval/benchmark.py）
模拟直播间大促高并发场景，产出真实可复现的后端性能指标：
  1. AI Gateway 热点弹幕并发压测（30 并发，验证 L1+L2 Redis 缓存命中率、QPS、P50/P95 延迟与 Token 节省率）；
  2. MCP Gateway 并发算价 & 广告法校验压测（40 并发，验证 MySQL 确定性工具吞吐 QPS 与 P95 延迟）。
"""

import asyncio
import json
import os
import statistics
import time
import httpx

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AI_GW_URL = "http://127.0.0.1:8009"
MCP_GW_URL = "http://127.0.0.1:8010"


def _percentile(values, p):
    if not values:
        return 0
    s = sorted(values)
    idx = min(len(s) - 1, int(len(s) * p))
    return s[idx]


async def bench_ai_gateway_hot_barrage():
    """模拟直播间 30 次并发热点弹幕查询（先预热 1 次冷请求，再测 30 并发缓存直出）。"""
    payload = {
        "model": "qwen-turbo",
        "temperature": 0.1,
        "messages": [{"role": "user", "content": "直播间3号链接福鼎五年老白茶送长辈合适吗？用一句话回复。"}],
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        # 1. 冷启动穿透上游
        t0 = time.perf_counter()
        r0 = await client.post(
            f"{AI_GW_URL}/v1/chat/completions",
            headers={"X-Caller-Agent": "BenchWarmup"},
            json=payload,
        )
        cold_ms = int((time.perf_counter() - t0) * 1000)
        assert r0.status_code == 200, f"Warmup failed: {r0.text}"

        # 2. 30 并发热点弹幕冲击
        async def one_req():
            ts = time.perf_counter()
            r = await client.post(
                f"{AI_GW_URL}/v1/chat/completions",
                headers={"X-Caller-Agent": "BenchLiveBarrage"},
                json=payload,
            )
            return r.status_code, r.headers.get("X-Gateway-Cache", ""), int((time.perf_counter() - ts) * 1000)

        t_start = time.perf_counter()
        res = await asyncio.gather(*[one_req() for _ in range(30)])
        wall_sec = max(0.001, time.perf_counter() - t_start)

    ok_lat = [lat for code, _, lat in res if code == 200]
    hits = sum(1 for code, ch, _ in res if code == 200 and ch == "HIT")
    limited = sum(1 for code, _, _ in res if code == 429)
    p50 = int(statistics.median(ok_lat)) if ok_lat else 0
    p95 = _percentile(ok_lat, 0.95)
    return {
        "total_requests": len(res),
        "cold_miss_latency_ms": cold_ms,
        "cache_hits": hits,
        "rate_limited_429": limited,
        "qps": round(len(res) / wall_sec, 1),
        "p50_ms": p50,
        "p95_ms": p95,
        "speedup_ratio": round(cold_ms / max(1, p50), 1),
        "token_savings_pct": round(hits / max(1, len(ok_lat)) * 100.0, 1),
    }


async def bench_mcp_gateway_pricing():
    """模拟 40 次并发调用 MCP Gateway 确定性算价与广告法红线扫描。"""
    async with httpx.AsyncClient(timeout=15.0) as client:
        async def one_call(i: int):
            ts = time.perf_counter()
            if i % 2 == 0:
                r = await client.post(
                    f"{MCP_GW_URL}/agents/PricingInventoryAssistant/tools/calculate_order_quote",
                    json={"product": "老白茶", "qty": "2", "channel": "live"},
                )
            else:
                r = await client.post(
                    f"{MCP_GW_URL}/agents/LiveComplianceAssistant/tools/check_ad_compliance",
                    json={"text": "福鼎老白茶五年陈化，枣香绵甜，茶性温和顺口"},
                )
            return r.status_code, int((time.perf_counter() - ts) * 1000)

        t_start = time.perf_counter()
        res = await asyncio.gather(*[one_call(i) for i in range(40)])
        wall_sec = max(0.001, time.perf_counter() - t_start)

    ok_lat = [lat for code, lat in res if code == 200]
    return {
        "total_requests": len(res),
        "success_count": len(ok_lat),
        "qps": round(len(ok_lat) / wall_sec, 1),
        "p50_ms": int(statistics.median(ok_lat)) if ok_lat else 0,
        "p95_ms": _percentile(ok_lat, 0.95),
    }


async def main():
    print("=" * 72)
    print("  🚀 茶源智播 (TeaCommerce-Agent v3) 双网关并发压测基准")
    print("=" * 72)
    ai_bench = await bench_ai_gateway_hot_barrage()
    mcp_bench = await bench_mcp_gateway_pricing()

    print(f"  [AI Gateway 热点弹幕 30 并发]")
    print(f"    冷请求穿透={ai_bench['cold_miss_latency_ms']}ms | 缓存命中 P50={ai_bench['p50_ms']}ms / P95={ai_bench['p95_ms']}ms")
    print(f"    吞吐={ai_bench['qps']} QPS | 加速比={ai_bench['speedup_ratio']}x | Token 节省={ai_bench['token_savings_pct']}% | 命中={ai_bench['cache_hits']}/{ai_bench['total_requests']}")

    print(f"\n  [MCP Gateway 算价+合规 40 并发]")
    print(f"    成功={mcp_bench['success_count']}/{mcp_bench['total_requests']} | 吞吐={mcp_bench['qps']} QPS | P50={mcp_bench['p50_ms']}ms / P95={mcp_bench['p95_ms']}ms")

    out = {"ai_gateway_hot_barrage": ai_bench, "mcp_gateway_concurrent": mcp_bench}
    with open(os.path.join(PROJECT_ROOT, "eval", "benchmark_report.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("\n  已保存至 eval/benchmark_report.json")


if __name__ == "__main__":
    asyncio.run(main())
