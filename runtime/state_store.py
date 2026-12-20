"""
有状态持久化存储（runtime/state_store.py）
核心职责（彻底解决内存字典重启即丢的问题）：
  1. 会话历史持久化（runtime_sessions）：按 session_id 写入 MySQL 8；
  2. 任务 Checkpoint 断点续跑（runtime_checkpoints）：
       - 当 A2A 专员返回 INPUT_REQUIRED 时，持久化挂起状态（PAUSED_INPUT_REQUIRED）；
       - 用户下一轮补充信息时（即使服务重启后），Runtime 自动恢复挂起上下文继续执行并闭环；
  3. Harness 轨迹落盘（runtime_trajectories）：全量记录 trace_id、规划、子代理明细、耗时与安全告警，支持离线回放。
"""

import json
from typing import Any, Dict, List, Optional

from storage.db import UnifiedDB


class RuntimeStateStore:
    def __init__(self, db: Optional[UnifiedDB] = None):
        self.db = db or UnifiedDB()

    # ---------- 1. 会话记忆持久化 ----------
    def append_message(self, session_id: str, role: str, content: str) -> None:
        self.db.execute(
            "INSERT INTO runtime_sessions (session_id, role, content) VALUES (%s, %s, %s)",
            (session_id, role, content),
        )

    def get_history(self, session_id: str, limit: int = 10) -> List[Dict[str, str]]:
        rows = self.db.fetchall(
            """
            SELECT role, content FROM runtime_sessions
            WHERE session_id = %s
            ORDER BY id DESC LIMIT %s
            """,
            (session_id, limit),
        )
        rows.reverse()
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    def format_history(self, session_id: str, limit: int = 8) -> str:
        msgs = self.get_history(session_id, limit=limit)
        if not msgs:
            return "（暂无历史对话）"
        lines = []
        for m in msgs:
            label = "用户" if m["role"] == "user" else "助手"
            lines.append(f"{label}：{m['content'][:240]}")
        return "\n".join(lines)

    def clear_session(self, session_id: str) -> None:
        self.db.execute("DELETE FROM runtime_sessions WHERE session_id = %s", (session_id,))
        self.db.execute(
            "UPDATE runtime_checkpoints SET state = 'CANCELLED' WHERE session_id = %s AND state = 'PAUSED_INPUT_REQUIRED'",
            (session_id,),
        )

    # ---------- 2. Checkpoint 断点续跑 ----------
    def save_checkpoint(
        self,
        task_id: str,
        session_id: str,
        scene_mode: str,
        state: str,
        original_query: str,
        pending_intent: str = "",
        pending_prompt: str = "",
        plan_obj: Any = None,
    ) -> None:
        plan_json = json.dumps(plan_obj or [], ensure_ascii=False)
        if self.db.backend == "mysql":
            self.db.execute(
                """
                INSERT INTO runtime_checkpoints
                    (task_id, session_id, scene_mode, state, original_query, pending_intent, pending_prompt, plan_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    state=VALUES(state), pending_intent=VALUES(pending_intent),
                    pending_prompt=VALUES(pending_prompt), plan_json=VALUES(plan_json)
                """,
                (task_id, session_id, scene_mode, state, original_query, pending_intent, pending_prompt, plan_json),
            )
        else:
            self.db.execute(
                """
                INSERT INTO runtime_checkpoints
                    (task_id, session_id, scene_mode, state, original_query, pending_intent, pending_prompt, plan_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT(task_id) DO UPDATE SET
                    state=excluded.state, pending_intent=excluded.pending_intent,
                    pending_prompt=excluded.pending_prompt, plan_json=excluded.plan_json
                """,
                (task_id, session_id, scene_mode, state, original_query, pending_intent, pending_prompt, plan_json),
            )

    def get_pending_checkpoint(self, session_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.fetchone(
            """
            SELECT task_id, session_id, scene_mode, state, original_query,
                   pending_intent, pending_prompt, plan_json
            FROM runtime_checkpoints
            WHERE session_id = %s AND state = 'PAUSED_INPUT_REQUIRED'
            ORDER BY updated_at DESC LIMIT 1
            """,
            (session_id,),
        )
        return row

    def resolve_checkpoint(self, task_id: str, final_state: str = "COMPLETED") -> None:
        self.db.execute(
            "UPDATE runtime_checkpoints SET state = %s WHERE task_id = %s",
            (final_state, task_id),
        )

    # ---------- 3. Harness 执行轨迹落盘 ----------
    def save_trajectory(
        self,
        trace_id: str,
        session_id: str,
        scene_mode: str,
        user_query: str,
        plan_summary: str,
        total_ms: int,
        alerts: List[Dict[str, Any]],
        agents: List[Dict[str, Any]],
        final_reply: str,
    ) -> None:
        self.db.execute(
            """
            INSERT INTO runtime_trajectories
                (trace_id, session_id, scene_mode, user_query, plan_summary, total_ms, alerts_json, agents_json, final_reply)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                trace_id,
                session_id,
                scene_mode,
                user_query,
                plan_summary[:240],
                total_ms,
                json.dumps(alerts, ensure_ascii=False),
                json.dumps(agents, ensure_ascii=False),
                final_reply,
            ),
        )

    def list_trajectories(self, limit: int = 15) -> List[Dict[str, Any]]:
        sql = (
            """
            SELECT id, CAST(created_at AS CHAR) AS created_at, trace_id, session_id, scene_mode,
                   user_query, plan_summary, total_ms, alerts_json
            FROM runtime_trajectories ORDER BY id DESC LIMIT %s
            """
            if self.db.backend == "mysql"
            else """
            SELECT id, created_at, trace_id, session_id, scene_mode,
                   user_query, plan_summary, total_ms, alerts_json
            FROM runtime_trajectories ORDER BY id DESC LIMIT %s
            """
        )
        rows = self.db.fetchall(sql, (limit,))
        for r in rows:
            try:
                r["alerts"] = json.loads(r.pop("alerts_json") or "[]")
            except Exception:
                r["alerts"] = []
        return rows
