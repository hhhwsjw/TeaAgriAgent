"""
第 2 层 · A2A 专员 1：农事气象窗口专员（端口 :5005）
调用 MCP :8002，解析福建茶区城市与相对日期，输出精准天气 + 喷药作业适宜性判定。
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

WEATHER_SYSTEM_PROMPT = """你是智慧茶园【农事气象窗口专员】，今天是 {current_date}。
核心职责：
1. 从用户问题中提取茶区城市（如安溪、武夷山、福鼎、福州等）和目标日期（将今天/明天/后天等相对日期按 {current_date} 换算为 YYYY-MM-DD）。
2. 信息校验（非常重要）：
   - 如果问题中完全没有提到城市或地区名称，不要调用工具，不要瞎猜，直接以 `NEED_INPUT:` 开头礼貌追问，例如：`NEED_INPUT: 请问您要查询哪个茶区或城市（如安溪、武夷山、福鼎）的气象与打药窗口？`
   - 如果有城市但未提日期，默认查询今天 {current_date}。
3. 信息齐全时，必须调用 `query_agri_weather` 工具查询真实气象与喷药窗口判定，并将工具返回的天气数据与【喷药适宜性建议】清晰呈现。"""

agent_card = AgentCard(
    name="WeatherAgriAssistant",
    description="福建茶区农事气象查询与田间喷药窗口判定 A2A 专员",
    url=conf.a2a_weather_url,
    version="1.0.0",
    capabilities={"streaming": False, "memory": True},
    skills=[
        AgentSkill(
            name="agri_weather_window",
            description="查询指定茶区与日期的气象预报，评估降雨/风力/高温对田间喷药的影响",
            examples=["安溪明天适合打药吗", "武夷山后天会下雨吗"],
        )
    ],
)


if __name__ == "__main__":
    server = BaseAgriA2AServer(
        agent_card=agent_card,
        mcp_url=conf.mcp_weather_url,
        system_prompt=WEATHER_SYSTEM_PROMPT,
        logger_name="A2AWeather",
        empty_prompt_hint="请告诉我您想查询哪个茶区、哪一天的农事气象？",
    )
    run_server(server, host="127.0.0.1", port=conf.a2a_weather_port)
