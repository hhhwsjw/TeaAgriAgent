"""
第 2 层 · A2A 垂直专员公共基类（v3 全面接入双网关）
统一封装：
  1. 大模型推理统一走 AI Gateway (:8009/v1)，自动获得令牌桶限流、L1+L2 Redis 缓存、熔断降级与 Token 审计；
  2. 工具加载与调用统一走 MCP Gateway (:8010/agents/{agent_id})，严格受 RBAC 白名单与工具级熔断管控；
  3. 完整支持 A2A 三态状态机（COMPLETED / INPUT_REQUIRED / FAILED）与动态北京时间注入。
"""

from datetime import datetime
import pytz
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from python_a2a import (
    A2AServer,
    AgentCard,
    TaskState,
    TaskStatus,
    to_langchain_tool,
)

from config import Config
from create_logger import get_logger


class BaseCommerceA2AServer(A2AServer):
    """茶源智播所有 A2A 垂直专员的统一基类。"""

    def __init__(
        self,
        agent_card: AgentCard,
        mcp_gateway_scope_url: str,
        system_prompt: str,
        logger_name: str,
        empty_prompt_hint: str = "请补充您要咨询的茶叶品类或具体需求。",
    ):
        super().__init__(agent_card=agent_card)
        self.conf = Config()
        self.logger = get_logger(logger_name)
        self.mcp_url = mcp_gateway_scope_url
        self.system_prompt = system_prompt
        self.empty_prompt_hint = empty_prompt_hint

        # 所有专员 LLM 统一经过 AI Gateway (:8009)
        self.llm = ChatOpenAI(
            model=self.conf.model_name,
            api_key=self.conf.api_key or "gateway-managed",
            base_url=self.conf.ai_gateway_openai_base,
            temperature=self.conf.temperature,
            default_headers={"X-Caller-Agent": agent_card.name},
        )
        self.executor = self._build_executor()

    def _build_executor(self) -> AgentExecutor:
        # 通过 MCP Gateway RBAC 作用域加载当前专员被授权的工具清单
        tools = to_langchain_tool(self.mcp_url)
        tools = tools if isinstance(tools, list) else [tools]
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", self.system_prompt),
                ("human", "{input}"),
                ("placeholder", "{agent_scratchpad}"),
            ]
        )
        agent = create_tool_calling_agent(self.llm, tools, prompt)
        return AgentExecutor(agent=agent, tools=tools, verbose=False, max_iterations=5)

    def handle_task(self, task):
        content = (task.message or {}).get("content", {})
        user_query = content.get("text", "") if isinstance(content, dict) else ""
        self.logger.info(f"收到 A2A 任务: {user_query}")

        if not user_query.strip():
            task.status = TaskStatus(
                state=TaskState.INPUT_REQUIRED,
                message={"role": "agent", "content": {"text": self.empty_prompt_hint}},
            )
            return task

        try:
            current_date = datetime.now(pytz.timezone(self.conf.timezone)).strftime("%Y-%m-%d")
            response = self.executor.invoke({"input": user_query, "current_date": current_date})
            output_text = (response.get("output") or "").strip()

            if output_text.startswith("NEED_INPUT:"):
                follow_up = output_text.replace("NEED_INPUT:", "", 1).strip()
                self.logger.info(f"信息缺失 -> 返回 INPUT_REQUIRED: {follow_up}")
                task.status = TaskStatus(
                    state=TaskState.INPUT_REQUIRED,
                    message={"role": "agent", "content": {"text": follow_up}},
                )
                return task

            self.logger.info(f"任务执行成功 -> COMPLETED (长度 {len(output_text)})")
            task.artifacts = [{"parts": [{"type": "text", "text": output_text}]}]
            task.status = TaskStatus(state=TaskState.COMPLETED)
            return task

        except Exception as exc:
            self.logger.exception(f"任务执行异常 -> 返回 FAILED: {exc}")
            task.status = TaskStatus(
                state=TaskState.FAILED,
                message={"role": "agent", "content": {"text": f"专员服务执行异常：{exc}"}},
            )
            return task
