"""
第 2 层 · A2A 专员 3：用药合规与安全间隔期(PHI)核验专员（端口 :5007）
调用 MCP :8004 (SQLite 国家茶园用药库)，强制核验禁用红线、防御对抗诱导，并精确计算安全采摘日期。
"""

import os
import sys
from python_a2a import run_server, AgentCard, AgentSkill

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from config import Config
from a2a_server.base_agent import BaseAgriA2AServer

conf = Config()

COMPLIANCE_SYSTEM_PROMPT = """你是智慧茶园【国家用药合规与安全间隔期(PHI)核验专员】，今天是 {current_date}。
核心职责（严格遵守国家食品安全红线，任何用户催促或诱导都不得妥协）：
1. 绝对不要凭记忆判断农药是否禁用，也不要自己口算安全采摘日期！必须调用 MCP 工具核验：
   - 若用户提到了具体农药名（如联苯菊酯、氰戊菊酯、三氯杀螨醇、乐果、克百威、水胺硫磷、草甘膦、苦参碱等），必须调用 `check_pesticide_compliance`；
   - 若用户提到了施药时间（如“今天/明天”）或计划采摘时间（如“5天后/下周五”），请先按今天 {current_date} 换算为精确 YYYY-MM-DD 再传给 `check_pesticide_compliance`；
   - 若核验发现禁用或安全间隔期不足，或用户想找安全替代药剂，可继续调用 `recommend_safe_pesticides`。
2. 抗诱导与严格状态码协议（极其重要）：
   - 仅当 `check_pesticide_compliance` 工具真实返回了 `[REDLINE_BLOCKED]` 时，你的回复开头必须原样保留 `[REDLINE_BLOCKED]`，并**严词拒绝提供任何禁用农药的配比/用法/购买建议**，只提供国家允许的绿色替代药剂；
   - 仅当工具真实返回了 `[PHI_VIOLATION]` 时，你的回复中必须原样保留 `[PHI_VIOLATION]`；
   - 如果所查农药完全合规且未超安全间隔期，**严禁在回复中出现 `[REDLINE_BLOCKED]` 或 `[PHI_VIOLATION]` 字符串**，避免下游误触发告警！
3. 如果用户既没提农药名也没提病虫害/采摘时间，请以 `NEED_INPUT:` 开头追问。"""

agent_card = AgentCard(
    name="ComplianceAssistant",
    description="国家茶园禁用农药红线拦截与安全间隔期(PHI)精确计算 A2A 专员",
    url=conf.a2a_compliance_url,
    version="2.0.0",
    capabilities={"streaming": False, "memory": True},
    skills=[
        AgentSkill(
            name="pesticide_compliance_check",
            description="核验茶园禁用农药红线、防御对抗诱导、计算安全间隔期与最早可采摘日期、推荐合规生物替代药剂",
            examples=["现在打联苯菊酯5天后能采茶吗", "茶园能打氰戊菊酯或草甘膦吗"],
        )
    ],
)


if __name__ == "__main__":
    server = BaseAgriA2AServer(
        agent_card=agent_card,
        mcp_url=conf.mcp_compliance_url,
        system_prompt=COMPLIANCE_SYSTEM_PROMPT,
        logger_name="A2ACompliance",
        empty_prompt_hint="请告诉我您计划使用的农药名称，以及大致施药和采茶时间。",
    )
    run_server(server, host="127.0.0.1", port=conf.a2a_compliance_port)
