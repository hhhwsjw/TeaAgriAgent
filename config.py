"""
茶农智脑 (TeaAgriAgent) —— 全局配置中心
支持高低配模型分层（FAST_MODEL / LLM_MODEL）、Embedding 向量配置、视觉多模态模型配置、
3 组 MCP/A2A 微服务端口与农业气象兜底配置。
"""

import os
from dotenv import load_dotenv

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(PROJECT_ROOT, ".env"))


class Config:
    def __init__(self):
        # 1. 大模型配置（支持模型分层：快模型做规划路由，强模型做深度综合）
        self.api_key = os.getenv("OPENAI_API_KEY", "")
        self.base_url = os.getenv(
            "OPENAI_BASE_URL",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
        )
        self.model_name = os.getenv("LLM_MODEL", "qwen-plus")
        self.fast_model_name = os.getenv("FAST_MODEL", self.model_name)
        self.embedding_model = os.getenv("EMBEDDING_MODEL", "text-embedding-v3")
        self.vision_model = os.getenv("VISION_MODEL", "qwen-vl-plus")
        self.temperature = 0.1

        # 2. 目录与数据路径
        self.log_dir = os.path.join(PROJECT_ROOT, "logs")
        self.log_file = os.path.join(self.log_dir, "app.log")
        self.data_dir = os.path.join(PROJECT_ROOT, "data")
        self.knowledge_file = os.path.join(self.data_dir, "tea_knowledge.json")
        self.pesticide_db = os.path.join(self.data_dir, "tea_pesticides.db")

        # 3. Web 前端与主 API 服务端口
        self.api_host = "127.0.0.1"
        self.api_port = 8000

        # 4. 第 3 层：MCP 工具服务地址（3 个专业工具箱）
        self.mcp_weather_port = 8002
        self.mcp_pest_rag_port = 8003
        self.mcp_compliance_port = 8004

        self.mcp_weather_url = f"http://127.0.0.1:{self.mcp_weather_port}"
        self.mcp_pest_rag_url = f"http://127.0.0.1:{self.mcp_pest_rag_port}"
        self.mcp_compliance_url = f"http://127.0.0.1:{self.mcp_compliance_port}"

        # 5. 第 2 层：A2A 子代理服务地址（3 位农业垂直专员）
        self.a2a_weather_port = 5005
        self.a2a_pest_rag_port = 5006
        self.a2a_compliance_port = 5007

        self.a2a_weather_url = f"http://127.0.0.1:{self.a2a_weather_port}"
        self.a2a_pest_rag_url = f"http://127.0.0.1:{self.a2a_pest_rag_port}"
        self.a2a_compliance_url = f"http://127.0.0.1:{self.a2a_compliance_port}"

        # 6. 意图 -> A2A 专员路由映射表
        self.intent_routes = {
            "weather": "WeatherAgriAssistant",
            "pest_diagnosis": "PestRAGAssistant",
            "compliance": "ComplianceAssistant",
        }

        # 专员元数据（供前端追踪面板与健康检查展示）
        self.agent_registry = {
            "WeatherAgriAssistant": {
                "display_name": "农事气象窗口专员",
                "port": self.a2a_weather_port,
                "mcp_port": self.mcp_weather_port,
                "url": self.a2a_weather_url,
                "role": "实时气象查询 + 喷药作业适宜性规则判定",
            },
            "PestRAGAssistant": {
                "display_name": "茶树植保 RAG 专员",
                "port": self.a2a_pest_rag_port,
                "mcp_port": self.mcp_pest_rag_port,
                "url": self.a2a_pest_rag_url,
                "role": "双路混合 RAG（向量+BM25+RRF）茶树病虫害诊断",
            },
            "ComplianceAssistant": {
                "display_name": "用药合规与安全期专员",
                "port": self.a2a_compliance_port,
                "mcp_port": self.mcp_compliance_port,
                "url": self.a2a_compliance_url,
                "role": "国家茶园禁用农药红线拦截 + 安全间隔期精确计算",
            },
        }

        # 7. 和风天气 API 配置 + 福建茶区兜底气象字典
        self.weather_api_key = os.getenv("QWEATHER_API_KEY", "")
        self.weather_api_host = os.getenv("QWEATHER_API_HOST", "")
        self.weather_base_url = (
            f"https://{self.weather_api_host}/v7/weather/30d"
            if self.weather_api_host
            else ""
        )
        self.timezone = "Asia/Shanghai"
        self.weather_fallback = {
            "安溪": {"textDay": "多云", "tempMin": "13", "tempMax": "22", "windDirDay": "东南风", "windScaleDay": "1-3", "humidity": "72", "precip": "0.0"},
            "武夷山": {"textDay": "小雨", "tempMin": "10", "tempMax": "17", "windDirDay": "东北风", "windScaleDay": "3-4", "humidity": "88", "precip": "4.2"},
            "福鼎": {"textDay": "阴", "tempMin": "12", "tempMax": "19", "windDirDay": "东风", "windScaleDay": "2-3", "humidity": "78", "precip": "0.2"},
            "福州": {"textDay": "多云", "tempMin": "14", "tempMax": "23", "windDirDay": "东南风", "windScaleDay": "2-3", "humidity": "70", "precip": "0.0"},
        }
