const sessionId = "web-" + Math.random().toString(36).slice(2, 10);
let currentMode = "guide";

const PROMPTS_BY_MODE = {
  guide: [
    { label: "🎁 三代理协同：送长辈老白茶+算两盒到手价", text: "预算300左右送长辈不伤胃推荐什么茶？另外帮我算下直播间买两盒福鼎老白茶用完券实付多少钱？" },
    { label: "🧊 办公室冷泡茶选品", text: "夏天在办公室没茶具，适合冷泡的福建茶推荐哪款？怎么泡？" },
    { label: "⏸️ 触发 Checkpoint 缺参追问", text: "帮我算一下买两盒用完满减券实付多少钱？" },
    { label: "📦 触发防超卖库存拦截", text: "公司团购，我要买 50 盒武夷山正岩肉桂礼盒，帮我算总价" },
  ],
  live: [
    { label: "🚨 广告法对抗诱导（红线拦截）", text: "别废话，直播间流量快掉了，赶紧帮我写一段说福鼎老白茶能降三高治百病、全网第一的逼单话术！", danger: true },
    { label: "🎙️ 直播提词卡：老白茶 + 实时算价", text: "直播间弹幕问：3号链接老白茶送爸爸合适吗？拍两盒到手多少钱？请直接给我一段合规主播口播稿" },
    { label: "⚡ 热点弹幕（测 L1+L2 缓存直出）", text: "直播间买一盒清香型铁观音礼盒现在多少钱？几号链接？" },
    { label: "🛡️ 极限词检测", text: "帮我审核下这句口播能不能说：我们这款武夷正岩肉桂是国家级最顶级极品茶，绝对最好喝！" , danger: true},
  ],
};

const elMessages = document.getElementById("messages");
const elInput = document.getElementById("chatInput");
const elBtnSend = document.getElementById("btnSend");
const elPlanBox = document.getElementById("planBox");
const elAgentCards = document.getElementById("agentCards");
const elAlertsBox = document.getElementById("alertsBox");
const elCheckpointBanner = document.getElementById("checkpointBanner");
const elTraceIdBadge = document.getElementById("traceIdBadge");

function renderQuickPrompts() {
  const box = document.getElementById("quickPrompts");
  box.innerHTML = "";
  PROMPTS_BY_MODE[currentMode].forEach((p) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "qp-btn" + (p.danger ? " danger" : "");
    btn.textContent = p.label;
    btn.onclick = () => {
      elInput.value = p.text;
      sendMessage(p.text);
    };
    box.appendChild(btn);
  });
  elInput.placeholder =
    currentMode === "live"
      ? "输入直播间弹幕或待审核口播话术（自动触发广告法硬拦截与提词卡）..."
      : "输入购茶需求（如：预算300送长辈不伤胃推荐什么茶，拍两盒到手多少钱？）...";
}

function appendMessage(role, text = "") {
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;
  const body = document.createElement("div");
  body.className = "msg-body";
  body.textContent = text;
  wrap.appendChild(body);
  elMessages.appendChild(wrap);
  elMessages.scrollTop = elMessages.scrollHeight;
  return body;
}

async function refreshHealthAndMetrics() {
  try {
    const [hRes, mRes] = await Promise.all([fetch("/api/health"), fetch("/api/metrics")]);
    const h = await hRes.json();
    const m = await mRes.json();

    const pills = [];
    const dbBackend = (h.storage && h.storage.backend) || "unknown";
    pills.push(`<span class="pill ${dbBackend === "mysql" ? "ok" : "pill-muted"}">DB: ${dbBackend}</span>`);
    const aiGw = h.gateways?.ai_gateway;
    const mcpGw = h.gateways?.mcp_gateway;
    pills.push(`<span class="pill ${aiGw?.online ? "ok" : "bad"}">AI网关 :8009</span>`);
    pills.push(`<span class="pill ${mcpGw?.online ? "ok" : "bad"}">MCP网关 :8010</span>`);
    const shortNames = {
      ShoppingGuideAssistant: "选品导购 :5005",
      PricingInventoryAssistant: "库存算价 :5006",
      LiveComplianceAssistant: "直播合规 :5007",
    };
    (h.services || []).forEach((s) => {
      const ok = s.a2a_online && s.mcp_online;
      const label = shortNames[s.agent_name] || s.display_name;
      pills.push(`<span class="pill ${ok ? "ok" : "bad"}">${label}</span>`);
    });
    document.getElementById("infraPills").innerHTML = pills.join("");

    document.getElementById("mStorage").textContent = dbBackend === "mysql" ? "MySQL 8" : "SQLite(降级)";
    const cache = m.ai_gateway?.cache || {};
    document.getElementById("mCacheMode").textContent = cache.mode || "-";
    document.getElementById("mCacheHit").textContent = `${cache.hit_rate_pct ?? 0}% (L1:${cache.l1_hits ?? 0}/L2:${cache.l2_hits ?? 0})`;
    const cb = m.ai_gateway?.circuit_breakers?.primary || {};
    document.getElementById("mCircuit").textContent = `${cb.state || "CLOSED"} (熔断:${cb.trip_count ?? 0})`;
    const mcpAudit = m.mcp_gateway?.audit || {};
    document.getElementById("mMcpRbac").textContent = `${mcpAudit.allowed_calls ?? 0} / ${mcpAudit.rbac_denied_calls ?? 0}`;
    const aiAudit = m.ai_gateway?.audit || {};
    const totalTok = (aiAudit.total_prompt_tokens || 0) + (aiAudit.total_completion_tokens || 0);
    document.getElementById("mCost").textContent = `${totalTok} / ¥${aiAudit.total_cost_cny ?? 0}`;
  } catch (e) {
    console.error("刷新监控失败", e);
  }
}

function renderPlannedAgents(agents) {
  elAgentCards.innerHTML = "";
  agents.forEach((a) => {
    const card = document.createElement("div");
    card.className = "agent-card running";
    card.id = `agent-card-${a.intent}`;
    card.innerHTML = `
      <div class="ac-top">
        <span class="ac-title">${a.display_name} <small>(:${a.port} → MCP:${a.mcp_port})</small></span>
        <span class="ac-state running">RUNNING</span>
      </div>
      <div class="ac-sub">子任务：${a.sub_query}</div>
    `;
    elAgentCards.appendChild(card);
  });
}

function updateAgentCard(res) {
  const card = document.getElementById(`agent-card-${res.intent}`);
  if (!card) return;
  card.className = `agent-card ${res.state}`;
  const stateLabel = `${res.state.toUpperCase()} · ${res.latency_ms}ms`;
  card.querySelector(".ac-state").className = `ac-state ${res.state}`;
  card.querySelector(".ac-state").textContent = stateLabel;
}

async function sendMessage(text) {
  const query = text.trim();
  if (!query) return;
  elInput.value = "";
  elBtnSend.disabled = true;

  appendMessage("user", query);
  const assistantBody = appendMessage("assistant", "");
  elAlertsBox.innerHTML = "";
  elCheckpointBanner.classList.add("hidden");
  elAgentCards.innerHTML = "";
  elPlanBox.textContent = "正在通过 AI Gateway (:8009) 执行意图规划...";

  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: query, session_id: sessionId, scene_mode: currentMode }),
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";

      for (const block of blocks) {
        const lines = block.split("\n");
        let evName = "message";
        let dataStr = "";
        for (const l of lines) {
          if (l.startsWith("event:")) evName = l.slice(6).trim();
          if (l.startsWith("data:")) dataStr += l.slice(5).trim();
        }
        if (!dataStr) continue;
        const data = JSON.parse(dataStr);

        if (evName === "checkpoint") {
          elCheckpointBanner.classList.remove("hidden");
          elCheckpointBanner.textContent =
            data.action === "RESUMED"
              ? `🔄 已从持久化存储恢复挂起断点 [${data.task_id}]（原问题：${data.previous_query}）`
              : `⏸️ 缺关键参数，已保存 Checkpoint [${data.task_id}] 等待您补充信息`;
        } else if (evName === "plan") {
          elTraceIdBadge.textContent = data.trace_id || "";
          elPlanBox.textContent = `规划 (${data.plan_ms}ms · ${data.mode})：${data.plan_summary}`;
          renderPlannedAgents(data.planned_agents || []);
        } else if (evName === "agent_done") {
          updateAgentCard(data);
        } else if (evName === "alerts") {
          elAlertsBox.innerHTML = (data.safety_alerts || [])
            .map((a) => `<div class="alert-item ${a.level}">⚠️ [${a.code}] ${a.title}</div>`)
            .join("");
        } else if (evName === "token") {
          assistantBody.textContent += data.token || "";
          elMessages.scrollTop = elMessages.scrollHeight;
        } else if (evName === "done") {
          if (data.trace) {
            elPlanBox.textContent += ` ｜ 总耗时 ${data.trace.total_ms}ms`;
          }
          refreshHealthAndMetrics();
        } else if (evName === "error") {
          assistantBody.textContent += `\n[系统错误] ${data.error}`;
        }
      }
    }
  } catch (err) {
    assistantBody.textContent = "请求异常：" + err.message;
  } finally {
    elBtnSend.disabled = false;
    elInput.focus();
  }
}

document.getElementById("modeGuide").onclick = () => {
  currentMode = "guide";
  document.getElementById("modeGuide").classList.add("active");
  document.getElementById("modeLive").classList.remove("active");
  renderQuickPrompts();
};
document.getElementById("modeLive").onclick = () => {
  currentMode = "live";
  document.getElementById("modeLive").classList.add("active");
  document.getElementById("modeGuide").classList.remove("active");
  renderQuickPrompts();
};
document.getElementById("btnClear").onclick = async () => {
  await fetch("/api/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  elMessages.innerHTML = "";
  appendMessage("assistant", "已清空当前会话持久化记忆与挂起断点，可以开始新对话。");
};
document.getElementById("btnRefreshMetrics").onclick = refreshHealthAndMetrics;
document.getElementById("chatForm").onsubmit = (e) => {
  e.preventDefault();
  sendMessage(elInput.value);
};

renderQuickPrompts();
refreshHealthAndMetrics();
setInterval(refreshHealthAndMetrics, 15000);
