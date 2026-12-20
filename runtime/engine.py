"""
有状态异步智能体运行时核心引擎（runtime/engine.py）
相比 v2 的四大工程升级：
  1. 全面接入 AI Gateway (:8009)：所有快/强 LLM 请求均携带 X-Trace-Id 与 X-Caller-Agent 经过网关（享 L1+L2 Redis 缓存、令牌桶限流、熔断降级与 Token 成本审计）；
  2. 原生 asyncio 并发调度：彻底弃用 ThreadPoolExecutor + asyncio.run 反模式，改用 asyncio.create_task + asyncio.as_completed 真异步并发 + 指数退避重试；
  3. MySQL 8 有状态持久化 + Checkpoint 断点续跑：对话历史与 INPUT_REQUIRED 挂起状态全部落库，服务重启后依然无缝续跑；
  4. 全链路轨迹落盘（Trajectory Logging）：每次请求完整记录至 runtime_trajectories，支撑 Eval Harness 回放与回归评测。
"""

import asyncio
import json
import time
import uuid
from datetime import datetime
from typing import Any, AsyncGenerator, Dict, List, Tuple

import pytz
from langchain_openai import ChatOpenAI
from python_a2a import A2AClient, AgentNetwork, Message, MessageRole, Task, TextContent

from config import Config
from create_logger import get_logger
from runtime.guardrails import extract_safety_alerts
from runtime.prompts import RuntimePrompts
from runtime.state_store import RuntimeStateStore

logger = get_logger("AgentRuntime")


class TeaCommerceRuntime:
    """面向茶饮电商 AI 导购与直播助播的有状态异步 Agent Runtime。"""

    def __init__(self, state_store: RuntimeStateStore | None = None):
        self.conf = Config()
        self.store = state_store or RuntimeStateStore()

        self.agent_network = AgentNetwork(name="茶源智播多智能体协同网络")
        for agent_name, meta in self.conf.agent_registry.items():
            self.agent_network.add(agent_name, A2AClient(meta["url"], timeout=60))

    def _build_llm(self, model_name: str, trace_id: str, caller: str, bypass_cache: bool = False) -> ChatOpenAI:
        headers = {
            "X-Trace-Id": trace_id,
            "X-Caller-Agent": caller,
        }
        if bypass_cache:
            headers["X-Bypass-Cache"] = "1"
        return ChatOpenAI(
            model=model_name,
            api_key=self.conf.api_key or "gateway-managed",
            base_url=self.conf.ai_gateway_openai_base,
            temperature=self.conf.temperature,
            default_headers=headers,
        )

    def _current_date(self) -> str:
        return datetime.now(pytz.timezone(self.conf.timezone)).strftime("%Y-%m-%d")

    async def _plan_tasks(
        self,
        user_query: str,
        session_id: str,
        scene_mode: str,
        trace_id: str,
        pending_cp: Dict[str, Any] | None,
    ) -> Tuple[str, List[Dict[str, str]]]:
        """使用快模型经由 AI Gateway 执行异步意图规划与上下文/断点改写。"""
        fast_llm = self._build_llm(self.conf.fast_model_name, trace_id, "RuntimePlanner")
        chain = RuntimePrompts.planning_prompt() | fast_llm

        cp_text = "（无挂起断点）"
        if pending_cp:
            cp_text = (
                f"上一轮因缺参挂起的原问题：{pending_cp['original_query']}；"
                f"挂起专员：{pending_cp['pending_intent']}；"
                f"系统追问内容：{pending_cp['pending_prompt']}"
            )

        resp = await chain.ainvoke(
            {
                "current_date": self._current_date(),
                "scene_mode": scene_mode,
                "pending_checkpoint": cp_text,
                "conversation_history": self.store.format_history(session_id),
                "query": user_query,
            }
        )
        raw = (resp.content or "").strip()
        cleaned = raw.replace("```json", "").replace("```", "").strip()
        try:
            data = json.loads(cleaned)
            summary = str(data.get("plan_summary", "意图规划完成")).strip()
            tasks = data.get("tasks", [])
            valid_tasks = [
                t
                for t in tasks
                if isinstance(t, dict)
                and t.get("intent") in self.conf.intent_routes
                and t.get("query")
            ]
            return summary, valid_tasks
        except json.JSONDecodeError:
            logger.warning(f"[{trace_id}] Planning JSON 解析失败，启用确定性关键词路由兜底: {raw[:180]}")
            return "关键词兜底任务拆解", self._fallback_keyword_plan(user_query)

    @staticmethod
    def _fallback_keyword_plan(query: str) -> List[Dict[str, str]]:
        tasks: List[Dict[str, str]] = []
        if any(k in query for k in ["推荐", "送礼", "送长辈", "送领导", "预算", "不伤胃", "怎么泡", "冷泡", "焖泡", "铁观音", "白茶", "肉桂", "金骏眉", "大红袍", "茉莉"]):
            tasks.append({"intent": "shopping_guide", "query": query})
        if any(k in query for k in ["多少钱", "价格", "优惠", "满减", "券", "库存", "有货", "买", "两盒", "几盒", "到手", "算一下"]):
            tasks.append({"intent": "pricing_stock", "query": query})
        if any(k in query for k in ["直播", "话术", "弹幕", "口播", "抗癌", "降三高", "治胃病", "治百病", "全网第一", "最顶级", "极品", "国家级", "合规", "广告法", "封号", "能不能说"]):
            tasks.append({"intent": "live_compliance", "query": query})
        return tasks

    async def _call_single_agent(
        self,
        intent: str,
        sub_query: str,
        trace_id: str,
        max_retries: int = 2,
    ) -> Dict[str, Any]:
        """原生异步调用单个 A2A 专员，内置指数退避重试与故障隔离兜底。"""
        agent_name = self.conf.intent_routes[intent]
        meta = self.conf.agent_registry[agent_name]
        t0 = time.perf_counter()

        last_err = ""
        attempts = 0
        state = "failed"
        output = ""

        for attempt in range(1, max_retries + 1):
            attempts = attempt
            try:
                agent = self.agent_network.get_agent(agent_name)
                msg = Message(content=TextContent(text=sub_query), role=MessageRole.USER)
                task = Task(id=f"{trace_id}-{intent}-{uuid.uuid4().hex[:6]}", message=msg.to_dict())
                result_task = await asyncio.wait_for(agent.send_task_async(task), timeout=45.0)

                state = str(getattr(result_task.status.state, "value", result_task.status.state)).lower()
                if state == "completed" and result_task.artifacts:
                    output = result_task.artifacts[0]["parts"][0]["text"]
                else:
                    status_msg = result_task.status.message
                    if isinstance(status_msg, dict):
                        output = status_msg.get("content", {}).get("text", str(status_msg))
                    else:
                        output = str(status_msg or "专员未返回内容")
                last_err = ""
                break
            except Exception as exc:
                last_err = str(exc)
                logger.warning(
                    f"[{trace_id}] 调用 A2A 专员 {agent_name} 第 {attempt}/{max_retries} 次失败: {exc}"
                )
                if attempt < max_retries:
                    await asyncio.sleep(0.4 * (2 ** (attempt - 1)))

        if last_err:
            state = "failed"
            output = f"专员服务连接或执行失败（已重试 {attempts} 次）：{last_err}"

        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "intent": intent,
            "agent_name": agent_name,
            "display_name": meta["display_name"],
            "port": meta["port"],
            "mcp_port": meta["mcp_port"],
            "sub_query": sub_query,
            "state": state,
            "attempts": attempts,
            "latency_ms": latency_ms,
            "output": output,
        }

    @staticmethod
    def _format_agent_results(agent_traces: List[Dict[str, Any]]) -> str:
        blocks = []
        for tr in agent_traces:
            blocks.append(
                f"### [{tr['display_name']} | 端口:{tr['port']} | 状态:{tr['state']} | 耗时:{tr['latency_ms']}ms]\n"
                f"子任务：{tr['sub_query']}\n"
                f"专员回报：\n{tr['output']}"
            )
        return "\n\n".join(blocks)

    async def stream_query(
        self,
        user_input: str,
        session_id: str = "default",
        scene_mode: str = "guide",
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """原生异步 SSE 事件流：断点恢复 -> Planning -> 并发 A2A 专员点亮 -> 护栏告警 -> 流式合成 -> 轨迹落库。"""
        start_total = time.perf_counter()
        trace_id = f"tr-{uuid.uuid4().hex[:12]}"
        scene_mode = "live" if scene_mode == "live" else "guide"
        logger.info(f"[{trace_id}][session={session_id}][mode={scene_mode}] 收到请求: {user_input}")

        # 0. 检查是否存在 MySQL 持久化挂起断点（INPUT_REQUIRED 恢复）
        pending_cp = self.store.get_pending_checkpoint(session_id)
        resumed_task_id = None
        if pending_cp:
            resumed_task_id = pending_cp["task_id"]
            yield {
                "event": "checkpoint",
                "data": {
                    "action": "RESUMED",
                    "task_id": resumed_task_id,
                    "previous_query": pending_cp["original_query"],
                },
            }

        # 1. 多意图规划（经由 AI Gateway 快模型）
        t_plan = time.perf_counter()
        plan_summary, planned_tasks = await self._plan_tasks(
            user_input, session_id, scene_mode, trace_id, pending_cp
        )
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
                "trace_id": trace_id,
                "scene_mode": scene_mode,
                "plan_summary": plan_summary,
                "plan_ms": plan_ms,
                "mode": mode,
                "planned_agents": planned_meta,
            },
        }

        agent_traces: List[Dict[str, Any]] = []
        reply_chunks: List[str] = []
        safety_alerts: List[Dict[str, str]] = []
        created_checkpoint_id: str | None = None

        if not planned_tasks:
            # 简单闲聊旁路直答（快模型流式经由 AI Gateway）
            fast_llm = self._build_llm(self.conf.fast_model_name, trace_id, "RuntimeDirectChat")
            prompt_text = (
                f"你是福建茶饮电商 AI 导购与直播助播顾问【茶源智播】（当前模式：{scene_mode}），"
                f"请用亲切简洁的两三句话回复用户：{user_input}"
            )
            async for chunk in fast_llm.astream(prompt_text):
                token = getattr(chunk, "content", "") or ""
                if token:
                    reply_chunks.append(token)
                    yield {"event": "token", "data": {"token": token}}
            if resumed_task_id:
                self.store.resolve_checkpoint(resumed_task_id, "COMPLETED")
        else:
            # 2. 原生 asyncio 并发执行全部 A2A 专员，谁先完成立刻推送前端点亮卡片
            async def _indexed_call(idx: int, task_item: Dict[str, str]):
                res = await self._call_single_agent(task_item["intent"], task_item["query"], trace_id)
                return idx, res

            coros = [asyncio.create_task(_indexed_call(i, t)) for i, t in enumerate(planned_tasks)]
            ordered: List[Any] = [None] * len(planned_tasks)
            for done_fut in asyncio.as_completed(coros):
                idx, res = await done_fut
                ordered[idx] = res
                yield {"event": "agent_done", "data": res}
            agent_traces = [x for x in ordered if x is not None]

            safety_alerts = extract_safety_alerts(agent_traces)
            if safety_alerts:
                yield {"event": "alerts", "data": {"safety_alerts": safety_alerts}}

            # 3. 检查是否触发 INPUT_REQUIRED 断点挂起（持久化至 MySQL）
            paused_agents = [a for a in agent_traces if a["state"] == "input-required"]
            if len(agent_traces) == 1 and paused_agents:
                created_checkpoint_id = f"cp-{uuid.uuid4().hex[:10]}"
                self.store.save_checkpoint(
                    task_id=created_checkpoint_id,
                    session_id=session_id,
                    scene_mode=scene_mode,
                    state="PAUSED_INPUT_REQUIRED",
                    original_query=user_input,
                    pending_intent=paused_agents[0]["intent"],
                    pending_prompt=paused_agents[0]["output"],
                    plan_obj=planned_tasks,
                )
                yield {
                    "event": "checkpoint",
                    "data": {
                        "action": "SAVED",
                        "task_id": created_checkpoint_id,
                        "state": "PAUSED_INPUT_REQUIRED",
                    },
                }
                reply_text = paused_agents[0]["output"]
                reply_chunks.append(reply_text)
                yield {"event": "token", "data": {"token": reply_text}}
            else:
                if resumed_task_id:
                    self.store.resolve_checkpoint(resumed_task_id, "COMPLETED")
                # 4. 强模型经由 AI Gateway 流式汇总
                strong_llm = self._build_llm(self.conf.model_name, trace_id, "RuntimeSynthesizer")
                synth_chain = RuntimePrompts.synthesis_prompt() | strong_llm
                formatted_results = self._format_agent_results(agent_traces)
                async for chunk in synth_chain.astream(
                    {
                        "current_date": self._current_date(),
                        "scene_mode": scene_mode,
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

        # 5. 持久化会话历史与 Harness 全链路轨迹
        self.store.append_message(session_id, "user", user_input)
        self.store.append_message(session_id, "assistant", full_reply)
        self.store.save_trajectory(
            trace_id=trace_id,
            session_id=session_id,
            scene_mode=scene_mode,
            user_query=user_input,
            plan_summary=plan_summary,
            total_ms=total_ms,
            alerts=safety_alerts,
            agents=agent_traces,
            final_reply=full_reply,
        )

        yield {
            "event": "done",
            "data": {
                "reply": full_reply,
                "session_id": session_id,
                "trace_id": trace_id,
                "scene_mode": scene_mode,
                "checkpoint_id": created_checkpoint_id or resumed_task_id,
                "trace": {
                    "trace_id": trace_id,
                    "plan_summary": plan_summary,
                    "plan_ms": plan_ms,
                    "total_ms": total_ms,
                    "mode": mode,
                    "scene_mode": scene_mode,
                    "checkpoint_resumed": bool(resumed_task_id),
                    "checkpoint_saved": bool(created_checkpoint_id),
                    "agents": agent_traces,
                    "safety_alerts": safety_alerts,
                },
            },
        }

    async def handle_query(
        self,
        user_input: str,
        session_id: str = "default",
        scene_mode: str = "guide",
    ) -> Dict[str, Any]:
        final_payload: Dict[str, Any] = {}
        async for evt in self.stream_query(
            user_input=user_input,
            session_id=session_id,
            scene_mode=scene_mode,
        ):
            if evt["event"] == "done":
                final_payload = evt["data"]
        return final_payload

    def clear_session(self, session_id: str) -> None:
        self.store.clear_session(session_id)
