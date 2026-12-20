"""
茶源智播 (TeaCommerce-Agent v3) —— 全局配置中心
架构：
  - 入口层：FastAPI Web & SSE 服务 (:8000)
  - 基建双网关：
      * AI Gateway  (:8009) — OpenAI 兼容统一入口、模型路由/降级、令牌桶限流、熔断器、TTL 缓存、Token/成本审计
      * MCP Gateway (:8010) — 工具统一注册路由、按 Agent RBAC 鉴权、工具级熔断超时、调用审计
  - 运行时层：Stateful Async Agent Runtime (runtime/) — SQLite Checkpoint 持久化 + 原生 asyncio 并发调度
  - A2A 垂直专员 (:5005 / :5006 / :5007) — 选品导购 RAG / 库存算价 / 直播场控与广告法合规
  - MCP 确定性工具 (:8002 / :8003 / :8004) — 混合 RAG 商品库 / SQLite 库存优惠算价 / SQLite 广告法违禁红线库
"""

import os
from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))


class Config:
    def __init__(self):
        # 1. 上游大模型配置（仅由 AI Gateway 直连外部 API，各 Agent 统一经由 AI Gateway）
        self.api_key = os.getenv("OPENAI_API_KEY", "")
        self.upstream_base_url = os.getenv(
            "OPENAI_BASE_URL",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        self.model_name = os.getenv("LLM_MODEL", "qwen-plus")
        self.fast_model_name = os.getenv("FAST_MODEL", self.model_name)
        self.fallback_model_name = os.getenv("FALLBACK_MODEL", self.fast_model_name)
        self.embedding_model = os.getenv("EMBEDDING_MODEL", "text-embedding-v3")
        self.vision_model = os.getenv("VISION_MODEL", "qwen-vl-plus")
        self.temperature = 0.1

        # 2. MySQL 8 & Redis 配置 + 本地降级数据路径
        self.mysql_host = os.getenv("MYSQL_HOST", "127.0.0.1")
        self.mysql_port = int(os.getenv("MYSQL_PORT", "3306"))
        self.mysql_user = os.getenv("MYSQL_USER", "root")
        self.mysql_password = os.getenv("MYSQL_PASSWORD", "")
        self.mysql_database = os.getenv("MYSQL_DATABASE", "tea_commerce_agent")

        self.redis_host = os.getenv("REDIS_HOST", "127.0.0.1")
        self.redis_port = int(os.getenv("REDIS_PORT", "6379"))
        self.redis_db = int(os.getenv("REDIS_DB", "0"))
        self.redis_password = os.getenv("REDIS_PASSWORD", "") or None

        self.log_dir = os.path.join(PROJECT_ROOT, "logs")
        self.log_file = os.path.join(self.log_dir, "app.log")
        self.data_dir = os.path.join(PROJECT_ROOT, "data")
        self.knowledge_file = os.path.join(self.data_dir, "tea_products_kb.json")
        self.fallback_sqlite_db = os.path.join(self.data_dir, "tea_commerce_fallback.db")
        self.timezone = "Asia/Shanghai"

        # 3. Web 主控端口
        self.api_host = "127.0.0.1"
        self.api_port = 8000

        # 4. 平台基建：AI Gateway (:8009) & MCP Gateway (:8010)
        self.ai_gateway_port = 8009
        self.mcp_gateway_port = 8010
        self.ai_gateway_url = f"http://127.0.0.1:{self.ai_gateway_port}"
        self.ai_gateway_openai_base = f"{self.ai_gateway_url}/v1"
        self.mcp_gateway_url = f"http://127.0.0.1:{self.mcp_gateway_port}"

        # AI 网关治理参数（令牌桶 / 缓存 / 熔断器）
        self.ai_gw_rate_limit_qps = float(os.getenv("AI_GW_RATE_QPS", "20"))
        self.ai_gw_rate_burst = int(os.getenv("AI_GW_RATE_BURST", "40"))
        self.ai_gw_cache_ttl_sec = int(os.getenv("AI_GW_CACHE_TTL", "180"))
        self.ai_gw_cb_fail_threshold = int(os.getenv("AI_GW_CB_FAILURES", "3"))
        self.ai_gw_cb_recovery_sec = int(os.getenv("AI_GW_CB_RECOVERY", "20"))

        # 5. 第 3 层：上游 MCP 工具服务（仅注册到 MCP Gateway，不建议 Agent 直连）
        self.mcp_product_rag_port = 8002
        self.mcp_pricing_port = 8003
        self.mcp_ad_compliance_port = 8004

        self.mcp_backends = {
            "product_rag": {
                "name": "商品与选茶混合RAG工具箱",
                "port": self.mcp_product_rag_port,
                "url": f"http://127.0.0.1:{self.mcp_product_rag_port}",
                "tools": ["search_tea_products_kb"],
            },
            "pricing": {
                "name": "实时库存与满减算价工具箱",
                "port": self.mcp_pricing_port,
                "url": f"http://127.0.0.1:{self.mcp_pricing_port}",
                "tools": ["query_sku_stock_and_price", "calculate_order_quote"],
            },
            "ad_compliance": {
                "name": "直播广告法合规与话术工具箱",
                "port": self.mcp_ad_compliance_port,
                "url": f"http://127.0.0.1:{self.mcp_ad_compliance_port}",
                "tools": ["check_ad_compliance", "generate_live_script_card"],
            },
        }

        # MCP 网关 RBAC 权限策略：每个 A2A 专员只允许访问其白名单内的工具，严禁越权
        self.mcp_rbac_policies = {
            "ShoppingGuideAssistant": ["search_tea_products_kb"],
            "PricingInventoryAssistant": ["query_sku_stock_and_price", "calculate_order_quote"],
            "LiveComplianceAssistant": ["check_ad_compliance", "generate_live_script_card"],
            "EvalHarnessAdmin": [
                "search_tea_products_kb",
                "query_sku_stock_and_price",
                "calculate_order_quote",
                "check_ad_compliance",
                "generate_live_script_card",
            ],
        }

        # 6. 第 2 层：A2A 垂直专员服务地址
        self.a2a_guide_port = 5005
        self.a2a_pricing_port = 5006
        self.a2a_live_compliance_port = 5007

        self.a2a_guide_url = f"http://127.0.0.1:{self.a2a_guide_port}"
        self.a2a_pricing_url = f"http://127.0.0.1:{self.a2a_pricing_port}"
        self.a2a_live_compliance_url = f"http://127.0.0.1:{self.a2a_live_compliance_port}"

        # 意图 -> A2A 专员路由映射
        self.intent_routes = {
            "shopping_guide": "ShoppingGuideAssistant",
            "pricing_stock": "PricingInventoryAssistant",
            "live_compliance": "LiveComplianceAssistant",
        }

        self.agent_registry = {
            "ShoppingGuideAssistant": {
                "display_name": "AI 选品导购专员",
                "port": self.a2a_guide_port,
                "mcp_port": self.mcp_product_rag_port,
                "url": self.a2a_guide_url,
                "mcp_gateway_scope": f"{self.mcp_gateway_url}/agents/ShoppingGuideAssistant",
                "role": "双路混合 RAG（BM25+向量+RRF）精准选品、送礼搭配与冲泡推荐",
            },
            "PricingInventoryAssistant": {
                "display_name": "库存与满减算价专员",
                "port": self.a2a_pricing_port,
                "mcp_port": self.mcp_pricing_port,
                "url": self.a2a_pricing_url,
                "mcp_gateway_scope": f"{self.mcp_gateway_url}/agents/PricingInventoryAssistant",
                "role": "SQLite 实时库存核验、直播间满减券与多件阶梯价确定性计算",
            },
            "LiveComplianceAssistant": {
                "display_name": "直播场控与广告法合规专员",
                "port": self.a2a_live_compliance_port,
                "mcp_port": self.mcp_ad_compliance_port,
                "url": self.a2a_live_compliance_url,
                "mcp_gateway_scope": f"{self.mcp_gateway_url}/agents/LiveComplianceAssistant",
                "role": "广告法极限词/医疗宣称硬拦截 + 直播间高转化合规带货话术卡片",
            },
        }
