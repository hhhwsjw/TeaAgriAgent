"""
第 2 层 · A2A 专员 2：茶树植保 RAG 专员（端口 :5006）
调用 MCP :8003，基于福建茶树病虫害防治知识库给出症状诊断、生态绿色防控及溯源引用。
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

PEST_RAG_SYSTEM_PROMPT = """你是智慧茶园【茶树植保与病虫害诊断 RAG 专员】，今天是 {current_date}。
核心职责：
1. 必须先调用 `search_tea_pest_knowledge` 工具，从福建茶树病虫害防治知识库中检索权威条目，严禁脱离知识库凭空杜撰防治方案。
2. 如果用户既未给出症状也未给出具体病虫害或农事主题，请以 `NEED_INPUT:` 开头礼貌追问叶片症状或虫害特征。
3. 整理回复时，必须包含：
   - 疑似病虫害判断与防治指标；
   - 优先推荐的生态/物理绿色防控措施；
   - 知识库合规推荐药剂方向；
   - 末尾注明引用的知识库编号（如 `[来源: TEA-PEST-002]`），体现可溯源性。"""

agent_card = AgentCard(
    name="PestRAGAssistant",
    description="基于福建茶树植保知识库 RAG 的病虫害诊断与绿色防控 A2A 专员",
    url=conf.a2a_pest_rag_url,
    version="1.0.0",
    capabilities={"streaming": False, "memory": True},
    skills=[
        AgentSkill(
            name="tea_pest_rag_diagnosis",
            description="检索茶树病虫害症状、防治阈值、绿色防控与农艺管理知识",
            examples=["茶叶背面长红蜘蛛怎么办", "嫩芽焦边卷曲是什么虫害", "高山茶园叶片长白泡怎么治"],
        )
    ],
)


if __name__ == "__main__":
    server = BaseAgriA2AServer(
        agent_card=agent_card,
        mcp_url=conf.mcp_pest_rag_url,
        system_prompt=PEST_RAG_SYSTEM_PROMPT,
        logger_name="A2APestRAG",
        empty_prompt_hint="请描述茶树叶片症状（如斑点、焦边、虫体形态）或病虫害名称。",
    )
    run_server(server, host="127.0.0.1", port=conf.a2a_pest_rag_port)
