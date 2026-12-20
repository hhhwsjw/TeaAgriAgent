"""
统一持久层封装（storage/db.py）
设计目标：
  1. 优先连接标准 MySQL 8.x（pymysql，自动创建数据库 tea_commerce_agent 与全部 8 张核心业务/治理/运行时表）；
  2. 若本机未启动 MySQL 服务或未配置密码，自动平滑降级为内置本地 SQLite（WAL 模式），
     确保开源克隆与 CI 环境零依赖可跑通，并在 /api/health 中如实汇报当前存储引擎（mysql / sqlite_fallback）；
  3. 统一使用 %s 占位符参数化查询，彻底防 SQL 注入。
"""

import os
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

import pymysql
from pymysql.cursors import DictCursor

from config import Config
from create_logger import get_logger

logger = get_logger("StorageDB")


MYSQL_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS products (
        id INT AUTO_INCREMENT PRIMARY KEY,
        sku_code VARCHAR(64) NOT NULL UNIQUE,
        name VARCHAR(128) NOT NULL,
        aliases VARCHAR(255) NOT NULL,
        origin VARCHAR(64) NOT NULL,
        category VARCHAR(64) NOT NULL,
        spec VARCHAR(64) NOT NULL,
        unit_price DECIMAL(10,2) NOT NULL,
        live_price DECIMAL(10,2) NOT NULL,
        stock INT NOT NULL,
        gift_box TINYINT(1) NOT NULL DEFAULT 0,
        link_no VARCHAR(32) NOT NULL,
        INDEX idx_category (category)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS coupons (
        id INT AUTO_INCREMENT PRIMARY KEY,
        coupon_code VARCHAR(64) NOT NULL UNIQUE,
        title VARCHAR(128) NOT NULL,
        min_spend DECIMAL(10,2) NOT NULL,
        discount_amount DECIMAL(10,2) NOT NULL,
        channel VARCHAR(32) NOT NULL,
        note VARCHAR(255) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ad_redlines (
        id INT AUTO_INCREMENT PRIMARY KEY,
        keyword VARCHAR(64) NOT NULL UNIQUE,
        category VARCHAR(64) NOT NULL,
        severity VARCHAR(32) NOT NULL,
        law_basis VARCHAR(255) NOT NULL,
        safe_rewrite VARCHAR(255) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_gateway_logs (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        trace_id VARCHAR(64) NOT NULL,
        caller VARCHAR(64) NOT NULL,
        requested_model VARCHAR(64) NOT NULL,
        actual_model VARCHAR(64) NOT NULL,
        stream TINYINT(1) NOT NULL,
        cache_hit TINYINT(1) NOT NULL,
        fallback_used TINYINT(1) NOT NULL,
        status_code INT NOT NULL,
        latency_ms INT NOT NULL,
        prompt_tokens INT NOT NULL,
        completion_tokens INT NOT NULL,
        est_cost_cny DECIMAL(10,6) NOT NULL,
        error_msg VARCHAR(512) DEFAULT '',
        INDEX idx_ai_trace (trace_id),
        INDEX idx_ai_created (created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS mcp_audit_logs (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        trace_id VARCHAR(64) NOT NULL,
        agent_id VARCHAR(64) NOT NULL,
        tool_name VARCHAR(64) NOT NULL,
        backend VARCHAR(64) NOT NULL,
        decision VARCHAR(32) NOT NULL,
        status_code INT NOT NULL,
        latency_ms INT NOT NULL,
        args_preview VARCHAR(512) DEFAULT '',
        INDEX idx_mcp_agent (agent_id),
        INDEX idx_mcp_decision (decision)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_sessions (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        session_id VARCHAR(64) NOT NULL,
        role VARCHAR(16) NOT NULL,
        content TEXT NOT NULL,
        INDEX idx_sess_id (session_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_checkpoints (
        task_id VARCHAR(64) PRIMARY KEY,
        session_id VARCHAR(64) NOT NULL,
        scene_mode VARCHAR(32) NOT NULL,
        state VARCHAR(32) NOT NULL,
        original_query TEXT NOT NULL,
        pending_intent VARCHAR(64) DEFAULT '',
        pending_prompt TEXT,
        plan_json LONGTEXT,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        INDEX idx_cp_session (session_id, state)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_trajectories (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        trace_id VARCHAR(64) NOT NULL,
        session_id VARCHAR(64) NOT NULL,
        scene_mode VARCHAR(32) NOT NULL,
        user_query TEXT NOT NULL,
        plan_summary VARCHAR(255) NOT NULL,
        total_ms INT NOT NULL,
        alerts_json TEXT,
        agents_json LONGTEXT,
        final_reply LONGTEXT,
        INDEX idx_traj_trace (trace_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
]

SQLITE_DDL_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sku_code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        aliases TEXT NOT NULL,
        origin TEXT NOT NULL,
        category TEXT NOT NULL,
        spec TEXT NOT NULL,
        unit_price REAL NOT NULL,
        live_price REAL NOT NULL,
        stock INTEGER NOT NULL,
        gift_box INTEGER NOT NULL DEFAULT 0,
        link_no TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        coupon_code TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL,
        min_spend REAL NOT NULL,
        discount_amount REAL NOT NULL,
        channel TEXT NOT NULL,
        note TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ad_redlines (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        keyword TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL,
        severity TEXT NOT NULL,
        law_basis TEXT NOT NULL,
        safe_rewrite TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_gateway_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT (datetime('now', '+8 hours')),
        trace_id TEXT NOT NULL,
        caller TEXT NOT NULL,
        requested_model TEXT NOT NULL,
        actual_model TEXT NOT NULL,
        stream INTEGER NOT NULL,
        cache_hit INTEGER NOT NULL,
        fallback_used INTEGER NOT NULL,
        status_code INTEGER NOT NULL,
        latency_ms INTEGER NOT NULL,
        prompt_tokens INTEGER NOT NULL,
        completion_tokens INTEGER NOT NULL,
        est_cost_cny REAL NOT NULL,
        error_msg TEXT DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS mcp_audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT (datetime('now', '+8 hours')),
        trace_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        tool_name TEXT NOT NULL,
        backend TEXT NOT NULL,
        decision TEXT NOT NULL,
        status_code INTEGER NOT NULL,
        latency_ms INTEGER NOT NULL,
        args_preview TEXT DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT (datetime('now', '+8 hours')),
        session_id TEXT NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_checkpoints (
        task_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        scene_mode TEXT NOT NULL,
        state TEXT NOT NULL,
        original_query TEXT NOT NULL,
        pending_intent TEXT DEFAULT '',
        pending_prompt TEXT,
        plan_json TEXT,
        updated_at TEXT DEFAULT (datetime('now', '+8 hours'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runtime_trajectories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT DEFAULT (datetime('now', '+8 hours')),
        trace_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        scene_mode TEXT NOT NULL,
        user_query TEXT NOT NULL,
        plan_summary TEXT NOT NULL,
        total_ms INTEGER NOT NULL,
        alerts_json TEXT,
        agents_json TEXT,
        final_reply TEXT
    )
    """,
]


class UnifiedDB:
    """MySQL 8 主库（自动建库建表）+ 未启动时零故障本地 SQLite 兜底。"""

    def __init__(self, conf: Optional[Config] = None):
        self.conf = conf or Config()
        self.backend = "sqlite_fallback"
        self.mysql_error = ""
        self._detect_and_init()

    def _detect_and_init(self) -> None:
        try:
            # 1. 连接 MySQL 8 实例并自动创建业务库
            bootstrap = pymysql.connect(
                host=self.conf.mysql_host,
                port=self.conf.mysql_port,
                user=self.conf.mysql_user,
                password=self.conf.mysql_password,
                charset="utf8mb4",
                connect_timeout=2,
                autocommit=True,
            )
            with bootstrap.cursor() as cur:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{self.conf.mysql_database}` "
                    "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            bootstrap.close()

            # 2. 初始化全部 8 张核心表
            conn = self._connect_mysql()
            with conn.cursor() as cur:
                for ddl in MYSQL_DDL_STATEMENTS:
                    cur.execute(ddl)
            conn.commit()
            conn.close()
            self.backend = "mysql"
            logger.info(
                f"持久化存储已连接 MySQL 8 -> {self.conf.mysql_host}:{self.conf.mysql_port}/{self.conf.mysql_database}"
            )
            return
        except Exception as exc:
            self.mysql_error = str(exc)
            logger.warning(f"MySQL 8 暂未连接（{exc}），自动降级至本地嵌入库以保证服务可用")

        # 本地降级初始化（带重试防多进程冷启动锁竞争）
        os.makedirs(os.path.dirname(self.conf.fallback_sqlite_db), exist_ok=True)
        for attempt in range(5):
            try:
                conn = self._connect_sqlite()
                for ddl in SQLITE_DDL_STATEMENTS:
                    conn.execute(ddl)
                conn.commit()
                conn.close()
                break
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc).lower() and attempt < 4:
                    import time
                    time.sleep(0.25 * (attempt + 1))
                else:
                    raise
        self.backend = "sqlite_fallback"

    def _connect_mysql(self):
        return pymysql.connect(
            host=self.conf.mysql_host,
            port=self.conf.mysql_port,
            user=self.conf.mysql_user,
            password=self.conf.mysql_password,
            database=self.conf.mysql_database,
            charset="utf8mb4",
            cursorclass=DictCursor,
            connect_timeout=3,
            read_timeout=10,
            write_timeout=10,
        )

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.conf.fallback_sqlite_db, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000;")
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
        except sqlite3.OperationalError:
            pass
        return conn

    def _adapt_sql(self, sql: str) -> str:
        if self.backend == "mysql":
            return sql
        return sql.replace("%s", "?")

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> int:
        if self.backend == "mysql":
            conn = self._connect_mysql()
            try:
                with conn.cursor() as cur:
                    affected = cur.execute(sql, params)
                conn.commit()
                return affected
            finally:
                conn.close()
        conn = self._connect_sqlite()
        try:
            cur = conn.execute(self._adapt_sql(sql), params)
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def fetchone(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[Dict[str, Any]]:
        if self.backend == "mysql":
            conn = self._connect_mysql()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    row = cur.fetchone()
                    return dict(row) if row else None
            finally:
                conn.close()
        conn = self._connect_sqlite()
        try:
            row = conn.execute(self._adapt_sql(sql), params).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def fetchall(self, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
        if self.backend == "mysql":
            conn = self._connect_mysql()
            try:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return [dict(r) for r in cur.fetchall()]
            finally:
                conn.close()
        conn = self._connect_sqlite()
        try:
            rows = conn.execute(self._adapt_sql(sql), params).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def status_info(self) -> Dict[str, Any]:
        return {
            "backend": self.backend,
            "mysql_configured": f"{self.conf.mysql_host}:{self.conf.mysql_port}/{self.conf.mysql_database}",
            "mysql_connected": self.backend == "mysql",
            "note": "" if self.backend == "mysql" else f"Fallback active ({self.mysql_error[:120]})",
        }
