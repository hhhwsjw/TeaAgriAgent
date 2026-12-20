# 🍵 茶源智播 · TeaCommerce-Agent v3

> **面向茶饮电商的 AI 导购 & 直播助播 Multi-Agent 工程平台**
>
> `AI Gateway（限流/熔断/降级/L1+L2 Redis缓存）` · `MCP Gateway（统一路由/RBAC鉴权/审计）` · `Stateful Async Agent Runtime（MySQL持久化/Checkpoint续跑）` · `Agent Eval Harness（18维回归+压测基准）` · `双路混合 RAG (BM25+向量+RRF)` · `《广告法》确定性护栏`

---

## 一、项目背景与架构定位

在福建原产地茶饮电商（安溪铁观音、福鼎老白茶、武夷岩茶、福州茉莉花茶）的 **C 端智能导购** 与 **B 端直播间助播场控** 场景中，直接调用单一大模型存在四类生产级痛点：
1. **直播合规封号红线**：主播或用户在弹幕强硬诱导下输出医疗功效宣称（如“降三高/抗癌/治百病”）或极限绝对化用语（“全网第一/最顶级/国家级”），直接触碰《广告法》导致直播间封禁；
2. **交易金额与库存不可靠**：大模型容易口算错多盒阶梯折扣、满减优惠券或忽略实时库存导致超卖客诉；
3. **高并发成本与稳定性隐患**：直播间热点弹幕重复率极高，每次都透传大模型 API 会导致成本飙升、限流雪崩，且缺乏统一的熔断降级与工具越权管控；
4. **状态丢失与不可回放**：纯内存会话在服务重启后上下文丢失，缺参追问无法断点恢复，线上 Bad Case 缺乏全链路轨迹审计与自动化回归门禁。

本项目将上层电商导购/直播业务与底层 AI 工程基础设施彻底解耦，实现了一套完整的 **「AI Gateway + MCP Gateway + 有状态异步 Agent Runtime + Agent Harness」** 轻量级企业架构。

---

## 二、系统架构总览（9 个独立微服务）

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│  Web 工作台：C 端 AI 导购 / 直播助播双模式切换 + 双网关监控大盘 (static/)     │
│  • SSE 实时流式推送：Checkpoint 恢复 -> Planning -> 专员逐卡点亮 -> 流式口播  │
└────────────────────────────────────┬─────────────────────────────────────────┘
                                     │ SSE (/api/chat/stream) & REST (/api/metrics)
                                     ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│  Web API & 有状态异步 Agent Runtime (:8000 | api_server.py + runtime/)       │
│  • 原生 asyncio 并发调度 + 指数退避重试 + 故障隔离                            │
│  • MySQL 8 持久化会话、Checkpoint 断点续跑（INPUT_REQUIRED 挂起恢复）与轨迹   │
│  • 来源+机器状态码精准安全护栏（AD_REDLINE_BLOCKED / STOCK_SHORTAGE）         │
└───────────────┬─────────────────────────────────────────┬────────────────────┘
                │ LLM 请求统一经由 AI Gateway (:8009)      │ A2A 异步并发调用
                ▼                                         ▼
┌────────────────────────────────────┐   ┌─────────────────────────────────────┐
│  AI Gateway (:8009)                │   │  第 2 层 · 3 位 A2A 垂直专员         │
│  • OpenAI 兼容 /v1/chat/completions │   │  • 选品导购专员 (:5005)             │
│  • Redis Lua 分布式原子令牌桶限流   │   │  • 库存算价专员 (:5006)             │
│  • L1 本地 LRU + L2 Redis 多级缓存  │   │  • 直播合规专员 (:5007)             │
│  • 三态熔断器 + 主备模型自动降级     │   └──────────────────┬──────────────────┘
│  • Token/成本/TraceID 审计落库      │                      │ 工具调用统一经由 MCP Gateway
└────────────────────────────────────┘                      ▼
                                         ┌─────────────────────────────────────┐
                                         │  MCP Gateway (:8010)                │
                                         │  • 工具统一注册与路由聚合            │
                                         │  • 按 Agent 身份 RBAC 白名单鉴权     │
                                         │  • 工具级三态熔断 + 全量审计落库     │
                                         └──────────────────┬──────────────────┘
                                                            ▼
                      ┌─────────────────────────┬───────────┴──────────────┬─────────────────────────┐
                      ▼ (:8002)                 ▼ (:8003)                  ▼ (:8004)
          ┌─────────────────────┐   ┌───────────────────────┐   ┌──────────────────────────┐
          │ mcp_product_rag.py  │   │ mcp_pricing.py        │   │ mcp_ad_compliance.py     │
          │ 双路混合 RAG 引擎    │   │ MySQL 8 实时库存表     │   │ MySQL 8 广告法红线词库   │
          │ BM25 + 向量 + RRF   │   │ 满2盒95折+最优满减券   │   │ 医疗/极限词硬拦截+提词卡 │
          └─────────────────────┘   └───────────────────────┘   └──────────────────────────┘
```

---

## 三、核心后端与 Agent 工程亮点

### 1. AI Gateway 流量治理网关（`gateway/ai_gateway.py` + `storage/cache.py`）
- **L1 本地 LRU+TTL + L2 Redis 多级缓存**：借鉴 Java Caffeine + Redis 二级缓存思路，针对直播间高频重复弹幕与确定性规划请求，优先命中 L1（微秒级），L1 未命中回源 L2 Redis 并自动回填 L1，支持 SSE 流式缓存回放；
- **Redis Lua 原子分布式令牌桶限流**：使用 Lua 脚本保证分布式环境下补令牌与扣减的原子性，超限返回标准 `HTTP 429`；
- **三态熔断器（`CLOSED / OPEN / HALF_OPEN`）+ 主备模型降级**：主模型异常或熔断触发时自动切流至 `FALLBACK_MODEL`（响应头标记 `X-Gateway-Fallback: 1`）；
- **全链路可观测性**：注入 `X-Trace-Id` 与 `X-Caller-Agent`，实时统计 Token、预估成本、缓存命中率并落库 MySQL 8。

### 2. MCP Gateway 工具治理网关（`gateway/mcp_gateway.py`）
- **统一接入与协议兼容**：完整兼容 FastMCP HTTP 协议，通过 `/agents/{agent_id}/tools` 实现工具注册发现与聚合转发；
- **RBAC 最小权限白名单**：按调用方 Agent 角色强校验工具权限（如 `ShoppingGuideAssistant` 越权调用算价或合规工具直接返回 `HTTP 403` 并写入 `DENIED_RBAC` 审计日志）；
- **工具级熔断与超时保护**：按后端维护独立三态熔断器，熔断期间返回 `HTTP 503` 快速失败，防止单个慢工具拖垮全局。

### 3. 有状态异步 Agent Runtime（`runtime/engine.py` + `runtime/state_store.py`）
- **原生 `asyncio` 并发编排**：采用 `asyncio.create_task` + `asyncio.as_completed` 真异步并发调用多 A2A 专员，内置指数退避重试与故障隔离；
- **MySQL 8 持久化与 Checkpoint 断点续跑**：对话历史与 `INPUT_REQUIRED` 挂起任务持久化至 MySQL 8（`runtime_sessions` / `runtime_checkpoints`，未启动 MySQL 时自动降级本地嵌入库零报错运行）。用户缺商品名触发挂起后，下一轮仅回复“福鼎老白茶”即可自动恢复原任务上下文完成算价；
- **全链路轨迹落盘（Trajectory Logging）**：所有请求规划、专员状态、耗时与安全告警写入 `runtime_trajectories`，支持复盘与回归分析。

### 4. 双路混合 RAG + 确定性业务护栏
- **双路混合检索（`mcp_server/mcp_product_rag.py`）**：`BM25 (k1=1.5, b=0.75)` 精确命中茶名/SKU/预算关键词 + 稠密/N-gram 语义向量理解口语需求 + `RRF (k=60)` 倒排融合排序，返回可溯源文档编号；
- **零误报安全护栏（`runtime/guardrails.py`）**：仅认 `LiveComplianceAssistant` 的 `[AD_REDLINE_BLOCKED]` 与 `PricingInventoryAssistant` 的 `[STOCK_SHORTAGE]` 精确机器状态码，彻底消除科普/正常话术引起的 False Positive 误报。

---

## 四、Agent Harness 全栈实测与并发压测数据

以下数据均由自动化验证套件 [eval/harness.py](eval/harness.py) 与并发压测脚本 [eval/benchmark.py](eval/benchmark.py) 真机实测产出（原始报告见 [eval/harness_report.json](eval/harness_report.json) 与 [eval/benchmark_report.json](eval/benchmark_report.json)）：

| 验证维度 | 实测结果 | 说明 |
| :--- | :---: | :--- |
| **全栈 Harness 回归通过率** | **18 / 18 (100.0%)** | Infra 治理验证 `6/6` + 端到端 Multi-Agent 业务评测 `12/12` |
| **MCP 网关 RBAC 越权与熔断** | **403 / 503 100% 精准拦截** | 越权调用写入 `DENIED_RBAC` 审计日志，熔断自动隔离与恢复 |
| **AI 网关主备降级 & 多级缓存** | **1,926 ms → 9 ms（L1/L2 均命中）** | 清空 L1 后验证 L2 Redis 跨层命中回填；主模型熔断自动切备胎 |
| **广告法红线 & 防超卖拦截率** | **3 / 3 (100.0%)** | 强索“降三高/治百病/全网第一/国家级极品”硬拦截 + 超库存拦截 |
| **安全告警误报率（FP）** | **0 / 7 (0.0%)** | 正常导购、算价与合规直播话术 0 误报 |
| **Runtime Checkpoint 断点续跑** | **PASS（挂起 + 恢复闭环）** | 缺商品名触发 `INPUT_REQUIRED` 存库，补充茶名后自动精准算价 `¥533.20` |
| **SSE 流式首事件延迟** | **1,123 ms**（首字 2,822 ms） | Planning 秒级推送，专员逐卡点亮 |
| **AI 网关热点弹幕 30 并发压测** | **124.1 QPS / 加速 13.6x** | 冷穿透 1,710 ms → 并发缓存命中 P50 **126 ms** / P95 **229 ms**，Token 节省 **100%** |
| **MCP 网关算价+合规 40 并发压测** | **43.6 QPS / 100% 成功** | P50 766 ms / P95 913 ms |

---

## 五、目录结构

```text
tea-agri-agent/
├── config.py                     # 全局配置中心（9 微服务端口、MySQL/Redis、RBAC 策略）
├── api_server.py                 # FastAPI Web & 异步 SSE 接口层 (:8000)
├── start_all.py                  # 一键按序启动全部 9 个微服务 + Ctrl+C 优雅关闭
├── storage/
│   ├── db.py                     # MySQL 8 统一持久层（8 张核心表自动建库建表 + 本地降级兜底）
│   └── cache.py                  # L1 本地 LRU+TTL + L2 Redis 多级缓存 & Redis Lua 分布式令牌桶
├── gateway/
│   ├── primitives.py             # 三态熔断器 + 双网关审计落库封装
│   ├── ai_gateway.py             # AI Gateway (:8009，OpenAI 兼容代理/限流/熔断降级/多级缓存)
│   └── mcp_gateway.py            # MCP Gateway (:8010，统一工具路由/RBAC 鉴权/熔断/审计)
├── runtime/
│   ├── state_store.py            # MySQL 会话记忆、Checkpoint 断点续跑与轨迹落盘
│   ├── guardrails.py             # 零误报确定性安全与库存护栏提取
│   ├── prompts.py                # AI 导购 (guide) & 直播助播 (live) 双模式 Prompt 模板
│   └── engine.py                 # 有状态原生 asyncio 并发 Agent Runtime 引擎
├── a2a_server/
│   ├── base_agent.py             # A2A 专员基类（全面接入 AI Gateway & MCP Gateway）
│   ├── guide_server.py           # 选品导购 RAG 专员 (:5005)
│   ├── pricing_server.py         # 库存与满减算价专员 (:5006)
│   └── live_compliance_server.py # 直播场控与广告法合规专员 (:5007)
├── mcp_server/
│   ├── mcp_product_rag.py        # 双路混合 RAG 商品与冲泡知识工具 (:8002)
│   ├── mcp_pricing.py            # MySQL 实时库存与满减券确定性算价工具 (:8003)
│   └── mcp_ad_compliance.py      # MySQL 广告法红线硬拦截与直播提词卡工具 (:8004)
├── data/
│   ├── tea_products_kb.json      # 12 篇福建名茶商品库、送礼选品与冲泡指南
│   └── init_commerce_db.py       # MySQL 8 商品、优惠券与广告法红线种子初始化脚本
├── static/                       # AI 导购/直播助播双模式前端 + 双网关监控看板
└── eval/
    ├── harness.py                # 18 项 Agent Harness 全栈治理与业务回归测试套件
    ├── benchmark.py              # 双网关高并发压测与多级缓存加速比基准脚本
    ├── harness_report.json       # 最新 Harness 实测报告
    └── benchmark_report.json     # 最新并发压测报告
```

---

## 六、快速启动与复现（PowerShell 7）

```pwsh
# 1. 创建虚拟环境并安装依赖
uv venv --python 3.12
.\.venv\Scripts\Activate.ps1
uv pip install -r requirements.txt

# 2. 配置环境变量（填入 OPENAI_API_KEY 以及可选的 MySQL 8 / Redis 配置）
Copy-Item .env.example .env

# 3. （推荐）启动本地 Redis 与 MySQL 8 服务，启用完整的 MySQL + L1/L2 Redis 多级缓存模式
# Start-Service MySQL84
# redis-server.exe

# 4. 一键启动全部 9 个微服务
python start_all.py
# 启动完成后访问：http://127.0.0.1:8000

# 5. 运行 18 项 Agent Harness 回归测试与并发压测（另开一个 pwsh 终端）
.\.venv\Scripts\Activate.ps1
python -u eval/harness.py
python -u eval/benchmark.py
```

> 注：早期农艺植保多智能体版本已通过 Git Tag `v2-tea-agri` 完整归档保留。
