"""
多轮对话短期记忆管理模块
支持按 session_id 隔离会话上下文，供主代理做指代消解与查询改写。
"""

from typing import Dict, List


class ConversationMemory:
    """单会话短期对话记忆。"""

    def __init__(self, max_messages: int = 12):
        self.max_messages = max_messages
        self.messages: List[Dict[str, str]] = []

    def add(self, role: str, content: str) -> None:
        self.messages.append({"role": role, "content": content})
        if len(self.messages) > self.max_messages:
            self.messages = self.messages[-self.max_messages :]

    def format_history(self) -> str:
        if not self.messages:
            return "（暂无历史对话）"
        lines = []
        for msg in self.messages:
            who = "茶农/用户" if msg["role"] == "user" else "茶农智脑"
            # 截断过长历史回复以节省 Token 并保持聚焦
            snippet = msg["content"][:220] + ("..." if len(msg["content"]) > 220 else "")
            lines.append(f"{who}：{snippet}")
        return "\n".join(lines)

    def clear(self) -> None:
        self.messages.clear()
