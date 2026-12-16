"""
第 2 层 · A2A 垂直专员公共基类
统一封装：
  1. 从 MCP Server 加载工具（内置单工具 list 排雷逻辑）；
  2. 组装 LangChain Tool-Calling Agent 与 AgentExecutor；
  3. 动态注入当天北京时间，支持完整的 COMPLETED / INPUT_REQUIRED / FAILED 三态流转。
"""

from datetime import datetime
import pytz
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain.agents import create_tool_calling_agent, AgentExecutor
from python_a2a import (
    A2AServer,
    AgentCard,
    TaskStatus,
    TaskState,
    to_langchain_tool,
)

from config import Config
from create_logger import get_logger


class BaseAgriA2AServer(A2AServer):
    """所有智慧农业 A2A 专员的抽象基类。"""

    def __init__(
        self,
        agent_card: AgentCard,
        mcp_url: str,
        system_prompt: str,
        logger_name: str,
        empty_prompt_hint: str = "请补充您要咨询的具体农事问题。",
    ):
        super().__init__(agent_card=agent_card)
        self.conf = Config()
        self.logger = get_logger(logger_name)
        self.mcp_url = mcp_url
        self.system_prompt = system_prompt
        self.empty_prompt_hint = empty_prompt_hint

        self.llm = ChatOpenAI(
            model=self.conf.model_name,
            api_key=self.conf.api_key,
            base_url=self.conf.base_url,
            temperature=self.conf.temperature,
        )
        self.executor = self._build_executor()

    def _build_executor(self) -> AgentExecutor:
        tools = to_langchain_tool(self.mcp_url)
        # 排雷：python-a2a 单工具场景可能返回单个 Tool 而非 list
        tools = tools if isinstance(tools, list) else [tools]
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", self.system_prompt),
                ("human", "{input}"),
                ("placeholder", "{agent_scratchpad}"),
            ]
        )
        agent = create_tool_calling_agent(self.llm, tools, prompt)
        return AgentExecutor(agent=agent, tools=tools, verbose=True, max_iterations=5)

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
            response = self.executor.invoke(
                {"input": user_query, "current_date": current_date}
            )
            output_text = (response.get("output") or "").strip()

            if output_text.startswith("NEED_INPUT:"):
                follow_up = output_text.replace("NEED_INPUT:", "", 1).strip()
                self.logger.info(f"信息缺失 -> 返回 INPUT_REQUIRED: {follow_up}")
                task.status = TaskStatus(
                    state=TaskState.INPUT_REQUIRED,
                    message={"role": "agent", "content": {"text": follow_up}},
                )
                return task

            self.logger.info(f"任务执行成功 -> 返回 COMPLETED (长度 {len(output_text)})")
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
