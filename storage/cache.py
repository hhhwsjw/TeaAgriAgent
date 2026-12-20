"""
多级缓存与分布式限流层（storage/cache.py）
核心设计（对标 Java 后端 Caffeine + Redis 二级缓存最佳实践）：
  1. TwoLevelCache（L1 本地内存 LRU+TTL 缓存 + L2 Redis 分布式缓存）：
       - 读路径：先查 L1（微秒级） -> 未命中查 L2 Redis（毫秒级并回填 L1） -> 穿透走上游；
       - 写路径：同步写入 L1 与 L2 Redis（带 TTL 过期）；
       - 容错降级：Redis 未启动或网络抖动时自动平滑退化为 L1 本地缓存，绝不阻塞业务。
  2. DistributedTokenBucket（Redis Lua 脚本原子分布式令牌桶限流）：
       - 已连 Redis 时使用 Lua 脚本保证“计算补令牌 + 扣减”原子性，支持多节点网关共享配额；
       - 未连 Redis 时自动降级为线程安全的本地内存令牌桶。
"""

import json
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional

import redis

from config import Config
from create_logger import get_logger

logger = get_logger("StorageCache")

# Redis 原子令牌桶 Lua 脚本（经典后端高并发限流实现）
REDIS_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local rate = tonumber(ARGV[1])
local burst = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local last_ts = tonumber(data[2])

if tokens == nil then
    tokens = burst
    last_ts = now
else
    local elapsed = math.max(0, now - last_ts)
    tokens = math.min(burst, tokens + elapsed * rate)
    last_ts = now
end

local allowed = 0
if tokens >= cost then
    tokens = tokens - cost
    allowed = 1
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', last_ts)
redis.call('EXPIRE', key, 120)
return {allowed, tostring(tokens)}
"""


def _create_redis_client(conf: Config) -> Optional[redis.Redis]:
    try:
        client = redis.Redis(
            host=conf.redis_host,
            port=conf.redis_port,
            db=conf.redis_db,
            password=conf.redis_password,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
            decode_responses=True,
        )
        client.ping()
        logger.info(f"已连接 L2 Redis 缓存与分布式限流 -> {conf.redis_host}:{conf.redis_port}/{conf.redis_db}")
        return client
    except Exception as exc:
        logger.warning(f"Redis 暂未连接（{exc}），自动降级为 L1 本地内存缓存与本地限流")
        return None


class TwoLevelCache:
    """L1 本地 LRU+TTL 缓存（Python 版 Caffeine 思路）+ L2 Redis 分布式缓存。"""

    def __init__(
        self,
        namespace: str = "ai_gw",
        ttl_seconds: int = 180,
        l1_max_size: int = 512,
        conf: Optional[Config] = None,
    ):
        self.conf = conf or Config()
        self.namespace = namespace
        self.ttl = max(1, ttl_seconds)
        self.l1_ttl = max(1, min(self.ttl, 90))
        self.l1_max_size = max(16, l1_max_size)

        self._l1: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self._redis = _create_redis_client(self.conf)

        self.l1_hits = 0
        self.l2_hits = 0
        self.misses = 0

    def _rkey(self, key: str) -> str:
        return f"tea_commerce:{self.namespace}:cache:{key}"

    def get(self, key: str) -> Optional[Any]:
        # 1. 优先命中 L1 本地缓存（微秒级）
        with self._lock:
            item = self._l1.get(key)
            if item is not None:
                expires_at, val = item
                if time.monotonic() <= expires_at:
                    self._l1.move_to_end(key)
                    self.l1_hits += 1
                    return val
                del self._l1[key]

        # 2. L1 未命中 -> 查 L2 Redis 分布式缓存并回填 L1
        if self._redis is not None:
            try:
                raw = self._redis.get(self._rkey(key))
                if raw is not None:
                    val = json.loads(raw)
                    with self._lock:
                        self._put_l1_unlocked(key, val)
                        self.l2_hits += 1
                    return val
            except Exception as exc:
                logger.warning(f"L2 Redis 读取异常，本次回退穿透: {exc}")

        with self._lock:
            self.misses += 1
        return None

    def _put_l1_unlocked(self, key: str, value: Any) -> None:
        self._l1[key] = (time.monotonic() + self.l1_ttl, value)
        self._l1.move_to_end(key)
        while len(self._l1) > self.l1_max_size:
            self._l1.popitem(last=False)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._put_l1_unlocked(key, value)
        if self._redis is not None:
            try:
                self._redis.setex(self._rkey(key), self.ttl, json.dumps(value, ensure_ascii=False))
            except Exception as exc:
                logger.warning(f"L2 Redis 写入异常（L1 仍有效）: {exc}")

    def clear(self) -> None:
        with self._lock:
            self._l1.clear()
        if self._redis is not None:
            try:
                pattern = f"tea_commerce:{self.namespace}:cache:*"
                keys = list(self._redis.scan_iter(match=pattern, count=200))
                if keys:
                    self._redis.delete(*keys)
            except Exception:
                pass

    def clear_l1_only(self) -> None:
        """仅清空 L1 本地缓存（用于测试验证 L2 Redis 跨进程/冷启动回填命中）。"""
        with self._lock:
            self._l1.clear()

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            total_hits = self.l1_hits + self.l2_hits
            total = total_hits + self.misses
            redis_ok = self._redis is not None
            return {
                "mode": "L1(Local-LRU)+L2(Redis)" if redis_ok else "L1(Local-LRU-only)",
                "redis_connected": redis_ok,
                "l1_size": len(self._l1),
                "l1_max_size": self.l1_max_size,
                "ttl_sec": self.ttl,
                "l1_hits": self.l1_hits,
                "l2_hits": self.l2_hits,
                "hits": total_hits,
                "misses": self.misses,
                "hit_rate_pct": round((total_hits / total * 100.0) if total else 0.0, 2),
            }


class DistributedTokenBucket:
    """基于 Redis Lua 脚本的分布式原子令牌桶限流器（断网自动降级本地令牌桶）。"""

    def __init__(
        self,
        bucket_name: str,
        rate_per_sec: float = 20.0,
        burst: int = 40,
        conf: Optional[Config] = None,
    ):
        self.conf = conf or Config()
        self.bucket_key = f"tea_commerce:ratelimit:{bucket_name}"
        self.rate = max(0.1, float(rate_per_sec))
        self.burst = max(1, int(burst))
        self.tokens = float(self.burst)
        self.last_refill = time.monotonic()
        self.rejected_count = 0
        self._lock = threading.Lock()
        self._redis = _create_redis_client(self.conf)
        self._lua = self._redis.register_script(REDIS_TOKEN_BUCKET_LUA) if self._redis else None

    def allow(self, cost: float = 1.0) -> bool:
        if self._lua is not None:
            try:
                res = self._lua(
                    keys=[self.bucket_key],
                    args=[self.rate, self.burst, time.time(), cost],
                )
                allowed = int(res[0]) == 1
                if not allowed:
                    with self._lock:
                        self.rejected_count += 1
                else:
                    with self._lock:
                        self.tokens = float(res[1])
                return allowed
            except Exception as exc:
                logger.warning(f"Redis 令牌桶异常，自动退回本地限流: {exc}")

        with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(float(self.burst), self.tokens + elapsed * self.rate)
            self.last_refill = now
            if self.tokens >= cost:
                self.tokens -= cost
                return True
            self.rejected_count += 1
            return False

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "mode": "Redis-Lua-Distributed" if self._lua is not None else "Local-InMemory",
                "rate_qps": self.rate,
                "burst": self.burst,
                "available_tokens": round(self.tokens, 2),
                "rejected_count": self.rejected_count,
            }
