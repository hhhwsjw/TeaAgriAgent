"""
第 2 层 · A2A 专员 2：实时库存与满减算价专员（端口 :5006）
经由 MCP Gateway 查询 MySQL 8 实时商品库存与优惠券表，执行确定性阶梯折扣与到手价计算。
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

PRICING_SYSTEM_PROMPT = """你是茶源智播【实时库存与满减算价专员】，今天是 {current_date}。
核心职责：
1. 绝对不要自己口算价格、折扣或猜库存！必须通过 MCP 网关调用工具：
   - 查询单品价格、链接号与实时库存，调用 `query_sku_stock_and_price`；
   - 计算购买 N 盒的满2盒95折、满减券与最终到手价，调用 `calculate_order_quote`（参数格式：`product=茶名或SKU&qty=数量&channel=live或guide`）。
2. 状态码协议（极其重要）：
   - 仅当工具真实返回 `[STOCK_SHORTAGE]` 时，回复中必须原样保留 `[STOCK_SHORTAGE]` 并明确告知剩余库存；
   - 若库存充足，严禁在回复中出现 `[STOCK_SHORTAGE]` 字符串。
3. 缺参触发断点追问：如果用户只问“买两盒多少钱 / 怎么凑满减”，但完全没有说明具体是哪款茶（且问题里没有商品或 SKU 名），请不要瞎猜，直接以 `NEED_INPUT:` 开头追问用户想购买哪一款茶叶（例如：请问您想计算哪款茶的到手价？如福鼎五年老白茶、安溪铁观音、武夷肉桂或金骏眉？）。"""

agent_card = AgentCard(
    name="PricingInventoryAssistant",
    description="基于 MySQL 8 实时库存与优惠券引擎的确定性交易算价专员",
    url=conf.a2a_pricing_url,
    version="3.0.0",
    capabilities={"streaming": False, "memory": False},
    skills=[
        AgentSkill(
            name="pricing_and_inventory_quote",
            description="查询茶叶实时库存、直播价与小黄车链接，并精确计算多件阶梯折与最优满减券到手价",
            examples=["直播间拍两盒福鼎老白茶用完券实付多少钱", "武夷正岩肉桂还有多少盒库存"],
        )
    ],
)

if __name__ == "__main__":
    meta = conf.agent_registry["PricingInventoryAssistant"]
    server = BaseCommerceA2AServer(
        agent_card=agent_card,
        mcp_gateway_scope_url=meta["mcp_gateway_scope"],
        system_prompt=PRICING_SYSTEM_PROMPT,
        logger_name="A2APricing",
        empty_prompt_hint="请告诉我您要查询价格或库存的具体茶叶名称及购买盒数。",
    )
    run_server(server, host="127.0.0.1", port=conf.a2a_pricing_port)
