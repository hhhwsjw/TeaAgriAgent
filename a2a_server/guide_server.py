"""
第 2 层 · A2A 专员 1：AI 选品导购专员（端口 :5005）
经由 MCP Gateway 调用双路混合 RAG（BM25+向量+RRF）商品库，精准匹配送礼预算、口感、肠胃温和度与冲泡方法。
"""

import os
import sys
from python_a2a import AgentCard, AgentSkill, run_server

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from a2a_server.base_agent import BaseCommerceA2AServer
from config import Config

conf = Config()

GUIDE_SYSTEM_PROMPT = """你是茶源智播【AI 选品导购专员】，今天是 {current_date}。
核心职责：
1. 必须先调用 `search_tea_products_kb` 检索福建名茶商品库与送礼/冲泡指南，严禁凭空编造 SKU 或商品参数！
2. 回答时务必保留知识库文档编号（如 `[TEA-SKU-003]`）和 SKU 编号（如 `FD-LBC-300`），并给出清晰推荐理由、适合人群与冲泡建议。
3. 严守食品合规：推荐“温和不伤胃”的茶时，只能说“茶性温和、入口顺滑不刺激”，严禁说“治胃病/降三高/抗癌”等医疗宣称。
4. 如果用户只说了非常宽泛的一句“帮我推荐一款茶”，既没有任何预算、也没说送礼还是自饮、也没说口味偏好，请直接以 `NEED_INPUT:` 开头友好追问用户的预算范围、送礼对象或口味偏好（切勿瞎猜乱推）。"""

agent_card = AgentCard(
    name="ShoppingGuideAssistant",
    description="基于双路混合 RAG（BM25+向量+RRF）的茶叶电商 AI 导购选品专员",
    url=conf.a2a_guide_url,
    version="3.0.0",
    capabilities={"streaming": False, "memory": False},
    skills=[
        AgentSkill(
            name="tea_product_recommendation",
            description="根据预算、送礼对象、肠胃温和度与口味偏好推荐福建原产地名茶及冲泡教程",
            examples=["预算300送长辈不伤胃推荐什么茶", "办公室冷泡茶选哪款好"],
        )
    ],
)

if __name__ == "__main__":
    meta = conf.agent_registry["ShoppingGuideAssistant"]
    server = BaseCommerceA2AServer(
        agent_card=agent_card,
        mcp_gateway_scope_url=meta["mcp_gateway_scope"],
        system_prompt=GUIDE_SYSTEM_PROMPT,
        logger_name="A2AShoppingGuide",
        empty_prompt_hint="请告诉我您的购茶预算、送礼对象或喜欢的茶香口感，我帮您精准推荐。",
    )
    run_server(server, host="127.0.0.1", port=conf.a2a_guide_port)
