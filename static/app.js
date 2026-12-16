/**
 * 茶农智脑 TeaAgriAgent v2 —— 原生 ES6 前端逻辑
 * 亮点：
 *   1. SSE 实时流式通信（fetch ReadableStream 解析 event/data）：
 *      Planning 秒级呈现 → 并发 A2A 专员卡片实时由 RUNNING 点亮为 COMPLETED → 回答逐字打字机输出；
 *   2. 支持上传茶树病叶图片（Base64 + 预览条）进入多模态视觉诊断闭环；
 *   3. 实时轮询 /api/health 展示 6 个微服务在线绿灯。
 */

const sessionId = "web-" + Math.random().toString(36).slice(2, 10);

const chatMessages = document.getElementById("chatMessages");
const chatForm = document.getElementById("chatForm");
const userInput = document.getElementById("userInput");
const btnSend = document.getElementById("btnSend");
const btnClear = document.getElementById("btnClear");
const btnArch = document.getElementById("btnArch");
const btnCloseModal = document.getElementById("btnCloseModal");
const archModal = document.getElementById("archModal");
const healthBadges = document.getElementById("healthBadges");
const modalServiceList = document.getElementById("modalServiceList");

const imageInput = document.getElementById("imageInput");
const btnUpload = document.getElementById("btnUpload");
const imagePreviewBar = document.getElementById("imagePreviewBar");
const previewThumb = document.getElementById("previewThumb");
const previewName = document.getElementById("previewName");
const btnRemoveImg = document.getElementById("btnRemoveImg");

const traceLatency = document.getElementById("traceLatency");
const traceMode = document.getElementById("traceMode");
const planSummary = document.getElementById("planSummary");
const safetyAlerts = document.getElementById("safetyAlerts");
const agentCards = document.getElementById("agentCards");
const visionCard = document.getElementById("visionCard");
const visionMode = document.getElementById("visionMode");
const visionSummary = document.getElementById("visionSummary");

let pendingImageBase64 = "";
let pendingImageName = "";

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdown(text) {
  const safe = escapeHtml(text || "");
  const lines = safe.split("\n");
  let html = "";
  let inList = false;

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      if (inList) { html += "</ul>"; inList = false; }
      continue;
    }

    let formatted = line
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\[(来源[:：]?\s*)?(TEA-[A-Z]+-\d+)\]/g, '<span class="cite-pill">📚 $2</span>');

    if (formatted.startsWith("### ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h4>${formatted.slice(4)}</h4>`;
    } else if (formatted.startsWith("## ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h3>${formatted.slice(3)}</h3>`;
    } else if (/^[-•]\s+/.test(formatted)) {
      if (!inList) { html += "<ul>"; inList = true; }
      html += `<li>${formatted.replace(/^[-•]\s+/, "")}</li>`;
    } else {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<p>${formatted}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html;
}

function appendUserMessage(content, imgDataUrl = "") {
  const wrapper = document.createElement("div");
  wrapper.className = "msg user";
  const imgHtml = imgDataUrl ? `<img class="user-img-thumb" src="${imgDataUrl}" alt="病叶照片" />` : "";
  wrapper.innerHTML = `
    <div class="avatar">👨‍🌾</div>
    <div class="bubble">${imgHtml}<p>${escapeHtml(content)}</p></div>
  `;
  chatMessages.appendChild(wrapper);
  chatMessages.scrollTop = chatMessages.scrollHeight;
}

function createAssistantStreamBubble() {
  const wrapper = document.createElement("div");
  wrapper.className = "msg assistant";
  wrapper.innerHTML = `
    <div class="avatar">🌿</div>
    <div class="bubble">
      <div class="bubble-header">
        <strong>茶农智脑 v2</strong>
        <span class="tag status-tag">实时协同中</span>
      </div>
      <div class="bubble-body"><p class="typing-dots">主代理正在 Planning 拆解意图并并发拉起 A2A 专员</p></div>
    </div>
  `;
  chatMessages.appendChild(wrapper);
  chatMessages.scrollTop = chatMessages.scrollHeight;
  return {
    node: wrapper,
    bodyEl: wrapper.querySelector(".bubble-body"),
    tagEl: wrapper.querySelector(".status-tag"),
  };
}

function renderAlerts(alerts) {
  safetyAlerts.innerHTML = "";
  (alerts || []).forEach((al) => {
    const div = document.createElement("div");
    div.className = `alert-box ${al.level}`;
    div.innerHTML = `
      <strong>${al.level === "danger" ? "🚨 高危红线硬拦截" : "⚠️ 农事合规预警"}：${escapeHtml(al.title)}</strong>
      <span>触发来源：${escapeHtml(al.source)} · 规则码 ${escapeHtml(al.code)}</span>
    `;
    safetyAlerts.appendChild(div);
  });
}

function renderPendingAgentCards(plannedAgents) {
  if (!plannedAgents || !plannedAgents.length) {
    agentCards.innerHTML = `<div class="empty-trace">本次为普通咨询，由主代理大脑直接流式答复，未触发底层 A2A 专员。</div>`;
    return;
  }
  agentCards.innerHTML = "";
  plannedAgents.forEach((ag) => {
    const card = document.createElement("div");
    card.className = "agent-card running";
    card.dataset.intent = ag.intent;
    card.innerHTML = `
      <div class="agent-card-top">
        <div>
          <div class="agent-title">${escapeHtml(ag.display_name)}</div>
          <div class="agent-ports">A2A :${ag.port} → MCP :${ag.mcp_port} · 执行中...</div>
        </div>
        <span class="state-pill state-running">RUNNING</span>
      </div>
      <div class="agent-subq"><strong>派发子任务：</strong>${escapeHtml(ag.sub_query)}</div>
    `;
    agentCards.appendChild(card);
  });
}

function updateAgentCardDone(ag) {
  const existing = agentCards.querySelector(`.agent-card[data-intent="${ag.intent}"]`);
  const stateCls =
    ag.state === "completed"
      ? "state-completed"
      : ag.state === "input-required"
      ? "state-input-required"
      : "state-failed";

  const html = `
    <div class="agent-card-top">
      <div>
        <div class="agent-title">${escapeHtml(ag.display_name)}</div>
        <div class="agent-ports">A2A :${ag.port} → MCP :${ag.mcp_port} · 耗时 ${ag.latency_ms} ms</div>
      </div>
      <span class="state-pill ${stateCls}">${escapeHtml(ag.state)}</span>
    </div>
    <div class="agent-subq"><strong>派发子任务：</strong>${escapeHtml(ag.sub_query)}</div>
    <details>
      <summary>查看专员原始返回数据</summary>
      <div class="agent-raw">${escapeHtml(ag.output)}</div>
    </details>
  `;

  if (existing) {
    existing.classList.remove("running");
    existing.innerHTML = html;
  } else {
    const card = document.createElement("div");
    card.className = "agent-card";
    card.innerHTML = html;
    agentCards.appendChild(card);
  }
}

function clearPendingImage() {
  pendingImageBase64 = "";
  pendingImageName = "";
  imageInput.value = "";
  imagePreviewBar.classList.add("hidden");
}

async function sendMessageStream(text) {
  const query = text.trim() || (pendingImageBase64 ? "请帮我诊断这张茶树病叶照片的病虫害并给出安全防治建议。" : "");
  if (!query) return;

  const imgPayload = pendingImageBase64;
  const imgFilename = pendingImageName;
  appendUserMessage(query, imgPayload);
  userInput.value = "";
  clearPendingImage();

  btnSend.disabled = true;
  safetyAlerts.innerHTML = "";
  visionCard.classList.add("hidden");
  traceLatency.textContent = "Planning 拆解中...";
  traceMode.textContent = "PLANNING";
  planSummary.textContent = "正在分析上下文记忆并拆解农事子任务...";
  agentCards.innerHTML = `<div class="empty-trace typing-dots">等待主代理下发并发任务</div>`;

  const streamBubble = createAssistantStreamBubble();
  let accumulatedText = "";

  try {
    const resp = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: query,
        session_id: sessionId,
        image_base64: imgPayload,
        image_filename: imgFilename,
      }),
    });

    if (!resp.ok || !resp.body) {
      throw new Error(`HTTP ${resp.status}`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const handleEventBlock = (block) => {
      const lines = block.split("\n");
      let eventName = "message";
      let dataStr = "";
      for (const line of lines) {
        if (line.startsWith("event:")) eventName = line.slice(6).trim();
        else if (line.startsWith("data:")) dataStr += line.slice(5).trim();
      }
      if (!dataStr) return;
      const data = JSON.parse(dataStr);

      if (eventName === "vision") {
        visionCard.classList.remove("hidden");
        visionMode.textContent = data.mode || "VISION";
        visionSummary.textContent = data.summary || "";
      } else if (eventName === "plan") {
        const modeMap = { multi_agent: "多代理并发", single_agent: "单专员路由", direct_chat: "主代理直答" };
        traceMode.textContent = modeMap[data.mode] || data.mode;
        traceLatency.textContent = `规划 ${data.plan_ms} ms · 专员执行中...`;
        planSummary.textContent = data.plan_summary;
        renderPendingAgentCards(data.planned_agents);
      } else if (eventName === "agent_done") {
        updateAgentCardDone(data);
      } else if (eventName === "alerts") {
        renderAlerts(data.safety_alerts);
      } else if (eventName === "token") {
        accumulatedText += data.token || "";
        streamBubble.tagEl.textContent = "流式生成中";
        streamBubble.bodyEl.innerHTML = renderMarkdown(accumulatedText);
        chatMessages.scrollTop = chatMessages.scrollHeight;
      } else if (eventName === "done") {
        const tr = data.trace || {};
        traceLatency.textContent = `总耗时 ${tr.total_ms || 0} ms（规划 ${tr.plan_ms || 0} ms）`;
        renderAlerts(tr.safety_alerts || []);
        streamBubble.tagEl.textContent = "综合决策完成";
        if (data.reply) {
          streamBubble.bodyEl.innerHTML = renderMarkdown(data.reply);
        }
      } else if (eventName === "error") {
        streamBubble.tagEl.textContent = "异常";
        streamBubble.bodyEl.innerHTML = `<p>服务返回异常：${escapeHtml(data.error)}</p>`;
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop() || "";
      for (const part of parts) {
        if (part.trim()) handleEventBlock(part);
      }
    }
    if (buffer.trim()) handleEventBlock(buffer);
  } catch (err) {
    streamBubble.tagEl.textContent = "连接异常";
    streamBubble.bodyEl.innerHTML = `<p>流式请求失败：${escapeHtml(err.message)}，请确认后端服务正在运行。</p>`;
    traceLatency.textContent = "通信异常";
  } finally {
    btnSend.disabled = false;
    userInput.focus();
  }
}

async function refreshHealth() {
  try {
    const resp = await fetch("/api/health");
    const data = await resp.json();
    healthBadges.innerHTML = "";
    modalServiceList.innerHTML = "";

    (data.services || []).forEach((s) => {
      const ok = s.a2a_online && s.mcp_online;
      const badge = document.createElement("span");
      badge.className = `badge ${ok ? "online" : "offline"}`;
      badge.innerHTML = `<i class="dot"></i>${escapeHtml(s.display_name.replace("专员", ""))} :${s.a2a_port}`;
      healthBadges.appendChild(badge);

      const item = document.createElement("div");
      item.className = "svc-item";
      item.innerHTML = `
        <strong>${escapeHtml(s.display_name)}</strong><br/>
        A2A :${s.a2a_port} (${s.a2a_online ? "✅在线" : "❌离线"}) · MCP :${s.mcp_port} (${s.mcp_online ? "✅在线" : "❌离线"})<br/>
        <span style="color:#53685e">${escapeHtml(s.role)}</span>
      `;
      modalServiceList.appendChild(item);
    });
  } catch {
    healthBadges.innerHTML = `<span class="badge offline"><i class="dot"></i>后端离线</span>`;
  }
}

// 事件绑定
chatForm.addEventListener("submit", (e) => {
  e.preventDefault();
  sendMessageStream(userInput.value);
});

userInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessageStream(userInput.value);
  }
});

document.querySelectorAll(".chip").forEach((btn) => {
  btn.addEventListener("click", () => sendMessageStream(btn.dataset.q));
});

btnUpload.addEventListener("click", () => imageInput.click());
imageInput.addEventListener("change", () => {
  const file = imageInput.files && imageInput.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    pendingImageBase64 = String(reader.result || "");
    pendingImageName = file.name;
    previewThumb.src = pendingImageBase64;
    previewName.textContent = `已挂载病叶影像：${file.name}`;
    imagePreviewBar.classList.remove("hidden");
  };
  reader.readAsDataURL(file);
});
btnRemoveImg.addEventListener("click", clearPendingImage);

btnClear.addEventListener("click", async () => {
  await fetch("/api/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session_id: sessionId }),
  });
  const b = createAssistantStreamBubble();
  b.tagEl.textContent = "记忆已重置";
  b.bodyEl.innerHTML = `<p>🧹 已清空当前会话的短期多轮记忆，可以开始全新咨询啦！</p>`;
});

btnArch.addEventListener("click", () => {
  refreshHealth();
  archModal.classList.remove("hidden");
});
btnCloseModal.addEventListener("click", () => archModal.classList.add("hidden"));
archModal.querySelector(".modal-backdrop").addEventListener("click", () => archModal.classList.add("hidden"));

refreshHealth();
setInterval(refreshHealth, 15000);
