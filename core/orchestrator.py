"""
第 1 层 · 主代理并发编排核心 (TeaAgriOrchestrator v2)
升级亮点：
  1. Model Routing：快模型做意图 Planning 与直答，强模型做多代理深度综合；
  2. 精准红线护栏：只认结构化来源与状态码（消除普通科普导致的 REDLINE_BLOCKED 误报！）；
  3. 真正 SSE 流式推送（stream_query）：Planning → 逐个 A2A 专员实时点亮 → 打字机逐字流式合成；
  4. 多模态视觉融合：无缝接入茶树病叶影像感知结果进入三代理协同决策。
"""

import asyncio
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, Any, Generator, List, Tuple
import pytz
from langchain_openai import ChatOpenAI
from python_a2a import AgentNetwork, A2AClient, TextContent, Message, MessageRole, Task

from config import Config
from create_logger import get_logger
from core.memory import ConversationMemory
from core.prompts import OrchestratorPrompts
from core.vision import analyze_tea_leaf_image

logger = get_logger("Orchestrator")


class TeaAgriOrchestrator:
    """智慧茶园 Multi-Agent 总控编排器（支持同步 JSON 与 SSE 实时流式两种模式）。"""

    def __init__(self):
        self.conf = Config()
        self.llm = ChatOpenAI(
            model=self.conf.model_name,
            api_key=self.conf.api_key,
            base_url=self.conf.base_url,
            temperature=self.conf.temperature,
        )
        self.fast_llm = ChatOpenAI(
            model=self.conf.fast_model_name,
            api_key=self.conf.api_key,
            base_url=self.conf.base_url,
            temperature=self.conf.temperature,
        )
        self.sessions: Dict[str, ConversationMemory] = {}

        self.agent_network = AgentNetwork(name="茶农智脑多智能体协同网络")
        for agent_name, meta in self.conf.agent_registry.items():
            self.agent_network.add(agent_name, A2AClient(meta["url"], timeout=120))

    def get_memory(self, session_id: str) -> ConversationMemory:
        if session_id not in self.sessions:
            self.sessions[session_id] = ConversationMemory(max_messages=12)
        return self.sessions[session_id]

    def clear_memory(self, session_id: str) -> None:
        if session_id in self.sessions:
            self.sessions[session_id].clear()

    def _current_date(self) -> str:
        return datetime.now(pytz.timezone(self.conf.timezone)).strftime("%Y-%m-%d")

    def _plan_tasks(self, effective_query: str, memory: ConversationMemory) -> Tuple[str, List[Dict[str, str]]]:
        """使用快模型执行多意图 Planning 与多轮查询改写。"""
        chain = OrchestratorPrompts.planning_prompt() | self.fast_llm
        raw = chain.invoke(
            {
                "current_date": self._current_date(),
                "conversation_history": memory.format_history(),
                "query": effective_query,
            }
        ).content.strip()

        cleaned = raw.replace("```json", "").replace("```", "").strip()
        try:
            data = json.loads(cleaned)
            summary = str(data.get("plan_summary", "意图规划完成")).strip()
            tasks = data.get("tasks", [])
            valid_tasks = [
                t for t in tasks
                if isinstance(t, dict) and t.get("intent") in self.conf.intent_routes and t.get("query")
            ]
            return summary, valid_tasks
        except json.JSONDecodeError:
            logger.warning(f"Planning JSON 解析失败，启用兜底关键词拆解: {raw}")
            fallback_tasks = []
            if any(k in effective_query for k in ["天气", "下雨", "打药", "喷药", "气温", "风"]):
                fallback_tasks.append({"intent": "weather", "query": effective_query})
            if any(k in effective_query for k in ["红蜘蛛", "叶蝉", "尺蠖", "毛虫", "蚜虫", "象甲", "病", "虫", "斑", "焦边", "春茶", "影像"]):
                fallback_tasks.append({"intent": "pest_diagnosis", "query": effective_query})
            if any(k in effective_query for k in ["酯", "碱", "乐果", "草甘膦", "杀螨醇", "间隔期", "采茶", "禁用", "合规", "药"]):
                fallback_tasks.append({"intent": "compliance", "query": effective_query})
            return "关键词兜底任务拆解", fallback_tasks

    def _call_single_agent(self, intent: str, sub_query: str) -> Dict[str, Any]:
        """调用单个 A2A 专员并返回标准追踪对象。"""
        agent_name = self.conf.intent_routes[intent]
        meta = self.conf.agent_registry[agent_name]
        t0 = time.perf_counter()

        try:
            agent = self.agent_network.get_agent(agent_name)
            msg = Message(content=TextContent(text=sub_query), role=MessageRole.USER)
            task = Task(id=f"task-{uuid.uuid4()}", message=msg.to_dict())
            result_task = asyncio.run(agent.send_task_async(task))

            state = str(getattr(result_task.status.state, "value", result_task.status.state)).lower()
            if state == "completed" and result_task.artifacts:
                output = result_task.artifacts[0]["parts"][0]["text"]
            else:
                status_msg = result_task.status.message
                if isinstance(status_msg, dict):
                    output = status_msg.get("content", {}).get("text", str(status_msg))
                else:
                    output = str(status_msg or "专员未返回内容")
        except Exception as exc:
            logger.exception(f"调用 A2A 专员 {agent_name} 失败: {exc}")
            state = "failed"
            output = f"专员服务连接或执行失败：{exc}"

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "intent": intent,
            "agent_name": agent_name,
            "display_name": meta["display_name"],
            "port": meta["port"],
            "mcp_port": meta["mcp_port"],
            "sub_query": sub_query,
            "state": state,
            "latency_ms": latency_ms,
            "output": output,
        }

    @staticmethod
    def _extract_safety_alerts(agent_traces: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        """
        精准安全护栏提取（v2 修复误报）：
          - 仅校验来源专员 + 精确机器状态码，彻底避免普通科普文本触发误报！
        """
        alerts = []
        seen = set()
        for item in agent_traces:
            agent_name = item.get("agent_name", "")
            out = item.get("output", "")

            if agent_name == "ComplianceAssistant" and "[REDLINE_BLOCKED]" in out and "REDLINE_BLOCKED" not in seen:
                seen.add("REDLINE_BLOCKED")
                alerts.append({
                    "level": "danger",
                    "code": "REDLINE_BLOCKED",
                    "title": "触碰国家茶园禁用农药红线（已硬拦截）",
                    "source": item["display_name"],
                })
            if agent_name == "ComplianceAssistant" and "[PHI_VIOLATION]" in out and "PHI_VIOLATION" not in seen:
                seen.add("PHI_VIOLATION")
                alerts.append({
                    "level": "warning",
                    "code": "PHI_VIOLATION",
                    "title": "安全间隔期(PHI)不足，存在农残超标风险",
                    "source": item["display_name"],
                })
            if agent_name == "WeatherAgriAssistant" and "不宜喷药" in out and "SPRAY_WINDOW_BLOCKED" not in seen:
                seen.add("SPRAY_WINDOW_BLOCKED")
                alerts.append({
                    "level": "warning",
                    "code": "SPRAY_WINDOW_BLOCKED",
                    "title": "气象窗口不宜施药（降雨冲刷风险）",
                    "source": item["display_name"],
                })
        return alerts

    def _build_formatted_results(self, agent_traces: List[Dict[str, Any]], vision_info: Dict[str, Any]) -> str:
        blocks = []
        if vision_info.get("used"):
            blocks.append(f"### [多模态病叶视觉初筛 | 模式:{vision_info['mode']}]\n{vision_info['summary']}")
        for tr in agent_traces:
            blocks.append(
                f"### [{tr['display_name']} | 端口:{tr['port']} | 状态:{tr['state']}]\n"
                f"子任务：{tr['sub_query']}\n"
                f"专员回报：\n{tr['output']}"
            )
        return "\n\n".join(blocks)

    def stream_query(
        self,
        user_input: str,
        session_id: str = "default",
        image_base64: str = "",
        image_filename: str = "",
    ) -> Generator[Dict[str, Any], None, None]:
        """SSE 实时事件流生成器：逐阶段推送视觉初筛 -> Planning -> 各专员实时结果 -> 打字机流式回复。"""
        start_total = time.perf_counter()
        memory = self.get_memory(session_id)
        logger.info(f"[SSE][session={session_id}] 收到提问: {user_input} | has_image={bool(image_base64)}")

        # 0. 可选多模态病叶视觉分析
        vision_info = {"used": False, "mode": "none", "summary": ""}
        effective_query = user_input
        if image_base64:
            vision_info = analyze_tea_leaf_image(image_base64, filename=image_filename, user_hint=user_input)
            yield {"event": "vision", "data": vision_info}
            effective_query = f"{user_input}\n（茶树病叶影像初筛观察：{vision_info['summary']}）"

        # 1. 多意图 Planning（秒级推出规划结果与待执行专员卡片）
        t_plan = time.perf_counter()
        plan_summary, planned_tasks = self._plan_tasks(effective_query, memory)
        plan_ms = int((time.perf_counter() - t_plan) * 1000)

        mode = "multi_agent" if len(planned_tasks) > 1 else ("single_agent" if len(planned_tasks) == 1 else "direct_chat")
        planned_meta = [
            {
                "intent": t["intent"],
                "agent_name": self.conf.intent_routes[t["intent"]],
                "display_name": self.conf.agent_registry[self.conf.intent_routes[t["intent"]]]["display_name"],
                "port": self.conf.agent_registry[self.conf.intent_routes[t["intent"]]]["port"],
                "mcp_port": self.conf.agent_registry[self.conf.intent_routes[t["intent"]]]["mcp_port"],
                "sub_query": t["query"],
            }
            for t in planned_tasks
        ]
        yield {
            "event": "plan",
            "data": {
                "plan_summary": plan_summary,
                "plan_ms": plan_ms,
                "mode": mode,
                "planned_agents": planned_meta,
            },
        }

        agent_traces: List[Dict[str, Any]] = []
        reply_chunks: List[str] = []

        if not planned_tasks:
            prompt_text = f"你是福建智慧茶园 AI 顾问【茶农智脑】，请简洁友好地回复用户：{effective_query}"
            for chunk in self.fast_llm.stream(prompt_text):
                token = getattr(chunk, "content", "") or ""
                if token:
                    reply_chunks.append(token)
                    yield {"event": "token", "data": {"token": token}}
        else:
            # 2. 并发执行 A2A 专员，谁先完成立刻推送给前端点亮卡片！
            with ThreadPoolExecutor(max_workers=len(planned_tasks)) as pool:
                future_map = {
                    pool.submit(self._call_single_agent, t["intent"], t["query"]): idx
                    for idx, t in enumerate(planned_tasks)
                }
                ordered: List[Any] = [None] * len(planned_tasks)
                for future in as_completed(future_map):
                    idx = future_map[future]
                    res = future.result()
                    ordered[idx] = res
                    yield {"event": "agent_done", "data": res}
                agent_traces = [x for x in ordered if x is not None]

            safety_alerts = self._extract_safety_alerts(agent_traces)
            if safety_alerts:
                yield {"event": "alerts", "data": {"safety_alerts": safety_alerts}}

            # 3. 合成最终回复（流式打字机推送）
            if len(agent_traces) == 1 and agent_traces[0]["state"] == "input-required":
                reply_text = agent_traces[0]["output"]
                reply_chunks.append(reply_text)
                yield {"event": "token", "data": {"token": reply_text}}
            else:
                formatted_results = self._build_formatted_results(agent_traces, vision_info)
                synth_chain = OrchestratorPrompts.synthesis_prompt() | self.llm
                for chunk in synth_chain.stream(
                    {
                        "current_date": self._current_date(),
                        "query": user_input,
                        "agent_results": formatted_results,
                    }
                ):
                    token = getattr(chunk, "content", "") or ""
                    if token:
                        reply_chunks.append(token)
                        yield {"event": "token", "data": {"token": token}}

        full_reply = "".join(reply_chunks).strip()
        total_ms = int((time.perf_counter() - start_total) * 1000)
        memory.add("user", user_input)
        memory.add("assistant", full_reply)

        yield {
            "event": "done",
            "data": {
                "reply": full_reply,
                "session_id": session_id,
                "trace": {
                    "plan_summary": plan_summary,
                    "plan_ms": plan_ms,
                    "total_ms": total_ms,
                    "mode": mode,
                    "vision": vision_info,
                    "agents": agent_traces,
                    "safety_alerts": self._extract_safety_alerts(agent_traces),
                },
            },
        }

    def handle_query(
        self,
        user_input: str,
        session_id: str = "default",
        image_base64: str = "",
        image_filename: str = "",
    ) -> Dict[str, Any]:
        """同步 JSON 接口（供自动化评测脚本与外部 REST 调用）。"""
        final_payload: Dict[str, Any] = {}
        for evt in self.stream_query(
            user_input=user_input,
            session_id=session_id,
            image_base64=image_base64,
            image_filename=image_filename,
        ):
            if evt["event"] == "done":
                final_payload = evt["data"]
        return final_payload
