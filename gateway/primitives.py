"""
后端治理基础原语（gateway/primitives.py）
整合工业级网关核心组件：
  1. CircuitBreaker         : 三态熔断器（CLOSED / OPEN / HALF_OPEN）
  2. TwoLevelCache          : L1 本地 LRU+TTL（Python版Caffeine思路）+ L2 Redis 多级缓存
  3. DistributedTokenBucket : Redis Lua 原子分布式令牌桶限流（断网降级本地令牌桶）
  4. GatewayAuditStore      : 基于 MySQL 8（UnifiedDB）的 AI/MCP 双网关审计与指标落库
"""

import threading
import time
from typing import Any, Dict, Optional

from storage.cache import DistributedTokenBucket, TwoLevelCache
from storage.db import UnifiedDB

__all__ = [
    "CircuitBreaker",
    "TwoLevelCache",
    "DistributedTokenBucket",
    "GatewayAuditStore",
]


class CircuitBreaker:
    """经典三态熔断器：CLOSED -> OPEN -> HALF_OPEN -> CLOSED。"""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"

    def __init__(self, name: str, failure_threshold: int = 3, recovery_timeout: int = 20):
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout = max(1, recovery_timeout)
        self.state = self.CLOSED
        self.failure_count = 0
        self.opened_at: Optional[float] = None
        self.trip_count = 0
        self._lock = threading.Lock()

    def allow_request(self) -> bool:
        with self._lock:
            if self.state == self.CLOSED:
                return True
            if self.state == self.OPEN:
                if self.opened_at and (time.monotonic() - self.opened_at) >= self.recovery_timeout:
                    self.state = self.HALF_OPEN
                    return True
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self.failure_count = 0
            self.state = self.CLOSED
            self.opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self.failure_count += 1
            if self.state == self.HALF_OPEN or self.failure_count >= self.failure_threshold:
                if self.state != self.OPEN:
                    self.trip_count += 1
                self.state = self.OPEN
                self.opened_at = time.monotonic()

    def force_state(self, state: str) -> None:
        with self._lock:
            normalized = state.upper()
            if normalized in (self.CLOSED, self.OPEN, self.HALF_OPEN):
                self.state = normalized
                if normalized == self.OPEN:
                    self.opened_at = time.monotonic()
                    self.failure_count = self.failure_threshold
                    self.trip_count += 1
                elif normalized == self.CLOSED:
                    self.failure_count = 0
                    self.opened_at = None

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            remaining = 0.0
            if self.state == self.OPEN and self.opened_at is not None:
                remaining = max(0.0, self.recovery_timeout - (time.monotonic() - self.opened_at))
            return {
                "name": self.name,
                "state": self.state,
                "failure_count": self.failure_count,
                "failure_threshold": self.failure_threshold,
                "trip_count": self.trip_count,
                "recovery_remaining_sec": round(remaining, 1),
            }


class GatewayAuditStore:
    """基于 UnifiedDB（MySQL 8 主库 + 本地降级）的双网关审计落库与统计。"""

    def __init__(self, db: Optional[UnifiedDB] = None):
        self.db = db or UnifiedDB()

    def log_ai_call(
        self,
        trace_id: str,
        caller: str,
        requested_model: str,
        actual_model: str,
        stream: bool,
        cache_hit: bool,
        fallback_used: bool,
        status_code: int,
        latency_ms: int,
        prompt_tokens: int,
        completion_tokens: int,
        est_cost_cny: float,
        error_msg: str = "",
    ) -> None:
        self.db.execute(
            """
            INSERT INTO ai_gateway_logs (
                trace_id, caller, requested_model, actual_model, stream,
                cache_hit, fallback_used, status_code, latency_ms,
                prompt_tokens, completion_tokens, est_cost_cny, error_msg
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                trace_id,
                caller,
                requested_model,
                actual_model,
                1 if stream else 0,
                1 if cache_hit else 0,
                1 if fallback_used else 0,
                status_code,
                latency_ms,
                prompt_tokens,
                completion_tokens,
                round(est_cost_cny, 6),
                error_msg[:300],
            ),
        )

    def log_mcp_call(
        self,
        trace_id: str,
        agent_id: str,
        tool_name: str,
        backend: str,
        decision: str,
        status_code: int,
        latency_ms: int,
        args_preview: str = "",
    ) -> None:
        self.db.execute(
            """
            INSERT INTO mcp_audit_logs (
                trace_id, agent_id, tool_name, backend, decision,
                status_code, latency_ms, args_preview
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                trace_id,
                agent_id,
                tool_name,
                backend,
                decision,
                status_code,
                latency_ms,
                args_preview[:240],
            ),
        )

    def ai_metrics_summary(self, recent_limit: int = 10) -> Dict[str, Any]:
        row = self.db.fetchone(
            """
            SELECT
                COUNT(*) AS total_calls,
                COALESCE(SUM(cache_hit), 0) AS cache_hits,
                COALESCE(SUM(fallback_used), 0) AS fallback_calls,
                COALESCE(SUM(CASE WHEN status_code >= 400 THEN 1 ELSE 0 END), 0) AS error_calls,
                COALESCE(SUM(prompt_tokens), 0) AS total_prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS total_completion_tokens,
                COALESCE(SUM(est_cost_cny), 0.0) AS total_cost_cny,
                COALESCE(AVG(latency_ms), 0.0) AS avg_latency_ms
            FROM ai_gateway_logs
            """
        ) or {}
        recent = self.db.fetchall(
            """
            SELECT CAST(created_at AS CHAR) AS created_at, trace_id, caller, actual_model, cache_hit,
                   fallback_used, status_code, latency_ms,
                   (prompt_tokens + completion_tokens) AS total_tokens
            FROM ai_gateway_logs
            ORDER BY id DESC LIMIT %s
            """
            if self.db.backend == "mysql"
            else """
            SELECT created_at, trace_id, caller, actual_model, cache_hit,
                   fallback_used, status_code, latency_ms,
                   (prompt_tokens + completion_tokens) AS total_tokens
            FROM ai_gateway_logs
            ORDER BY id DESC LIMIT %s
            """,
            (recent_limit,),
        )
        total = int(row.get("total_calls") or 0)
        hits = int(row.get("cache_hits") or 0)
        return {
            "storage_backend": self.db.backend,
            "total_calls": total,
            "cache_hits": hits,
            "cache_hit_rate_pct": round((hits / total * 100.0) if total else 0.0, 2),
            "fallback_calls": int(row.get("fallback_calls") or 0),
            "error_calls": int(row.get("error_calls") or 0),
            "total_prompt_tokens": int(row.get("total_prompt_tokens") or 0),
            "total_completion_tokens": int(row.get("total_completion_tokens") or 0),
            "total_cost_cny": round(float(row.get("total_cost_cny") or 0.0), 5),
            "avg_latency_ms": round(float(row.get("avg_latency_ms") or 0.0), 1),
            "recent_logs": recent,
        }

    def mcp_metrics_summary(self, recent_limit: int = 12) -> Dict[str, Any]:
        row = self.db.fetchone(
            """
            SELECT
                COUNT(*) AS total_calls,
                COALESCE(SUM(CASE WHEN decision = 'ALLOWED' THEN 1 ELSE 0 END), 0) AS allowed_calls,
                COALESCE(SUM(CASE WHEN decision = 'DENIED_RBAC' THEN 1 ELSE 0 END), 0) AS rbac_denied_calls,
                COALESCE(SUM(CASE WHEN decision = 'CIRCUIT_OPEN' THEN 1 ELSE 0 END), 0) AS circuit_rejected_calls,
                COALESCE(AVG(latency_ms), 0.0) AS avg_latency_ms
            FROM mcp_audit_logs
            """
        ) or {}
        recent = self.db.fetchall(
            """
            SELECT CAST(created_at AS CHAR) AS created_at, trace_id, agent_id, tool_name, backend,
                   decision, status_code, latency_ms
            FROM mcp_audit_logs
            ORDER BY id DESC LIMIT %s
            """
            if self.db.backend == "mysql"
            else """
            SELECT created_at, trace_id, agent_id, tool_name, backend,
                   decision, status_code, latency_ms
            FROM mcp_audit_logs
            ORDER BY id DESC LIMIT %s
            """,
            (recent_limit,),
        )
        return {
            "storage_backend": self.db.backend,
            "total_calls": int(row.get("total_calls") or 0),
            "allowed_calls": int(row.get("allowed_calls") or 0),
            "rbac_denied_calls": int(row.get("rbac_denied_calls") or 0),
            "circuit_rejected_calls": int(row.get("circuit_rejected_calls") or 0),
            "avg_latency_ms": round(float(row.get("avg_latency_ms") or 0.0), 1),
            "recent_logs": recent,
        }
